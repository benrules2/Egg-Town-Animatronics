#include "audio.h"

#include <Arduino.h>
#include <driver/i2s.h>
#include <freertos/stream_buffer.h>
#include "config.h"

// echo-s3: speaker on I2S0, mic on I2S1, each with its own pins. The mode
// switching below is kept from the Atom Echo build (only one runs at a time),
// which also stops the mic hearing the head's own replies.
static constexpr i2s_port_t SPK_PORT = I2S_NUM_0;
static constexpr i2s_port_t MIC_PORT = I2S_NUM_1;
static constexpr size_t MIC_FRAME_BYTES = MIC_FRAME_SAMPLES * sizeof(int16_t);
// Speaker samples handed to I2S at a time.
static constexpr size_t SPEAKER_CHUNK_BYTES = 512;
static constexpr int DMA_BUF_COUNT = 8;
static constexpr int DMA_BUF_LEN = 256;  // samples
// No speaker block for this long means playback stopped.
static constexpr unsigned long LEVEL_STALE_MS = 100;

enum Mode { MODE_OFF, MODE_LISTEN, MODE_SPEAK };

// Requested by loop(), acted on by the audio task.
static volatile Mode wantedMode = MODE_OFF;
static volatile int speakRate = 16000;
static volatile bool streamEnded = false;
static volatile bool playbackFinished = false;
// Reply bytes handed to I2S (or skipped) since the reply started.
static volatile size_t writtenBytes = 0;
static constexpr size_t DMA_BYTES = DMA_BUF_COUNT * DMA_BUF_LEN * sizeof(int16_t);
// Unscheduled reply queued behind the last one: writtenBytes where it starts.
static volatile size_t replyBase = 0;
// Bumped by every audioSpeakBegin(), so the audio task doesn't end a reply
// that was replaced while it was finishing the last one.
static volatile uint32_t replyGen = 0;
// Scheduled start (millis()); 0: unscheduled. Read once per reply by the task.
static volatile uint32_t startAt = 0;
static volatile bool scheduled = false;
// Bytes of the last reply still queued when a scheduled reply began.
static volatile size_t staleBytes = 0;
static volatile size_t skippedBytes = 0;
// Behind schedule by more than this: skip ahead.
static constexpr unsigned long SKIP_AFTER_MS = 30;

// Mic: audio task -> loop(). Speaker: loop() -> audio task.
static StreamBufferHandle_t micBuffer;
static StreamBufferHandle_t speakerBuffer;

// Written from the audio task, read in loop().
static volatile int blockLevel = 0;
static volatile unsigned long lastBlockMs = 0;

static unsigned long lastLoud = 0;
static bool wasTalking = false;

static int rms(const int16_t *samples, size_t count) {
  if (count == 0) return 0;
  uint64_t sumSq = 0;
  for (size_t i = 0; i < count; i++) {
    int32_t s = samples[i];
    sumSq += s * s;
  }
  return (int)sqrtf((float)sumSq / count);
}

// Installs the mic or the speaker driver (and removes the other one).
static void i2sInstall(Mode mode, int rate) {
  digitalWrite(AMP_EN_PIN, LOW);  // amp off unless speaking: no idle hiss
  i2s_driver_uninstall(SPK_PORT);
  i2s_driver_uninstall(MIC_PORT);
  if (mode == MODE_OFF) return;

  i2s_config_t cfg = {};
  cfg.sample_rate = rate;
  cfg.communication_format = I2S_COMM_FORMAT_STAND_I2S;
  cfg.intr_alloc_flags = ESP_INTR_FLAG_LEVEL1;
  cfg.dma_buf_count = DMA_BUF_COUNT;
  cfg.dma_buf_len = DMA_BUF_LEN;
  i2s_pin_config_t pins = {};
  pins.mck_io_num = I2S_PIN_NO_CHANGE;

  if (mode == MODE_LISTEN) {
    // ICS-43434: 24-bit samples in 32-bit slots. Read both slots and keep the
    // one the mic talks on (see listenStep), so a left/right mix-up can't
    // leave it silent.
    cfg.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX);
    cfg.bits_per_sample = I2S_BITS_PER_SAMPLE_32BIT;
    cfg.channel_format = I2S_CHANNEL_FMT_RIGHT_LEFT;
    i2s_driver_install(MIC_PORT, &cfg, 0, nullptr);
    pins.bck_io_num = MIC_BCK_PIN;
    pins.ws_io_num = MIC_WS_PIN;
    pins.data_out_num = I2S_PIN_NO_CHANGE;
    pins.data_in_num = MIC_DATA_PIN;
    i2s_set_pin(MIC_PORT, &pins);
    i2s_zero_dma_buffer(MIC_PORT);
  } else {
    cfg.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_TX);
    cfg.bits_per_sample = I2S_BITS_PER_SAMPLE_16BIT;
    cfg.channel_format = I2S_CHANNEL_FMT_ALL_RIGHT;
    // Play silence instead of looping the last buffer on underrun.
    cfg.tx_desc_auto_clear = true;
    i2s_driver_install(SPK_PORT, &cfg, 0, nullptr);
    pins.bck_io_num = I2S_BCK_PIN;
    pins.ws_io_num = I2S_WS_PIN;
    pins.data_out_num = I2S_DATA_PIN;
    pins.data_in_num = I2S_PIN_NO_CHANGE;
    i2s_set_pin(SPK_PORT, &pins);
    i2s_set_clk(SPK_PORT, rate, I2S_BITS_PER_SAMPLE_16BIT, I2S_CHANNEL_MONO);
    i2s_zero_dma_buffer(SPK_PORT);
    digitalWrite(AMP_EN_PIN, HIGH);
  }
}

static void listenStep() {
  // Stereo 32-bit in, mono 16-bit out.
  static int32_t raw[MIC_FRAME_SAMPLES * 2];
  static int16_t frame[MIC_FRAME_SAMPLES];
  static int slot = -1;  // which stereo slot carries the mic, once known
  size_t got = 0;
  i2s_read(MIC_PORT, raw, sizeof(raw), &got, pdMS_TO_TICKS(100));
  size_t pairs = got / (2 * sizeof(int32_t));
  if (pairs == 0) return;
  if (slot < 0) {
    // The unused slot reads as (near) zero; pick the one with signal.
    uint64_t e0 = 0, e1 = 0;
    for (size_t i = 0; i < pairs; i++) {
      e0 += (uint64_t)abs(raw[2 * i] >> 16);
      e1 += (uint64_t)abs(raw[2 * i + 1] >> 16);
    }
    if (e0 != e1) {
      slot = e0 > e1 ? 0 : 1;
      Serial.printf("audio: mic is on I2S slot %d\n", slot);
    }
  }
  int use = slot < 0 ? 0 : slot;
  for (size_t i = 0; i < pairs; i++) {
    int32_t v = raw[2 * i + use] >> MIC_SHIFT;
    frame[i] = (int16_t)constrain(v, -32768, 32767);
  }
  size_t bytes = pairs * sizeof(int16_t);
  if (xStreamBufferSend(micBuffer, frame, bytes, 0) < bytes) {
    Serial.println("audio: mic buffer full, dropped audio");
  }
}

// Throws away up to `bytes` from the front of the speaker queue.
static size_t discard(size_t bytes, int16_t *scratch, size_t scratchBytes) {
  size_t done = 0;
  while (done < bytes) {
    size_t got = xStreamBufferReceive(speakerBuffer, scratch, min(scratchBytes, bytes - done), 0);
    if (got == 0) break;
    done += got;
  }
  return done;
}

// Scheduled replies: where the speaker should be by the clock vs where it is.
// Behind (late start, or it ran dry): skip queued audio to catch up.
static void keepSchedule(int16_t *scratch, size_t scratchBytes) {
  uint64_t due = (uint64_t)(uint32_t)(millis() - startAt) * speakRate * sizeof(int16_t) / 1000;
  size_t at = writtenBytes > DMA_BYTES ? writtenBytes - DMA_BYTES : 0;
  size_t slack = speakRate * sizeof(int16_t) * SKIP_AFTER_MS / 1000;
  if (due <= at + slack) return;
  size_t behind = (size_t)(due - at) & ~(size_t)1;  // whole samples
  size_t skipped = discard(behind, scratch, scratchBytes);
  writtenBytes += skipped;  // reply position moves on, so the jaw keeps up too
  skippedBytes += skipped;
}

static void speakStep(bool &started) {
  static int16_t chunk[SPEAKER_CHUNK_BYTES / sizeof(int16_t)];
  if (playbackFinished) {
    vTaskDelay(pdMS_TO_TICKS(10));
    return;
  }

  // A new scheduled reply waits for its time, even mid-way through the last one.
  static uint32_t seenGen = 0;
  if (seenGen != replyGen) {
    seenGen = replyGen;
    if (scheduled) started = false;
  }

  size_t queued = xStreamBufferBytesAvailable(speakerBuffer);
  if (!started) {
    if (scheduled) {
      if ((long)(millis() - startAt) < 0) {
        // Until then, keep playing what's left of the last reply.
        size_t got = staleBytes ? xStreamBufferReceive(speakerBuffer, chunk,
                                                       min(sizeof(chunk), (size_t)staleBytes), 0)
                                : 0;
        if (got > 0) {
          staleBytes -= got;
          blockLevel = rms(chunk, got / sizeof(int16_t));
          lastBlockMs = millis();
          size_t written;
          i2s_write(SPK_PORT, chunk, got, &written, portMAX_DELAY);
        } else {
          vTaskDelay(1);
        }
        return;
      }
      // On time: the rest of the last reply gives way.
      discard(staleBytes, chunk, sizeof(chunk));
      staleBytes = 0;
      writtenBytes = 0;
      replyBase = 0;
      started = true;
    } else {
      size_t prebuffer = speakRate * sizeof(int16_t) * SPEAKER_PREBUFFER_MS / 1000;
      started = queued >= prebuffer || streamEnded;
      if (!started) {
        vTaskDelay(pdMS_TO_TICKS(5));
        return;
      }
    }
  }
  if (scheduled) keepSchedule(chunk, sizeof(chunk));

  uint32_t gen = replyGen;
  size_t got = xStreamBufferReceive(speakerBuffer, chunk, sizeof(chunk), pdMS_TO_TICKS(20));
  if (got > 0) {
    blockLevel = rms(chunk, got / sizeof(int16_t));
    lastBlockMs = millis();
    size_t written;
    i2s_write(SPK_PORT, chunk, got, &written, portMAX_DELAY);
    writtenBytes += written;
  } else if (streamEnded) {
    // Push silence through so the DMA buffers finish playing the tail.
    memset(chunk, 0, sizeof(chunk));
    size_t written;
    for (size_t sent = 0; sent < DMA_BUF_COUNT * DMA_BUF_LEN * sizeof(int16_t); sent += written) {
      i2s_write(SPK_PORT, chunk, sizeof(chunk), &written, portMAX_DELAY);
      writtenBytes += written;  // so the reply's last jaw moves come due
    }
    started = false;
    // Unless a new reply began meanwhile; its audio is queued and must play.
    if (gen == replyGen) playbackFinished = true;
  }
}

static void audioTask(void *) {
  Mode mode = MODE_OFF;
  int rate = 0;
  bool started = false;
  for (;;) {
    Mode wanted = wantedMode;
    int wantedRate = wanted == MODE_SPEAK ? speakRate : MIC_SAMPLE_RATE;
    if (wanted != mode || (wanted != MODE_OFF && wantedRate != rate)) {
      Serial.printf("audio: %s\n", wanted == MODE_LISTEN ? "listening"
                                   : wanted == MODE_SPEAK ? "speaking"
                                                          : "off");
      i2sInstall(wanted, wantedRate);
      xStreamBufferReset(micBuffer);
      if (wanted != MODE_SPEAK) xStreamBufferReset(speakerBuffer);
      mode = wanted;
      rate = wantedRate;
      started = false;
    }

    switch (mode) {
      case MODE_LISTEN: listenStep(); break;
      case MODE_SPEAK: speakStep(started); break;
      default: vTaskDelay(pdMS_TO_TICKS(20)); break;
    }
  }
}

void audioBegin() {
  micBuffer = xStreamBufferCreate(MIC_FRAME_BYTES * 8, MIC_FRAME_BYTES);
  pinMode(AMP_EN_PIN, OUTPUT);
  digitalWrite(AMP_EN_PIN, LOW);
  // Speaker buffer in PSRAM, leaving internal heap for WiFi and TLS.
  static StaticStreamBuffer_t speakerBufferState;
  uint8_t *storage = (uint8_t *)ps_malloc(SPEAKER_BUFFER_BYTES + 1);
  if (storage) {
    speakerBuffer = xStreamBufferCreateStatic(SPEAKER_BUFFER_BYTES, 1, storage, &speakerBufferState);
  } else {
    Serial.println("audio: no PSRAM, speaker buffer in internal RAM");
    speakerBuffer = xStreamBufferCreate(SPEAKER_BUFFER_BYTES, 1);
  }
  xTaskCreatePinnedToCore(audioTask, "audio", 4096, nullptr, 5, nullptr, 1);
}

void audioOff() {
  wantedMode = MODE_OFF;
}

void audioListen() {
  wantedMode = MODE_LISTEN;
}

bool audioReadMicFrame(int16_t *out) {
  if (wantedMode != MODE_LISTEN) return false;
  if (xStreamBufferBytesAvailable(micBuffer) < MIC_FRAME_BYTES) return false;
  return xStreamBufferReceive(micBuffer, out, MIC_FRAME_BYTES, 0) == MIC_FRAME_BYTES;
}

void audioSpeakBegin(int sampleRate, uint32_t startTime) {
  // Still playing the last reply? (Its queued audio stays put.)
  bool playing = wantedMode == MODE_SPEAK && !playbackFinished;
  size_t queued = xStreamBufferBytesAvailable(speakerBuffer);
  replyGen++;
  scheduled = startTime != 0;
  startAt = startTime;
  staleBytes = scheduled && playing ? queued : 0;
  skippedBytes = 0;
  if (playing && !scheduled) {
    // Queues behind the last reply; count jaw time from where it starts.
    replyBase = writtenBytes + queued;
  } else {
    replyBase = 0;
    writtenBytes = 0;
  }
  speakRate = sampleRate;
  streamEnded = false;
  playbackFinished = false;
  wantedMode = MODE_SPEAK;
}

bool audioSpeakWrite(const uint8_t *data, size_t length) {
  if (wantedMode != MODE_SPEAK) return false;
  // All or nothing: a partial frame would put the jaw track out of step.
  if (xStreamBufferSpacesAvailable(speakerBuffer) < length) return false;
  return xStreamBufferSend(speakerBuffer, data, length, 0) == length;
}

size_t audioSpeakQueued() {
  return xStreamBufferBytesAvailable(speakerBuffer);
}

size_t audioSpeakSpace() {
  return xStreamBufferSpacesAvailable(speakerBuffer);
}

void audioSpeakEnd() {
  streamEnded = true;
}

size_t audioPlayedBytes() {
  size_t start = replyBase + DMA_BYTES;
  size_t written = writtenBytes;
  return written > start ? written - start : 0;
}

size_t audioSkippedBytes() {
  return skippedBytes;
}

bool audioTakePlaybackFinished() {
  if (!playbackFinished || wantedMode != MODE_SPEAK) return false;
  playbackFinished = false;
  return true;
}

int audioLevel() {
  if (millis() - lastBlockMs > LEVEL_STALE_MS) return 0;
  return blockLevel;
}

bool audioTalking(unsigned long now, int level) {
  if (level >= TALK_LEVEL) lastLoud = now;
  bool talking = lastLoud != 0 && now - lastLoud < TALK_HOLD_MS;
  if (talking != wasTalking) {
    Serial.println(talking ? "talking" : "quiet");
    wasTalking = talking;
  }
  return talking;
}
