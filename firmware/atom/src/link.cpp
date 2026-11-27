#include "link.h"

#include <Arduino.h>
#include <ArduinoJson.h>
#include <ArduinoOTA.h>
#include <ESPmDNS.h>
#include <Preferences.h>
#include <WebSocketsClient.h>
#include <WiFi.h>
#include <WiFiManager.h>
#include "animatronics.h"
#include "audio.h"
#include "config.h"

static constexpr int PROTOCOL_VERSION = 1;
// Reply cue codes in a tracked audio frame's header (see onTrackedAudio).
static constexpr uint8_t CUE_SURPRISED = 1;
static constexpr uint8_t CUE_BLINK = 2;
// Wait between failed server lookups.
static constexpr unsigned long DISCOVERY_RETRY_MS = 5000;
// Smallest largest-free-block that TLS can still connect with.
static constexpr uint32_t TLS_MIN_BLOCK = 24 * 1024;
// Read the socket anyway after holding it this long for backpressure.
static constexpr unsigned long BACKPRESSURE_MAX_MS = 2000;
// Default WebSocket header, kept on every route.
static const char *ORIGIN_HEADER = "Origin: file://";

// Tunnel defaults from the build (.env via load_env.py), saved on first boot.
#ifndef ROBOT_HEAD_TUNNEL_HOST
#define ROBOT_HEAD_TUNNEL_HOST ""
#endif
#ifndef ROBOT_HEAD_CLIENT_ID
#define ROBOT_HEAD_CLIENT_ID ""
#endif
#ifndef ROBOT_HEAD_CLIENT_SECRET
#define ROBOT_HEAD_CLIENT_SECRET ""
#endif
// Password for WiFi updates (.env ROBOT_HEAD_OTA_PASSWORD); none if blank.
#ifndef ROBOT_HEAD_OTA_PASSWORD
#define ROBOT_HEAD_OTA_PASSWORD ""
#endif

static char hostname[24];  // robo-head-xxxx

static WiFiManager wifiManager;
static WiFiManagerParameter *hostParam;
static WiFiManagerParameter *portParam;
static WiFiManagerParameter *tunnelHostParam;
static WiFiManagerParameter *cfIdParam;
static WiFiManagerParameter *cfSecretParam;
static Preferences prefs;

// Saved server address; empty host means find it with mDNS.
static String serverHost;
static int serverPort = DEFAULT_SERVER_PORT;
// Cloudflare tunnel, used when the LAN has no server; empty host means off.
static String tunnelHost;
static String cfClientId;
static String cfClientSecret;

enum Route { ROUTE_FIXED, ROUTE_LAN, ROUTE_TUNNEL };
static Route route = ROUTE_LAN;
static unsigned long lanSearchSince = 0;  // when the current mDNS search began
static bool tunnelDropped = false;        // lost the tunnel; look on the LAN first
static bool tunnelFailed = false;         // tunnel wouldn't connect; give the LAN a turn

static WebSocketsClient ws;
static bool wifiReady = false;
static bool wsStarted = false;
static bool connected = false;
static bool speaking = false;
static unsigned long lastServerSeen = 0;
static unsigned long nextDiscovery = 0;

// --- Messages ---

static void sendJson(const JsonDocument &doc) {
  String text;
  serializeJson(doc, text);
  ws.sendTXT(text);
}

// The settings the server's page can calibrate (docs/server-spec.md §4.2b).
static void addCalibration(JsonObject out) {
  out["saved"] = animatronicsCalSaved();
  JsonArray fields = out["fields"].to<JsonArray>();
  for (int i = 0; i < animatronicsCalCount(); i++) {
    const CalField &f = animatronicsCalField(i);
    JsonObject o = fields.add<JsonObject>();
    o["key"] = f.key;
    o["label"] = f.label;
    o["part"] = f.part;
    o["unit"] = f.unit;
    o["min"] = f.min;
    o["max"] = f.max;
    o["value"] = animatronicsCalValue(i);
  }
}

// What the head is made of, so the server knows which moves are noisy and
// which poses it has.
static void addBody(JsonObject out) {
  out["kind"] = BODY_KIND;
  JsonObject parts = out["parts"].to<JsonObject>();
  for (int i = 0; i < BODY_PART_COUNT; i++) {
    JsonObject part = parts[BODY_PARTS[i].name].to<JsonObject>();
    part["type"] = BODY_PARTS[i].type;
    part["noisy"] = strcmp(BODY_PARTS[i].type, "servo") == 0;
    if (strcmp(BODY_PARTS[i].name, "eyes") == 0) {
      JsonArray poses = part["poses"].to<JsonArray>();
      for (int p = 0; p < animatronicsEyePoseCount(); p++) poses.add(animatronicsEyePose(p));
    }
  }
}

static void sendCalibration() {
  JsonDocument doc;
  doc["type"] = "calibration";
  addCalibration(doc["calibration"].to<JsonObject>());
  sendJson(doc);
}

static void sendHello() {
  JsonDocument doc;
  doc["type"] = "hello";
  doc["protocol"] = PROTOCOL_VERSION;
  doc["device_id"] = WiFi.macAddress();
  JsonObject mic = doc["mic"].to<JsonObject>();
  mic["sample_rate"] = MIC_SAMPLE_RATE;
  mic["format"] = "s16le";
  mic["channels"] = 1;
  mic["frame_samples"] = MIC_FRAME_SAMPLES;
  doc["speaker_buffer_bytes"] = SPEAKER_BUFFER_BYTES;
  doc["full_duplex"] = false;
  // The server may move the servos itself ("drive") and send a jaw track
  // with the reply audio.
  JsonArray features = doc["features"].to<JsonArray>();
  features.add("drive");
  features.add("jaw_track");
  // Clock sync over the socket, and audio_start "play_at" (see onTimeSync).
  features.add("time_sync");
  features.add("play_at");
  addCalibration(doc["calibration"].to<JsonObject>());
  addBody(doc["body"].to<JsonObject>());
  sendJson(doc);
}

static void sendEvent(const char *type) {
  JsonDocument doc;
  doc["type"] = type;
  sendJson(doc);
}

// --- Clock sync, for scheduled playback ---
//
// Like NTP over the socket: send our millis(), the server echoes it with its
// own clock, and the round trip bounds the error. The fastest round trip of
// the last few wins. Then an audio_start "play_at" (server ms) becomes a local
// millis() time, so every head handed the same play_at starts together.

static constexpr int SYNC_SAMPLES = 8;
static constexpr unsigned long SYNC_EVERY_MS = 10000;
static constexpr int SYNC_BURST = 5;              // quick ones after connecting...
static constexpr unsigned long SYNC_BURST_MS = 200;  // ...this far apart
// Ignore a play_at further than this from now (clock not trustworthy).
static constexpr long PLAY_AT_LIMIT_MS = 5000;

struct SyncSample {
  int64_t offset;  // server ms - local millis()
  uint32_t rtt;
};
static SyncSample syncSamples[SYNC_SAMPLES];
static int syncCount = 0, syncNext = 0;
static int64_t clockOffset = 0;
static uint32_t clockRtt = 0;
static int syncBurstLeft = 0;
static unsigned long nextSync = 0;

static void resetClockSync(unsigned long now) {
  syncCount = syncNext = 0;
  syncBurstLeft = SYNC_BURST;
  nextSync = now;
}

static void sendTimeSync(unsigned long now) {
  JsonDocument doc;
  doc["type"] = "time_sync";
  doc["device_ms"] = (uint32_t)now;
  sendJson(doc);
  if (syncBurstLeft > 0) syncBurstLeft--;
  nextSync = now + (syncBurstLeft > 0 ? SYNC_BURST_MS : SYNC_EVERY_MS);
}

static void onTimeSync(const JsonDocument &doc) {
  uint32_t sent = doc["device_ms"] | 0u;
  int64_t serverMs = doc["server_ms"] | (int64_t)0;
  uint32_t rtt = millis() - sent;
  if (!serverMs || rtt > 2000) return;
  bool first = syncCount == 0;
  syncSamples[syncNext] = {serverMs - (int64_t)(sent + rtt / 2), rtt};
  syncNext = (syncNext + 1) % SYNC_SAMPLES;
  if (syncCount < SYNC_SAMPLES) syncCount++;
  int best = 0;
  for (int i = 1; i < syncCount; i++)
    if (syncSamples[i].rtt < syncSamples[best].rtt) best = i;
  clockOffset = syncSamples[best].offset;
  clockRtt = syncSamples[best].rtt;
  if (first) Serial.printf("link: clock synced to the server (round trip %ums)\n", rtt);
}

// play_at (server ms) -> local millis(); 0 if it can't be scheduled.
static uint32_t localPlayTime(const JsonDocument &doc) {
  int64_t playAt = doc["play_at"] | (int64_t)0;
  if (!playAt) return 0;
  if (syncCount == 0) {
    Serial.println("link: play_at, but the clock isn't synced yet; playing as it arrives");
    return 0;
  }
  int64_t local = playAt - clockOffset;
  int64_t lead = local - (int64_t)millis();
  if (lead > PLAY_AT_LIMIT_MS || lead < -PLAY_AT_LIMIT_MS) {
    Serial.printf("link: play_at is %lldms away, ignoring it\n", lead);
    return 0;
  }
  Serial.printf("link: scheduled to play in %lldms (clock +/-%ums)\n", lead, clockRtt / 2);
  uint32_t at = (uint32_t)local;
  return at ? at : 1;  // 0 means unscheduled
}

// --- Mic gate ---

static constexpr int FRAME_MS = MIC_FRAME_SAMPLES * 1000 / MIC_SAMPLE_RATE;
static constexpr int PREROLL_FRAMES = GATE_PREROLL_MS / FRAME_MS;
static constexpr int HANGOVER_FRAMES = GATE_HANGOVER_MS / FRAME_MS;
static constexpr int SETTLE_FRAMES = MIC_SETTLE_MS / FRAME_MS;

static int16_t preroll[PREROLL_FRAMES][MIC_FRAME_SAMPLES];
static int prerollNext = 0;   // ring buffer write slot
static int prerollCount = 0;
static bool gateOpen = false;
static int quietFrames = 0;   // since the last loud frame, while open
static int sentFrames = 0;    // this time the gate was open
static int settleFrames = 0;  // still to throw away after the mic starts
static float noiseFloor = 30;

// RMS with the frame's DC offset removed (the Atom Echo mic sits ~+1700).
static int acLevel(const int16_t *s) {
  int32_t sum = 0;
  for (int i = 0; i < MIC_FRAME_SAMPLES; i++) sum += s[i];
  int32_t mean = sum / MIC_FRAME_SAMPLES;
  uint64_t sumSq = 0;
  for (int i = 0; i < MIC_FRAME_SAMPLES; i++) {
    int64_t d = s[i] - mean;
    sumSq += d * d;
  }
  return (int)sqrtf((float)sumSq / MIC_FRAME_SAMPLES);
}

static void sendFrame(const int16_t *frame) {
  ws.sendBIN((uint8_t *)frame, MIC_FRAME_SAMPLES * sizeof(int16_t));
  sentFrames++;
}

static void resetGate() {
  gateOpen = false;
  prerollCount = 0;
  settleFrames = SETTLE_FRAMES;
}

static void openGate(int level) {
  Serial.printf("mic: sound (level %d, noise %.0f), streaming\n", level, noiseFloor);
  gateOpen = true;
  quietFrames = 0;
  sentFrames = 0;
  // Oldest buffered frame first.
  int start = (prerollNext - prerollCount + PREROLL_FRAMES) % PREROLL_FRAMES;
  for (int i = 0; i < prerollCount; i++) sendFrame(preroll[(start + i) % PREROLL_FRAMES]);
  prerollCount = 0;
}

static void gateFrame(const int16_t *frame) {
  if (settleFrames > 0) {
    settleFrames--;
    return;
  }
  int level = acLevel(frame);
  bool loud = level > max((int)(noiseFloor * GATE_OPEN_RATIO), GATE_MIN_LEVEL);
  bool servoNoise = (long)(millis() - (animatronicsMovingUntil() + SERVO_NOISE_MS)) < 0;

  if (!gateOpen) {
    if (servoNoise) {
      // Our own servos, not a person. Keep it out of the pre-roll and the
      // noise floor too.
      prerollCount = 0;
      return;
    }
    if (loud) {
      openGate(level);
      sendFrame(frame);
      return;
    }
    // Learn the room's noise only while nothing is happening.
    noiseFloor = 0.95f * noiseFloor + 0.05f * level;
    memcpy(preroll[prerollNext], frame, sizeof(preroll[0]));
    prerollNext = (prerollNext + 1) % PREROLL_FRAMES;
    if (prerollCount < PREROLL_FRAMES) prerollCount++;
    return;
  }

  sendFrame(frame);
  quietFrames = loud ? 0 : quietFrames + 1;
  if (quietFrames >= HANGOVER_FRAMES) {
    Serial.printf("mic: quiet, stopped streaming (sent %.1fs)\n", sentFrames * FRAME_MS / 1000.0f);
    gateOpen = false;
  }
}

// --- Jaw track: servo moves that come with the reply audio ---
//
// With a track (audio_start "jaw_ms" > 0), each binary frame starts with a
// header: [n][cue][n jaw percents], then the PCM. Jaw value i is due when the
// speaker reaches byte (frame start + i * jaw_ms of audio); the cue is due at
// the frame start. Timing by played bytes keeps the jaw on the sound however
// bursty WiFi is.

struct TrackMove {
  uint32_t at;   // reply byte offset
  int8_t jaw;    // percent open, -1: none
  uint8_t cue;   // CUE_*, 0: none
};
static constexpr int TRACK_SIZE = 192;  // ~4s of 20ms moves; the server keeps <1s ahead
static TrackMove track[TRACK_SIZE];
static int trackHead = 0, trackCount = 0;
static int jawMs = 0;          // 0: plain audio frames
static uint32_t replyBytes = 0;  // PCM received for this reply
static int replyRate = 16000;

static void clearTrack() {
  trackHead = trackCount = 0;
  replyBytes = 0;
}

static void queueMove(uint32_t at, int jaw, uint8_t cue) {
  if (trackCount == TRACK_SIZE) return;  // shouldn't happen; drop the move, not audio
  track[(trackHead + trackCount) % TRACK_SIZE] = {at, (int8_t)jaw, cue};
  trackCount++;
}

// Returns false if the frame was malformed or didn't fit.
static bool onTrackedAudio(const uint8_t *payload, size_t length) {
  if (length < 2 || length < 2u + payload[0]) return false;
  int n = payload[0];
  uint8_t cue = payload[1];
  uint32_t step = (uint32_t)replyRate * 2 * jawMs / 1000;
  if (cue) queueMove(replyBytes, -1, cue);
  for (int i = 0; i < n; i++) queueMove(replyBytes + i * step, payload[2 + i], 0);
  const uint8_t *pcm = payload + 2 + n;
  size_t pcmLength = length - 2 - n;
  if (!audioSpeakWrite(pcm, pcmLength)) {
    Serial.println("link: speaker buffer full, dropped audio");
    return false;  // keep later moves lined up with the audio that did play
  }
  replyBytes += pcmLength;
  return true;
}

// --- Reply frame log (LOG_REPLY_FRAMES) ---
//
// Kept in RAM while the reply streams in and printed a few lines per loop
// afterwards, so the logging doesn't change the timing it measures.

struct FrameLog {
  uint32_t ms;       // millis() when the frame arrived
  uint16_t bytes;    // frame size
  uint32_t fill;     // speaker buffer bytes queued after it
  uint16_t loopGap;  // longest gap between linkUpdate() calls since the last frame (ms)
  uint16_t wsLoop;   // longest ws.loop() call since the last frame (ms)
  uint16_t held;     // ms the socket was left unread for backpressure since the last frame
  bool dropped;
};
static constexpr int FRAME_LOG_SIZE = 400;  // ~16s of 40ms frames
// Static, not malloc'd mid-reply: heap holes stop TLS reconnecting.
static FrameLog frameLog[LOG_REPLY_FRAMES ? FRAME_LOG_SIZE : 1];
static int frameLogCount = 0;
static int frameLogPrinted = -1;  // next line to print; -1: not printing
static uint32_t maxLoopGap = 0, maxWsLoop = 0, heldMs = 0;

static void frameLogReset() {
  frameLogCount = 0;
  frameLogPrinted = -1;
  maxLoopGap = maxWsLoop = heldMs = 0;
}

static void frameLogAdd(size_t bytes, bool dropped) {
  if (!LOG_REPLY_FRAMES) return;
  if (frameLogCount < FRAME_LOG_SIZE) {
    frameLog[frameLogCount++] = {millis(), (uint16_t)bytes, (uint32_t)audioSpeakQueued(),
                                 (uint16_t)min(maxLoopGap, 65535u), (uint16_t)min(maxWsLoop, 65535u),
                                 (uint16_t)min(heldMs, 65535u), dropped};
  }
  maxLoopGap = maxWsLoop = heldMs = 0;
}

static void frameLogStartPrinting() {
  if (LOG_REPLY_FRAMES && frameLogCount > 0) frameLogPrinted = 0;
}

static void frameLogPrintSome() {
  if (frameLogPrinted < 0) return;
  if (frameLogPrinted == 0) {
    int drops = 0;
    uint32_t maxFill = 0, maxGap = 0, maxWs = 0, held = 0;
    for (int i = 0; i < frameLogCount; i++) {
      drops += frameLog[i].dropped;
      maxFill = max(maxFill, (uint32_t)frameLog[i].fill);
      maxGap = max(maxGap, (uint32_t)frameLog[i].loopGap);
      maxWs = max(maxWs, (uint32_t)frameLog[i].wsLoop);
      held += frameLog[i].held;
    }
    Serial.printf("frames: %d, %d dropped, max fill %u/%u, max loop gap %ums, "
                  "max ws.loop %ums, held %ums, skipped %ums to stay on schedule, lowest heap %u, largest block %u\n",
                  frameLogCount, drops, maxFill, (unsigned)SPEAKER_BUFFER_BYTES, maxGap, maxWs, held,
                  (unsigned)(audioSkippedBytes() * 1000 / (replyRate * 2)), ESP.getMinFreeHeap(),
                  ESP.getMaxAllocHeap());
    Serial.println("frame  t_ms  dt  bytes  fill  loopgap  wsloop  held");
  }
  // A few lines per loop, so the mic keeps up.
  for (int n = 0; n < 4 && frameLogPrinted < frameLogCount; n++, frameLogPrinted++) {
    const FrameLog &f = frameLog[frameLogPrinted];
    uint32_t t = f.ms - frameLog[0].ms;
    uint32_t dt = frameLogPrinted ? f.ms - frameLog[frameLogPrinted - 1].ms : 0;
    Serial.printf("frame %5u %4u %5u %5u %4u %4u %4u%s\n", t, dt, f.bytes, f.fill, f.loopGap,
                  f.wsLoop, f.held, f.dropped ? " DROP" : "");
  }
  if (frameLogPrinted >= frameLogCount) frameLogPrinted = -1;
}

// Applies the moves the speaker has reached.
static void playTrack() {
  size_t played = audioPlayedBytes();
  while (trackCount > 0 && track[trackHead].at <= played) {
    TrackMove &m = track[trackHead];
    if (m.jaw >= 0) animatronicsJaw(m.jaw);
    if (m.cue == CUE_SURPRISED) animatronicsEyes(EYES_SURPRISED, EXTREME_HOLD_MS);
    if (m.cue == CUE_BLINK) animatronicsEyes(EYES_BLINK, BLINK_MS);
    trackHead = (trackHead + 1) % TRACK_SIZE;
    trackCount--;
  }
}

// ---

static void listen() {
  if (speaking) animatronicsJaw(0);
  clearTrack();
  speaking = false;
  resetGate();
  audioListen();
  sendEvent("listening");
}

static void onText(const uint8_t *payload, size_t length) {
  JsonDocument doc;
  if (deserializeJson(doc, payload, length)) {
    Serial.println("link: bad JSON from server");
    return;
  }
  const char *type = doc["type"] | "";
  if (strcmp(type, "audio_start") == 0) {
    int rate = doc["sample_rate"] | 16000;
    jawMs = animatronicsDrivingJaw() ? (doc["jaw_ms"] | 0) : 0;
    size_t leftover = speaking ? audioSpeakQueued() : 0;
    Serial.printf("link: reply starting (%d Hz%s)", rate, jawMs ? ", jaw track" : "");
    // A clip that arrives before the last one finished playing queues behind it.
    if (speaking) Serial.printf(", last reply still playing (%u bytes queued)", leftover);
    Serial.println();
    clearTrack();
    frameLogReset();
    replyRate = rate;
    speaking = true;
    audioSpeakBegin(rate, localPlayTime(doc));
  } else if (strcmp(type, "audio_end") == 0) {
    Serial.println("link: reply fully received");
    audioSpeakEnd();
  } else if (strcmp(type, "audio_cancel") == 0) {
    Serial.println("link: reply cancelled");
    frameLogStartPrinting();
    listen();
  } else if (strcmp(type, "time_sync") == 0) {
    onTimeSync(doc);
  } else if (strcmp(type, "drive") == 0) {
    animatronicsDrive(doc["jaw"] | false, doc["eyes"] | false);
  } else if (strcmp(type, "eyes") == 0) {
    const char *pose = doc["pose"] | "open";
    if (!animatronicsEyesNamed(pose, doc["ms"] | 0)) Serial.printf("link: no eye pose \"%s\"\n", pose);
  } else if (strcmp(type, "calibration_preview") == 0) {
    // Calibration page dragging a slider.
    animatronicsPreview(doc["key"] | "", doc["value"] | 0);
  } else if (strcmp(type, "servo") == 0) {
    // The same, from a server from before calibration fields.
    animatronicsManual(doc["joint"] | "", doc["angle"] | 90);
  } else if (strcmp(type, "calibration_save") == 0) {
    // One value per setting, by key; any missing keeps what's stored.
    int values[CAL_MAX_FIELDS];
    for (int i = 0; i < animatronicsCalCount(); i++) {
      values[i] = doc[animatronicsCalField(i).key] | animatronicsCalValue(i);
    }
    animatronicsSaveCalibration(values);
    sendCalibration();  // confirms what was stored
  } else if (strcmp(type, "calibrate_end") == 0) {
    animatronicsEndManual();
  } else {
    // Unknown messages are ignored so the server can grow ahead of firmware.
    Serial.printf("link: ignoring \"%s\"\n", type);
  }
}

static void onEvent(WStype_t type, uint8_t *payload, size_t length) {
  switch (type) {
    case WStype_CONNECTED:
      Serial.printf("link: connected to server (free heap %u, lowest %u, largest block %u)\n",
                    ESP.getFreeHeap(), ESP.getMinFreeHeap(), ESP.getMaxAllocHeap());
      connected = true;
      sendHello();
      listen();
      resetClockSync(millis());
      break;
    case WStype_DISCONNECTED:
      if (connected) Serial.println("link: disconnected from server");
      if (connected && route == ROUTE_TUNNEL) tunnelDropped = true;
      connected = false;
      animatronicsEndManual();
      animatronicsDrive(false, false);  // back to animating itself
      clearTrack();
      speaking = false;
      audioOff();
      frameLogStartPrinting();
      break;
    case WStype_TEXT:
      onText(payload, length);
      break;
    case WStype_ERROR:
      // On the tunnel this is usually Cloudflare Access refusing the token.
      Serial.printf("link: connection error%s\n",
                    route == ROUTE_TUNNEL ? " (tunnel: check the Access client ID/secret)" : "");
      break;
    case WStype_BIN: {
      if (!speaking) break;
      bool ok;
      if (jawMs) {
        ok = onTrackedAudio(payload, length);
      } else {
        ok = audioSpeakWrite(payload, length);
        if (!ok) Serial.println("link: speaker buffer full, dropped audio");
      }
      frameLogAdd(length, !ok);
      break;
    }
    default:
      break;
  }
}

// --- WiFi setup ---

// "https://medusa.example.com/" -> "medusa.example.com"; the tunnel is always
// wss on 443 at /ws.
static String cleanTunnelHost(String host) {
  host.trim();
  int scheme = host.indexOf("://");
  if (scheme >= 0) host = host.substring(scheme + 3);
  int slash = host.indexOf('/');
  if (slash >= 0) host = host.substring(0, slash);
  return host;
}

// FNV-1a, to tell whether this build's tunnel defaults are new.
static uint32_t hashText(uint32_t h, const char *text) {
  for (; *text; text++) h = (h ^ (uint8_t)*text) * 16777619u;
  return (h ^ 0xFF) * 16777619u;  // separator, so "ab"+"c" != "a"+"bc"
}

// Keys are at most 15 characters (NVS limit).
static void loadTunnelConfig() {
  // The first boot of a build with new .env values saves them (so a new token
  // just needs a reflash). Until the .env changes again, the setup page wins.
  uint32_t build = hashText(hashText(hashText(2166136261u, ROBOT_HEAD_TUNNEL_HOST),
                                     ROBOT_HEAD_CLIENT_ID),
                            ROBOT_HEAD_CLIENT_SECRET);
  bool hasDefaults = strlen(ROBOT_HEAD_TUNNEL_HOST) > 0 || strlen(ROBOT_HEAD_CLIENT_ID) > 0 ||
                     strlen(ROBOT_HEAD_CLIENT_SECRET) > 0;
  if (hasDefaults && prefs.getUInt("tunnel_build", 0) != build) {
    Serial.println("link: saving tunnel settings from this build");
    prefs.putString("tunnel_host", cleanTunnelHost(ROBOT_HEAD_TUNNEL_HOST));
    prefs.putString("cf_client_id", ROBOT_HEAD_CLIENT_ID);
    prefs.putString("cf_secret", ROBOT_HEAD_CLIENT_SECRET);
    prefs.putUInt("tunnel_build", build);
  }
  tunnelHost = prefs.getString("tunnel_host", "");
  cfClientId = prefs.getString("cf_client_id", "");
  cfClientSecret = prefs.getString("cf_secret", "");
}

static void saveSetupParams() {
  serverHost = hostParam->getValue();
  serverHost.trim();
  serverPort = atoi(portParam->getValue());
  if (serverPort <= 0) serverPort = DEFAULT_SERVER_PORT;
  prefs.putString("host", serverHost);
  prefs.putInt("port", serverPort);
  Serial.printf("link: server set to %s:%d\n",
                serverHost.isEmpty() ? "(auto)" : serverHost.c_str(), serverPort);

  tunnelHost = cleanTunnelHost(tunnelHostParam->getValue());
  cfClientId = cfIdParam->getValue();
  cfClientId.trim();
  // The secret is never shown: blank keeps the saved one, "-" clears it.
  String secret = cfSecretParam->getValue();
  secret.trim();
  if (secret == "-") cfClientSecret = "";
  else if (!secret.isEmpty()) cfClientSecret = secret;
  cfSecretParam->setValue("", 100);
  prefs.putString("tunnel_host", tunnelHost);
  prefs.putString("cf_client_id", cfClientId);
  prefs.putString("cf_secret", cfClientSecret);
  Serial.printf("link: tunnel %s, client ID %s, secret %s\n",
                tunnelHost.isEmpty() ? "off" : tunnelHost.c_str(),
                cfClientId.isEmpty() ? "not set" : "set", cfClientSecret.isEmpty() ? "not set" : "set");

  // Reconnect to the new address.
  if (wsStarted) ws.disconnect();
  wsStarted = false;
  route = ROUTE_LAN;
  tunnelFailed = false;
  lanSearchSince = millis();
  nextDiscovery = 0;
}

static void onSetupTimeout() {
  // Nobody finished setup; reboot and try the saved network again.
  Serial.println("link: setup timed out, rebooting");
  ESP.restart();
}

// --- Server ---

// Asks the LAN for a server with mDNS.
static bool findOnLan(String &host, int &port) {
  Serial.println("link: looking for a server on the network...");
  if (MDNS.queryService(SERVER_MDNS_SERVICE, "tcp") <= 0) {
    Serial.println("link: no server found (is it running?)");
    return false;
  }
  host = MDNS.IP(0).toString();
  port = MDNS.port(0);
  return true;
}

static bool tunnelConfigured() {
  return !tunnelHost.isEmpty() && !cfClientId.isEmpty() && !cfClientSecret.isEmpty();
}

static void connectPlain(const String &host, int port, Route via) {
  Serial.printf("link: connecting to ws://%s:%d/ws\n", host.c_str(), port);
  ws.setExtraHeaders(ORIGIN_HEADER);
  ws.begin(host, port, "/ws");
  route = via;
}

// wss through Cloudflare, with the Access service token on the upgrade request.
// No fingerprint or CA, so the library skips certificate checks.
static void connectTunnel() {
  // TLS needs big unbroken blocks. If the heap is too chopped up, it can't
  // connect again until a reboot, so reboot now rather than lose the head.
  if (ESP.getMaxAllocHeap() < TLS_MIN_BLOCK) {
    Serial.printf("link: largest free block %u, too small for TLS; rebooting\n",
                  ESP.getMaxAllocHeap());
    delay(100);
    ESP.restart();
  }
  String headers = String(ORIGIN_HEADER) + "\r\nCF-Access-Client-Id: " + cfClientId +
            "\r\nCF-Access-Client-Secret: " + cfClientSecret;
  Serial.printf("link: connecting to wss://%s/ws (free heap %u)\n",
                tunnelHost.c_str(), ESP.getFreeHeap());
  ws.setExtraHeaders(headers.c_str());  // the library keeps a copy
  ws.beginSSL(tunnelHost.c_str(), 443, "/ws");
  route = ROUTE_TUNNEL;
}

// Order: the saved fixed address; else the LAN (mDNS); else, once the LAN has
// had SERVER_REDISCOVER_MS to answer, the tunnel. With TUNNEL_FIRST, the
// tunnel goes before the LAN unless it just failed.
static void startServer(unsigned long now) {
  if (!serverHost.isEmpty()) {
    connectPlain(serverHost, serverPort, ROUTE_FIXED);
  } else if (TUNNEL_FIRST && tunnelConfigured() && !tunnelFailed) {
    connectTunnel();
  } else {
    String host;
    int port;
    if (findOnLan(host, port)) {
      connectPlain(host, port, ROUTE_LAN);
    } else if (tunnelConfigured() && millis() - lanSearchSince >= SERVER_REDISCOVER_MS) {
      connectTunnel();
    } else {
      nextDiscovery = millis() + DISCOVERY_RETRY_MS;
      return;
    }
  }
  wsStarted = true;
  tunnelDropped = false;
  lastServerSeen = now;
}

// Drops the current connection and starts the search over.
static void restartSearch(unsigned long now) {
  // A tunnel that never connected goes to the back of the queue once.
  tunnelFailed = route == ROUTE_TUNNEL && !connected;
  ws.disconnect();  // also frees a half-open client
  wsStarted = false;
  tunnelDropped = false;
  lanSearchSince = now;
  nextDiscovery = now;
}

// --- WiFi updates ---
//
// pio run -e ota -t upload --upload-port <hostname>.local
// The upload blocks loop() until it's done, then the head reboots.

static void beginOta() {
  ArduinoOTA.setHostname(hostname);
  ArduinoOTA.setMdnsEnabled(false);  // MDNS is already running under this name
  if (strlen(ROBOT_HEAD_OTA_PASSWORD) > 0) ArduinoOTA.setPassword(ROBOT_HEAD_OTA_PASSWORD);
  ArduinoOTA.onStart([]() {
    Serial.println("link: updating over WiFi...");
    ws.disconnect();
    audioOff();
    neopixelWrite(LED_PIN, 0x10, 0, 0x14);  // purple
  });
  ArduinoOTA.onEnd([]() { Serial.println("link: update done, rebooting"); });
  ArduinoOTA.onError([](ota_error_t error) {
    Serial.printf("link: update failed (error %u)\n", error);
  });
  ArduinoOTA.begin();
  MDNS.enableArduino(3232, strlen(ROBOT_HEAD_OTA_PASSWORD) > 0);
  Serial.printf("link: WiFi updates on, %s\n",
                strlen(ROBOT_HEAD_OTA_PASSWORD) > 0 ? "password set" : "NO password");
}

// ---

void linkBegin(bool openSetup) {
  prefs.begin("link");
  serverHost = prefs.getString("host", "");
  serverPort = prefs.getInt("port", DEFAULT_SERVER_PORT);
  loadTunnelConfig();

  // The parameter defaults show the saved values on the setup page.
  static char portText[8];
  snprintf(portText, sizeof(portText), "%d", serverPort);
  hostParam = new WiFiManagerParameter("host", "Server address (blank = find automatically)",
                                       serverHost.c_str(), 63);
  portParam = new WiFiManagerParameter("port", "Server port", portText, 5);
  // Used away from home, when nothing answers on the LAN.
  tunnelHostParam = new WiFiManagerParameter(
      "tunnel_host", "Tunnel host, for away from home (blank = off)", tunnelHost.c_str(), 63);
  cfIdParam = new WiFiManagerParameter("cf_client_id", "Tunnel client ID (ends in .access)",
                                       cfClientId.c_str(), 63);
  cfSecretParam = new WiFiManagerParameter(
      "cf_secret",
      cfClientSecret.isEmpty() ? "Tunnel client secret: not set"
                               : "Tunnel client secret: set (blank = keep, - = clear)",
      "", 100, "type='password' autocomplete='off'");

  WiFi.mode(WIFI_STA);
  uint8_t mac[6];
  WiFi.macAddress(mac);
  snprintf(hostname, sizeof(hostname), "%s-%02x%02x", HOSTNAME, mac[4], mac[5]);
  wifiManager.setHostname(hostname);
  wifiManager.addParameter(hostParam);
  wifiManager.addParameter(portParam);
  wifiManager.addParameter(tunnelHostParam);
  wifiManager.addParameter(cfIdParam);
  wifiManager.addParameter(cfSecretParam);
  wifiManager.setSaveParamsCallback(saveSetupParams);
  wifiManager.setConfigPortalTimeoutCallback(onSetupTimeout);
  wifiManager.setConfigPortalTimeout(SETUP_PORTAL_TIMEOUT_MS / 1000);
  wifiManager.setConnectTimeout(20);
  // Keep the servos and button alive while the setup page is up.
  wifiManager.setConfigPortalBlocking(false);

  if (openSetup) {
    Serial.printf("link: setup requested, join \"%s\" from a phone\n", SETUP_AP_NAME);
    wifiManager.startConfigPortal(SETUP_AP_NAME);
  } else if (!wifiManager.autoConnect(SETUP_AP_NAME)) {
    Serial.printf("link: no known WiFi, join \"%s\" from a phone\n", SETUP_AP_NAME);
  }

  ws.onEvent(onEvent);
  ws.setReconnectInterval(2000);
  ws.enableHeartbeat(10000, 3000, 2);
}

void linkUpdate() {
  if (wifiManager.getConfigPortalActive()) wifiManager.process();
  if (WiFi.status() != WL_CONNECTED) return;

  unsigned long now = millis();
  if (!wifiReady) {
    // Modem sleep adds big latency spikes to streaming audio.
    WiFi.setSleep(false);
    MDNS.begin(hostname);
    Serial.printf("link: on WiFi as %s (%s.local)\n", WiFi.localIP().toString().c_str(), hostname);
    beginOta();
    if (tunnelConfigured()) Serial.printf("link: tunnel %s, %s\n", tunnelHost.c_str(),
                    TUNNEL_FIRST ? "tried before the LAN" : "if the LAN has no server");
    wifiReady = true;
    lanSearchSince = now;
  }

  ArduinoOTA.handle();

  if (!wsStarted) {
    if ((long)(now - nextDiscovery) >= 0) startServer(now);
    return;
  }

  // Backpressure: while the speaker buffer can't take another frame, leave the
  // socket unread so TCP slows the server down instead of audio being dropped.
  // Give up after a while in case playback has stalled, so pings still run.
  static unsigned long holdingSince = 0, lastUpdate = 0, lastHeld = 0;
  maxLoopGap = max(maxLoopGap, (uint32_t)(now - lastUpdate));
  lastUpdate = now;
  bool hold = speaking && audioSpeakSpace() < SPEAKER_BACKPRESSURE_BYTES;
  if (hold) {
    if (!holdingSince) holdingSince = now;
    heldMs += now - lastHeld;
    hold = now - holdingSince < BACKPRESSURE_MAX_MS;
  } else {
    holdingSince = 0;
  }
  lastHeld = now;
  if (!hold) {
    unsigned long start = millis();
    ws.loop();
    maxWsLoop = max(maxWsLoop, (uint32_t)(millis() - start));
  }
  if (tunnelDropped) {
    if (TUNNEL_FIRST) {
      tunnelDropped = false;  // the library reconnects the tunnel by itself
    } else {
      // Maybe we're home again: try the LAN before the tunnel.
      restartSearch(now);
      return;
    }
  }
  if (connected) {
    lastServerSeen = now;
  } else if (serverHost.isEmpty() && now - lastServerSeen > SERVER_REDISCOVER_MS) {
    // The server may have moved (or the tunnel won't let us in); look it up again.
    restartSearch(now);
    return;
  }
  if (!connected) return;

  static int16_t frame[MIC_FRAME_SAMPLES];
  while (audioReadMicFrame(frame)) gateFrame(frame);

  if ((long)(now - nextSync) >= 0) sendTimeSync(now);
  if (speaking && jawMs) playTrack();
  if (!speaking) frameLogPrintSome();
  if (speaking && audioTakePlaybackFinished()) {
    Serial.println("link: reply finished playing");
    frameLogStartPrinting();
    sendEvent("playback_done");
    listen();
  }
}

LinkState linkState() {
  if (wifiManager.getConfigPortalActive() && WiFi.status() != WL_CONNECTED) return LINK_SETUP;
  if (WiFi.status() != WL_CONNECTED) return LINK_NO_WIFI;
  return connected ? LINK_CONNECTED : LINK_NO_SERVER;
}
