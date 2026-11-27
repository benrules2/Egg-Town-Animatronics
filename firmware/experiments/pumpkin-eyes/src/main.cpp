// Pumpkin eyes: LED eye animations for a talking pumpkin, on an M5Stack Atom
// Echo. Cycles through the animations (ANIM_MS each); the button skips to the
// next one. The name prints over serial.
//
// No I2S: the Echo's speaker/mic are never started. The speaker amp's clock
// and data pins (19, 22) are held low so it stays silent.
// WiFi is only used for updates (ArduinoOTA) and never blocks the animation.

#include <Arduino.h>
#include <ArduinoOTA.h>
#include <ESPmDNS.h>
#include <WiFi.h>

// --- Config: channel -> pin -> position. Remap here. ---
// Each eye is a cross: a vertical bar of 3 LEDs and 2 side LEDs, one channel
// each. Active high: pin -> resistor -> LED anode(s), cathodes to GND.
// Keep this order (left V, left sides, right V, right sides); just change pins.
struct EyeChannel {
  int pin;
  const char *position;
};
static const EyeChannel CHANNELS[] = {
    {25, "left eye vertical"},   // borrowed from the DAC pins while prototyping
    {21, "left eye sides"},
    {26, "right eye vertical"},  // Grove
    {32, "right eye sides"},     // Grove
};
constexpr int NUM_CHANNELS = sizeof(CHANNELS) / sizeof(CHANNELS[0]);
constexpr int LEFT_V = 0, LEFT_H = 1, RIGHT_V = 2, RIGHT_H = 3;

// Speaker amp bit clock and data: held low so the amp has nothing to play.
static const int QUIET_PINS[] = {19, 22};

constexpr int BUTTON_PIN = 39;          // Atom Echo front button, active low
constexpr int LED_PIN = 27;             // Atom Echo SK6812 status LED
constexpr uint32_t PWM_FREQ = 30000;    // Hz, above hearing (no coil whine/amp buzz)
constexpr uint8_t PWM_BITS = 11;        // 0..2047 duty; the most 30 kHz allows
constexpr uint32_t PWM_MAX = (1 << PWM_BITS) - 1;
constexpr float GAMMA = 2.2f;           // perceptual brightness curve
constexpr float MASTER_BRIGHTNESS = 0.5f;  // scales every animation (perceptual, 0..1)
constexpr unsigned long DEBOUNCE_MS = 30;
constexpr unsigned long ANIM_MS = 2500;  // time on each animation
// Brightness cap for the flashing animations. They also flash at most ~3 times
// a second (the photosensitive-safety guideline); keep it that way.
constexpr float FLASH_LEVEL = 0.45f;
// Stay on this one animation instead of cycling (nullptr to cycle).
constexpr const char *ONLY_ANIMATION = "identify";
constexpr const char *HOSTNAME = "pumpkin";  // + last 4 hex digits of the MAC

#ifndef PUMPKIN_WIFI_SSID
#define PUMPKIN_WIFI_SSID ""
#endif
#ifndef PUMPKIN_WIFI_PASSWORD
#define PUMPKIN_WIFI_PASSWORD ""
#endif
#ifndef ROBOT_HEAD_OTA_PASSWORD
#define ROBOT_HEAD_OTA_PASSWORD ""
#endif

// --- Output ---

// brightness 0..1 (perceptual) -> gamma-corrected duty.
static void setLevel(int ch, float brightness) {
  brightness = constrain(brightness, 0.0f, 1.0f) * MASTER_BRIGHTNESS;
  ledcWrite(ch, (uint32_t)(powf(brightness, GAMMA) * PWM_MAX + 0.5f));
}

static void setAll(float brightness) {
  for (int ch = 0; ch < NUM_CHANNELS; ch++) setLevel(ch, brightness);
}

// --- Talk-sync stub ---
// Placeholder audio level 0..1. Later this follows the voice (mic/DAC
// envelope); for now it fakes syllables so the animation can be tuned.
static float audioLevel(unsigned long now) {
  static unsigned long nextSyllable = 0;
  static float target = 0, level = 0;
  static unsigned long last = 0;
  if (now >= nextSyllable) {
    bool pause = random(100) < 15;
    target = pause ? 0 : random(40, 101) / 100.0f;
    nextSyllable = now + (pause ? random(250, 600) : random(80, 220));
  }
  float dt = (now - last) / 1000.0f;
  last = now;
  // Fast attack, slower release, like an envelope follower.
  float rate = target > level ? 30.0f : 8.0f;
  level += (target - level) * min(1.0f, rate * dt);
  return level;
}

// --- Animations (each called every loop with time since it started) ---

// One eye's brightness: vertical bar and side LEDs, 0..1.
struct Eye {
  float v, h;
};
constexpr Eye OPEN = {1, 1}, SHUT = {0, 0}, LINE = {0, 1}, SLIT = {1, 0};

static void showEyes(Eye left, Eye right) {
  setLevel(LEFT_V, left.v);
  setLevel(LEFT_H, left.h);
  setLevel(RIGHT_V, right.v);
  setLevel(RIGHT_H, right.h);
}

// Lid coming down: the cross squashes to a line, goes dark, and back. dt is ms
// since the blink began; outside the blink the eye is open.
static Eye blinkShape(long dt) {
  if (dt < 0) return OPEN;
  if (dt < 50) return LINE;
  if (dt < 130) return SHUT;
  if (dt < 180) return LINE;
  return OPEN;
}

static void animOpen(unsigned long) { showEyes(OPEN, OPEN); }

// Wiring check: one channel at a time, 1.5 s each, printing its pin.
static void animIdentify(unsigned long t) {
  static int shown = -1;
  static unsigned long last = 0;
  if (t < last) shown = -1;  // restarted
  last = t;
  int on = (t / 1500) % NUM_CHANNELS;
  if (on != shown) {
    shown = on;
    Serial.printf("  GPIO %d: %s\n", CHANNELS[on].pin, CHANNELS[on].position);
  }
  for (int ch = 0; ch < NUM_CHANNELS; ch++) setLevel(ch, ch == on ? 1 : 0);
}

// Wiring check: both vertical bars, then both pairs of sides, 1 s each.
static void animSlitsSides(unsigned long t) {
  static int shown = -1;
  static unsigned long last = 0;
  if (t < last) shown = -1;  // restarted
  last = t;
  int phase = (t / 1000) % 2;
  if (phase != shown) {
    shown = phase;
    Serial.printf(phase ? "  sides: GPIO %d, %d\n" : "  verticals: GPIO %d, %d\n",
                  CHANNELS[phase ? LEFT_H : LEFT_V].pin, CHANNELS[phase ? RIGHT_H : RIGHT_V].pin);
  }
  showEyes(phase ? LINE : SLIT, phase ? LINE : SLIT);
}

// Two blinks, both eyes.
static void animBlink(unsigned long t) {
  Eye e = blinkShape((long)(t % 1250) - 500);
  showEyes(e, e);
}

// One eye closes to a line and holds it.
static Eye winkShape(unsigned long t) {
  return (t > 700 && t < 1500) ? LINE : OPEN;
}
static void animWinkLeft(unsigned long t) { showEyes(winkShape(t), OPEN); }
static void animWinkRight(unsigned long t) { showEyes(OPEN, winkShape(t)); }

// Cat eyes: vertical bars only, breathing.
static void animCatSlit(unsigned long t) {
  float b = 0.6f + 0.4f * sinf(t * 2 * PI / 1250.0f);
  showEyes({b, 0}, {b, 0});
}

// Suspicious: bright side LEDs, vertical barely on.
static void animSquint(unsigned long) { showEyes({0.12f, 1}, {0.12f, 1}); }

// Cross fades between vertical and sides, like it's rotating.
static void animSpin(unsigned long t) {
  float v = 0.5f + 0.5f * cosf(t * 2 * PI / 700.0f);
  showEyes({v, 1 - v}, {v, 1 - v});
}

// Crazy: like spin, but the eyes are out of step and faster.
static void animCrazy(unsigned long t) {
  float v = 0.5f + 0.5f * cosf(t * 2 * PI / 300.0f);
  showEyes({v, 1 - v}, {1 - v, v});
}

// Left eye, then right eye, back and forth.
static void animPingPong(unsigned long t) {
  bool left = (t / 300) % 2 == 0;
  showEyes(left ? OPEN : SHUT, left ? SHUT : OPEN);
}

// Lids droop to a dim line, then snap awake.
static void animSleepy(unsigned long t) {
  if (t >= 2100) {
    showEyes(OPEN, OPEN);
    return;
  }
  float k = min(1.0f, t / 1800.0f);
  Eye e = {1 - k, 1 - 0.7f * k};
  showEyes(e, e);
}

// Strobe: bursts of 3 flashes, everything at once.
static void animStrobe(unsigned long t) {
  unsigned long p = t % 1500;
  setAll(p < 3 * 330 && p % 330 < 80 ? FLASH_LEVEL : 0);
}

// Police: one eye flashes, then the other.
static void animPolice(unsigned long t) {
  unsigned long p = t % 660;
  bool flash = p % 330 < 100;
  bool left = p < 330;
  Eye on = {FLASH_LEVEL, FLASH_LEVEL};
  showEyes(flash && left ? on : SHUT, flash && !left ? on : SHUT);
}

// Scanner: one channel at a time, hard steps, around both eyes.
static void animScanner(unsigned long t) {
  static const int ORDER[] = {LEFT_V, LEFT_H, RIGHT_H, RIGHT_V};
  int on = ORDER[(t / 150) % NUM_CHANNELS];
  for (int ch = 0; ch < NUM_CHANNELS; ch++) setLevel(ch, ch == on ? FLASH_LEVEL : 0);
}

// Cross strobe: vertical and sides take turns flashing.
static void animCrossStrobe(unsigned long t) {
  unsigned long p = t % 700;
  float v = p < 120 ? FLASH_LEVEL : 0, h = (p >= 350 && p < 470) ? FLASH_LEVEL : 0;
  showEyes({v, h}, {v, h});
}

// Lightning: dark, then a double (sometimes triple) flash.
static void animLightning(unsigned long t) {
  static unsigned long strikeAt = 0, last = 0;
  static bool triple = false;
  if (t < last) strikeAt = 0;  // restarted
  last = t;
  if (t >= strikeAt + 1000) {  // schedule the next strike
    strikeAt = t + random(300, 1200);
    triple = random(3) == 0;
  }
  long dt = (long)t - (long)strikeAt;
  float b = 0;
  if (dt >= 0 && dt < 60) b = FLASH_LEVEL;
  else if (dt >= 340 && dt < 400) b = 0.8f * FLASH_LEVEL;
  else if (triple && dt >= 680 && dt < 730) b = 0.5f * FLASH_LEVEL;
  setAll(b);
}

// Computing: each channel snaps randomly on or off, like mainframe data lights.
static void animComputing(unsigned long t) {
  static bool on[NUM_CHANNELS];
  static unsigned long next[NUM_CHANNELS];
  static unsigned long last = 0;
  if (t < last) {  // restarted
    for (int ch = 0; ch < NUM_CHANNELS; ch++) next[ch] = 0;
  }
  last = t;
  for (int ch = 0; ch < NUM_CHANNELS; ch++) {
    if (t >= next[ch]) {
      on[ch] = random(100) < 55;
      next[ch] = t + random(330, 700);
    }
    setLevel(ch, on[ch] ? FLASH_LEVEL : 0);
  }
}

// Candle: each channel drifts toward a new random target at random intervals.
static void animFlicker(unsigned long t) {
  static float level[NUM_CHANNELS], target[NUM_CHANNELS];
  static unsigned long next[NUM_CHANNELS];
  static unsigned long last = 0;
  if (t < last) {  // restarted
    for (int ch = 0; ch < NUM_CHANNELS; ch++) next[ch] = 0;
    last = 0;
  }
  float dt = (t - last) / 1000.0f;
  last = t;
  for (int ch = 0; ch < NUM_CHANNELS; ch++) {
    if (t >= next[ch]) {
      target[ch] = random(100) < 8 ? random(15, 40) / 100.0f   // occasional dip
                                   : random(55, 101) / 100.0f;
      next[ch] = t + random(40, 160);
    }
    level[ch] += (target[ch] - level[ch]) * min(1.0f, 15.0f * dt);
    setLevel(ch, level[ch]);
  }
}

// Lub-dub: two quick pulses, then a pause.
static void animHeartbeat(unsigned long t) {
  constexpr unsigned long PERIOD_MS = 1200;
  unsigned long p = t % PERIOD_MS;
  // Each pulse: fast rise, decay over ~150ms.
  auto pulse = [](long dt) {
    if (dt < 0 || dt > 200) return 0.0f;
    return dt < 30 ? dt / 30.0f : expf(-(dt - 30) / 60.0f);
  };
  float b = max(pulse(p), 0.7f * pulse((long)p - 250));
  setAll(b);
}

// Snap to full, hold briefly, slow fade out.
static void animGlare(unsigned long t) {
  constexpr unsigned long HOLD_MS = 200, FADE_MS = 1800;
  float b = t < HOLD_MS             ? 1.0f
            : t < HOLD_MS + FADE_MS ? 1.0f - (float)(t - HOLD_MS) / FADE_MS
                                    : 0.0f;
  setAll(b);
}

// Brightness follows the (placeholder) audio level, over a dim glow.
static void animTalk(unsigned long) {
  setAll(0.1f + 0.9f * audioLevel(millis()));
}

struct Animation {
  const char *name;
  void (*update)(unsigned long t);
};
static const Animation ANIMATIONS[] = {
    {"open", animOpen},
    {"identify", animIdentify},
    {"slits/sides", animSlitsSides},
    {"blink", animBlink},
    {"wink left", animWinkLeft},
    {"wink right", animWinkRight},
    {"cat slit", animCatSlit},
    {"squint", animSquint},
    {"spin", animSpin},
    {"crazy", animCrazy},
    {"ping-pong", animPingPong},
    {"sleepy", animSleepy},
    {"strobe", animStrobe},
    {"police", animPolice},
    {"scanner", animScanner},
    {"cross strobe", animCrossStrobe},
    {"lightning", animLightning},
    {"computing", animComputing},
    {"flicker", animFlicker},
    {"heartbeat", animHeartbeat},
    {"glare", animGlare},
    {"talk-sync (stub)", animTalk},
};
constexpr int NUM_ANIMATIONS = sizeof(ANIMATIONS) / sizeof(ANIMATIONS[0]);

static int current = 0;
static unsigned long startedAt = 0;

static void startAnimation(int index) {
  current = index;
  startedAt = millis();
  Serial.printf("animation %d/%d: %s\n", index + 1, NUM_ANIMATIONS, ANIMATIONS[index].name);
}

// True once per press (debounced).
static bool buttonPressed(unsigned long now) {
  static bool stable = false, lastRaw = false;
  static unsigned long changedAt = 0;
  bool raw = digitalRead(BUTTON_PIN) == LOW;
  if (raw != lastRaw) {
    lastRaw = raw;
    changedAt = now;
  }
  if (now - changedAt >= DEBOUNCE_MS && raw != stable) {
    stable = raw;
    return stable;
  }
  return false;
}

// --- WiFi updates ---
// pio run -e ota -t upload --upload-port pumpkin-xxxx.local

static char hostname[24];
static bool otaStarted = false;

static void beginWifi() {
  uint8_t mac[6];
  WiFi.macAddress(mac);
  snprintf(hostname, sizeof(hostname), "%s-%02x%02x", HOSTNAME, mac[4], mac[5]);
  Serial.printf("hostname: %s\n", hostname);
  if (strlen(PUMPKIN_WIFI_SSID) == 0) {
    Serial.println("wifi: no network in .env, WiFi updates off");
    return;
  }
  WiFi.mode(WIFI_STA);
  WiFi.setHostname(hostname);
  WiFi.setAutoReconnect(true);
  WiFi.begin(PUMPKIN_WIFI_SSID, PUMPKIN_WIFI_PASSWORD);  // connects in the background
  Serial.printf("wifi: joining %s\n", PUMPKIN_WIFI_SSID);
}

static void handleWifi() {
  if (otaStarted) {
    ArduinoOTA.handle();
    return;
  }
  if (WiFi.status() != WL_CONNECTED) return;
  ArduinoOTA.setHostname(hostname);
  if (strlen(ROBOT_HEAD_OTA_PASSWORD) > 0) ArduinoOTA.setPassword(ROBOT_HEAD_OTA_PASSWORD);
  ArduinoOTA.onStart([]() {
    Serial.println("ota: updating over WiFi...");
    setAll(0);
    neopixelWrite(LED_PIN, 0x10, 0, 0x14);  // purple
  });
  ArduinoOTA.onEnd([]() { Serial.println("ota: done, rebooting"); });
  ArduinoOTA.onError([](ota_error_t e) { Serial.printf("ota: failed (error %u)\n", e); });
  ArduinoOTA.begin();
  otaStarted = true;
  Serial.printf("wifi: %s at %s, WiFi updates on (%s)\n", hostname,
                WiFi.localIP().toString().c_str(),
                strlen(ROBOT_HEAD_OTA_PASSWORD) > 0 ? "password set" : "NO password");
}

void setup() {
  Serial.begin(115200);
  pinMode(BUTTON_PIN, INPUT);
  neopixelWrite(LED_PIN, 0, 0, 0);
  for (int pin : QUIET_PINS) {
    pinMode(pin, OUTPUT);
    digitalWrite(pin, LOW);
  }
  for (int ch = 0; ch < NUM_CHANNELS; ch++) {
    ledcSetup(ch, PWM_FREQ, PWM_BITS);
    ledcAttachPin(CHANNELS[ch].pin, ch);
    ledcWrite(ch, 0);
    Serial.printf("channel %d: GPIO %d (%s)\n", ch, CHANNELS[ch].pin, CHANNELS[ch].position);
  }
  randomSeed(esp_random());
  Serial.println("Pumpkin eyes. Cycling animations; button: skip to next");
  beginWifi();
  int first = 0;
  for (int i = 0; ONLY_ANIMATION && i < NUM_ANIMATIONS; i++)
    if (strcmp(ANIMATIONS[i].name, ONLY_ANIMATION) == 0) first = i;
  startAnimation(first);
}

void loop() {
  unsigned long now = millis();
  bool timeUp = !ONLY_ANIMATION && now - startedAt >= ANIM_MS;
  if (buttonPressed(now) || timeUp) startAnimation((current + 1) % NUM_ANIMATIONS);
  ANIMATIONS[current].update(now - startedAt);
  handleWifi();
}
