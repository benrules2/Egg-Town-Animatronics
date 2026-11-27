// Pumpkin LED eyes (-DPUMPKIN_EYES, pio run -e pumpkin). Each eye is a cross:
// a vertical bar of 3 LEDs and 2 side LEDs. See experiments/pumpkin-eyes.
#ifdef PUMPKIN_EYES

#include "pumpkin_eyes.h"

#include <Arduino.h>
#include "config.h"

// --- Config: channel -> pin. Remap here. ---
// Each eye's vertical bar has its own pin (so one eye can wink); both eyes'
// side LEDs share one. G21 is the jaw servo. Active high, through resistors.
constexpr int LEFT_V_PIN = 25;
constexpr int RIGHT_V_PIN = 26;  // Grove
constexpr int SIDES_PIN = 32;    // Grove, both eyes
enum { LEFT_V, RIGHT_V, SIDES, NUM_CHANNELS };
static const int PINS[NUM_CHANNELS] = {LEFT_V_PIN, RIGHT_V_PIN, SIDES_PIN};

// LEDC channels for the eyes. ESP32Servo takes its channels from 0 up, so
// these come from the top.
constexpr int FIRST_LEDC_CHANNEL = 12;
constexpr uint32_t PWM_FREQ = 30000;  // Hz, above hearing
constexpr uint8_t PWM_BITS = 11;      // the most 30 kHz allows
constexpr uint32_t PWM_MAX = (1 << PWM_BITS) - 1;
constexpr float GAMMA = 2.2f;  // perceptual brightness curve
// Calibrated on the server's page (pumpkinEyesLevels); config.h has the defaults.
static float masterBrightness = EYES_BRIGHTNESS / 100.0f;  // scales everything (perceptual, 0..1)
static float idleLevel = EYES_IDLE / 100.0f;               // resting glow
static float talkFloor = EYES_TALK_FLOOR / 100.0f;         // glow between syllables while talking
static float hold = -1;                                    // calibrating: steady at this level

static void setLevel(int ch, float brightness) {
  brightness = constrain(brightness, 0.0f, 1.0f) * masterBrightness;
  ledcWrite(FIRST_LEDC_CHANNEL + ch, (uint32_t)(powf(brightness, GAMMA) * PWM_MAX + 0.5f));
}

// One eye: vertical bar and sides, 0..1.
struct Eye {
  float v, h;
};
constexpr Eye OPEN = {1, 1}, SHUT = {0, 0}, LINE = {0, 1};

// The sides are shared, so they take the brighter of the two eyes.
static void showEyes(Eye left, Eye right, float b) {
  setLevel(LEFT_V, left.v * b);
  setLevel(RIGHT_V, right.v * b);
  setLevel(SIDES, max(left.h, right.h) * b);
}

// Brightness cap for the flashing effects; they also flash at most ~3 times a
// second (the photosensitive-safety guideline). Keep it that way.
constexpr float FLASH_LEVEL = 0.45f;

static void setAll(float b) {
  for (int ch = 0; ch < NUM_CHANNELS; ch++) setLevel(ch, b);
}

// --- Animations ---
// The eyes show a held pose (open, or one the server holds there) with at
// most one one-shot playing over it; when that ends, the held pose is back.
// Shape poses take `b`, the glow (resting, or following the voice); effects
// set their own levels.
enum Anim {
  A_OPEN, A_SHUT,
  // one-shots
  A_BLINK, A_SURPRISED, A_WINK, A_GLARE, A_SPIN, A_LIGHTNING, A_YAWN,
  // held
  A_SQUINT, A_CAT, A_COMPUTING, A_SCANNER, A_HEARTBEAT, A_CRAZY, A_ASLEEP,
};
struct AnimInfo {
  const char *name;
  unsigned long ms;  // one-shot length; 0: held
};
static const AnimInfo ANIMS[] = {
    {"open", 0},       {"shut", 0},
    {"blink", BLINK_MS}, {"surprised", EXTREME_HOLD_MS}, {"wink", 1200}, {"glare", 2000},
    {"spin", 1400},    {"lightning", 1100}, {"yawn", 2100},
    {"squint", 0},     {"cat", 0},     {"computing", 0}, {"scanner", 0},
    {"heartbeat", 0},  {"crazy", 0},   {"asleep", 0},
};
constexpr int NUM_ANIMS = sizeof(ANIMS) / sizeof(ANIMS[0]);

static Anim base = A_OPEN;
static unsigned long baseAt = 0, baseUntil = 0;  // baseUntil 0: until told otherwise
static int overlay = -1;  // one-shot playing, or -1
static unsigned long overlayAt = 0, overlayMs = 0;
static bool triple = false;  // this lightning strike flashes three times
// Voice brightness 0..1, smoothed: fast attack, slower release.
static float talk = 0;
static unsigned long lastRender = 0;

// Computing: each channel snaps randomly on or off, like mainframe data lights.
static void drawComputing(unsigned long t, bool restart) {
  static bool on[NUM_CHANNELS];
  static unsigned long next[NUM_CHANNELS];
  for (int ch = 0; ch < NUM_CHANNELS; ch++) {
    if (restart) next[ch] = 0;
    if (t >= next[ch]) {
      on[ch] = random(100) < 55;
      next[ch] = t + random(330, 700);
    }
    setLevel(ch, on[ch] ? FLASH_LEVEL : 0);
  }
}

// One frame of `a`, `t` ms in.
static void draw(Anim a, unsigned long t, float b, bool restart) {
  switch (a) {
    case A_OPEN: showEyes(OPEN, OPEN, b); break;
    case A_SHUT: setAll(0); break;
    case A_BLINK: {
      // Lid coming down: the cross squashes to a line, goes dark, and back.
      float p = (float)t / BLINK_MS;
      Eye e = p < 0.25f ? LINE : p < 0.7f ? SHUT : p < 1 ? LINE : OPEN;
      showEyes(e, e, b);
      break;
    }
    case A_SURPRISED: {
      // Snap to full, then ease back down to the glow.
      float k = min(1.0f, (float)t / overlayMs);
      showEyes(OPEN, OPEN, 1.0f - (1.0f - b) * k * k);
      break;
    }
    case A_WINK:  // the left eye closes to a line and holds it
      showEyes(t > 200 && t < 1000 ? LINE : OPEN, OPEN, b);
      break;
    case A_GLARE: {
      // Snap to full, hold, then fade back to the glow.
      float k = t < 200 ? 0 : min(1.0f, (t - 200) / 1800.0f);
      showEyes(OPEN, OPEN, 1.0f - (1.0f - b) * k);
      break;
    }
    case A_SPIN: {
      // The cross fades between vertical and sides, like it's turning.
      float v = 0.5f + 0.5f * cosf(t * 2 * PI / 700.0f);
      showEyes({v, 1 - v}, {v, 1 - v}, 1);
      break;
    }
    case A_LIGHTNING: {
      // Dark, then a double (sometimes triple) flash.
      float f = (t >= 200 && t < 260)               ? FLASH_LEVEL
                : (t >= 540 && t < 600)             ? 0.8f * FLASH_LEVEL
                : (triple && t >= 880 && t < 930)   ? 0.5f * FLASH_LEVEL
                                                    : 0;
      setAll(f);
      break;
    }
    case A_YAWN: {
      // Lids droop to a dim line, then snap awake.
      if (t >= 1800) {
        showEyes(OPEN, OPEN, b);
        break;
      }
      float k = t / 1800.0f;
      Eye e = {1 - k, 1 - 0.7f * k};
      showEyes(e, e, b);
      break;
    }
    case A_SQUINT:  // suspicious: bright sides, vertical barely on
      showEyes({0.12f, 1}, {0.12f, 1}, b);
      break;
    case A_CAT: {
      // Cat eyes: vertical bars only, breathing.
      float v = 0.6f + 0.4f * sinf(t * 2 * PI / 1250.0f);
      showEyes({v, 0}, {v, 0}, b);
      break;
    }
    case A_COMPUTING: drawComputing(t, restart); break;
    case A_SCANNER: {
      // One channel at a time, hard steps: left, sides, right, sides...
      static const int ORDER[] = {LEFT_V, SIDES, RIGHT_V, SIDES};
      int on = ORDER[(t / 150) % 4];
      for (int ch = 0; ch < NUM_CHANNELS; ch++) setLevel(ch, ch == on ? FLASH_LEVEL : 0);
      break;
    }
    case A_HEARTBEAT: {
      // Lub-dub: two quick pulses, then a pause.
      auto pulse = [](long dt) {
        if (dt < 0 || dt > 200) return 0.0f;
        return dt < 30 ? dt / 30.0f : expf(-(dt - 30) / 60.0f);
      };
      long p = t % 1200;
      setAll(max(pulse(p), 0.7f * pulse(p - 250)));
      break;
    }
    case A_CRAZY: {
      // Like spin, faster, the eyes out of step.
      float v = 0.5f + 0.5f * cosf(t * 2 * PI / 300.0f);
      showEyes({v, 1 - v}, {1 - v, v}, 1);
      break;
    }
    case A_ASLEEP:  // a dim line, breathing slowly
      showEyes(LINE, LINE, 0.12f + 0.08f * sinf(t * 2 * PI / 4000.0f));
      break;
  }
}

static int findAnim(const char *name) {
  for (int i = 0; i < NUM_ANIMS; i++) {
    if (strcmp(ANIMS[i].name, name) == 0) return i;
  }
  return -1;
}

static bool restartBase = false, restartOverlay = false;

static void play(int a, unsigned long ms, unsigned long now) {
  overlay = a;
  overlayAt = now;
  overlayMs = ms;
  restartOverlay = true;
  if (a == A_LIGHTNING) triple = random(3) == 0;
}

static void holdBase(Anim a, unsigned long holdMs, unsigned long now) {
  base = a;
  baseAt = now;
  baseUntil = holdMs ? now + holdMs : 0;
  restartBase = true;
  overlay = -1;
}

int pumpkinEyesPoseCount() {
  return NUM_ANIMS - 1;  // all but "shut" (that's blink held)
}

const char *pumpkinEyesPoseName(int i) {
  return ANIMS[i < A_SHUT ? i : i + 1].name;
}

bool pumpkinEyesShow(const char *pose, unsigned long holdMs, unsigned long now) {
  int a = findAnim(pose);
  if (a < 0 || a == A_SHUT) return false;
  if (a == A_OPEN) {
    holdBase(A_OPEN, 0, now);
  } else if (a == A_BLINK && holdMs == 0) {
    holdBase(A_SHUT, 0, now);  // eyes closed (the room's asleep)
  } else if (ANIMS[a].ms) {
    play(a, a == A_SURPRISED && holdMs ? holdMs : ANIMS[a].ms, now);
  } else {
    holdBase((Anim)a, holdMs, now);
  }
  return true;
}

void pumpkinEyesLevels(float brightness, float idle, float floorLevel) {
  masterBrightness = brightness;
  idleLevel = idle;
  talkFloor = floorLevel;
}

void pumpkinEyesHold(float level) {
  hold = level;
}

void pumpkinEyesPose(EyePose p, unsigned long now) {
  if (p == EYES_OPEN) {
    // One-shots finish by themselves; this only lets go of a held pose.
    if (base != A_OPEN) holdBase(A_OPEN, 0, now);
  } else {
    play(p == EYES_BLINK ? A_BLINK : A_SURPRISED, p == EYES_BLINK ? BLINK_MS : EXTREME_HOLD_MS, now);
  }
}

void pumpkinEyesRandom(unsigned long now) {
  static const Anim FUN[] = {A_SURPRISED, A_WINK, A_GLARE, A_SPIN, A_LIGHTNING, A_YAWN};
  Anim a = FUN[random(sizeof(FUN) / sizeof(FUN[0]))];
  Serial.printf("eyes: %s\n", ANIMS[a].name);
  play(a, ANIMS[a].ms, now);
}

void pumpkinEyesRender(unsigned long now, int level) {
  float dt = (now - lastRender) / 1000.0f;
  lastRender = now;
  float target = level > TALK_LEVEL ? min(1.0f, (float)(level - TALK_LEVEL) / (LOUD_LEVEL - TALK_LEVEL)) : 0;
  talk += (target - talk) * min(1.0f, (target > talk ? 30.0f : 8.0f) * dt);

  if (hold >= 0) {
    showEyes(OPEN, OPEN, hold);
    return;
  }
  // The glow: resting with a slight candle wobble, or the voice when talking.
  float b = talk > 0.02f ? talkFloor + (1 - talkFloor) * talk
                         : idleLevel * (0.92f + 0.08f * sinf(now / 900.0f) * sinf(now / 370.0f));
  if (baseUntil && (long)(now - baseUntil) >= 0) holdBase(A_OPEN, 0, now);
  if (overlay >= 0 && now - overlayAt >= overlayMs) {
    overlay = -1;
    restartBase = true;  // the held pose's effects pick up afresh
  }
  if (overlay >= 0) {
    draw((Anim)overlay, now - overlayAt, b, restartOverlay);
    restartOverlay = false;
  } else {
    draw(base, now - baseAt, b, restartBase);
    restartBase = false;
  }
}

void pumpkinEyesBegin() {
  for (int ch = 0; ch < NUM_CHANNELS; ch++) {
    ledcSetup(FIRST_LEDC_CHANNEL + ch, PWM_FREQ, PWM_BITS);
    ledcAttachPin(PINS[ch], FIRST_LEDC_CHANNEL + ch);
    setLevel(ch, 0);
  }
  Serial.printf("eyes: LEDs, left vertical G%d, right vertical G%d, sides G%d\n", LEFT_V_PIN,
                RIGHT_V_PIN, SIDES_PIN);
  lastRender = millis();
}

#endif  // PUMPKIN_EYES
