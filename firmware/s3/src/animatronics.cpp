#include "animatronics.h"

#include <Arduino.h>
#include <ESP32Servo.h>
#include <Preferences.h>
#include "config.h"

// True once `now` has passed `deadline` (safe across millis() wraparound).
static bool reached(unsigned long now, unsigned long deadline) {
  return (long)(now - deadline) >= 0;
}

static unsigned long movingUntil = 0;

// Servo that only sends a new pulse width when the angle changes. With a
// speed limit it eases towards each new angle (update() steps it) instead of
// letting the servo run flat out, which is quieter.
struct Joint {
  Servo servo;
  float degPerMs = 0;  // 0: no limit, jump straight there
  int angle = -1;      // last angle written
  int target = -1;
  float pos = 0;
  unsigned long lastStep = 0;

  void begin(int pin) {
    servo.setPeriodHertz(50);
    servo.attach(pin, 500, 2400);
  }

  void set(int a) {
    if (a == target) return;
    unsigned long now = millis();
    // First move: we don't know where it was, so assume the full range.
    int travel = angle < 0 ? 180 : abs(a - angle);
    float msPerDegree = SERVO_MS_PER_DEGREE;
    if (degPerMs > 0 && 1 / degPerMs > msPerDegree) msPerDegree = 1 / degPerMs;
    unsigned long done = now + (unsigned long)(travel * msPerDegree);
    if (reached(done, movingUntil)) movingUntil = done;
    if (target == angle) lastStep = now;  // was resting: start the clock now
    target = a;
    if (degPerMs <= 0 || angle < 0) {
      pos = a;
      write(a);
    }
  }

  void update(unsigned long now) {
    if (target == angle) return;
    float step = degPerMs * (now - lastStep);
    lastStep = now;
    if (fabsf(target - pos) <= step) {
      pos = target;
    } else {
      pos += target > pos ? step : -step;
    }
    write(lroundf(pos));
  }

  void write(int a) {
    if (a == angle) return;
    angle = a;
    servo.write(a);
  }
};

static Joint jaw;
static Joint eyes;

static Calibration cal = {JAW_CLOSED, JAW_OPEN, EYES_POS_REST, EYES_POS_BLINK, EYES_POS_EXTREME, false};
static Preferences calPrefs;

// While calibrating, the page drives the servos and the animations wait.
static bool manual = false;
static unsigned long manualUntil = 0;
static constexpr unsigned long MANUAL_TIMEOUT_MS = 60000;

// The server is moving these (see animatronicsDrive).
static bool driveJaw = false;
static bool driveEyes = false;

static bool inManual(unsigned long now) {
  if (manual && reached(now, manualUntil)) {
    Serial.println("calibration: timed out, back to normal");
    manual = false;
  }
  return manual;
}

// --- Jaw ---

static bool jawOpen = false;
static unsigned long nextJawMove = 0;

// Angle `pct` percent of the way from closed to fully open.
static int jawOpenBy(int pct) {
  return cal.jawClosed + (cal.jawOpen - cal.jawClosed) * pct / 100;
}

void jawUpdate(unsigned long now, bool talking, int level) {
  jaw.update(now);
  if (inManual(now) || driveJaw) return;
  if (!talking) {
    jaw.set(cal.jawClosed);
    jawOpen = false;
    return;
  }
  if (!reached(now, nextJawMove)) return;

  if (jawOpen) {
    // Close most of the way, not always fully shut, like real speech.
    jaw.set(jawOpenBy(random(0, 20)));
    nextJawMove = now + random(60, 140);
  } else {
    // Louder audio opens wider, with some randomness on top.
    int loudness = constrain(map(level, TALK_LEVEL, LOUD_LEVEL, 40, 100), 40, 100);
    jaw.set(jawOpenBy(loudness * (int)random(60, 101) / 100));
    nextJawMove = now + random(80, 220);
  }
  jawOpen = !jawOpen;
}

// --- Eyes ---

enum EyeState { RESTING, BLINKING, EXTREME };

static EyeState eyeState = RESTING;
static unsigned long eyeStateUntil = 0;
static unsigned long nextBlink = 0;
static unsigned long extremeReadyAt = 0;
static unsigned long nextRandomExtreme = 0;

static void scheduleRandomExtreme(unsigned long now) {
  nextRandomExtreme = now + random(RANDOM_EXTREME_MIN_GAP_MS, RANDOM_EXTREME_MAX_GAP_MS);
}

static void eyesRest(unsigned long now) {
  eyeState = RESTING;
  eyes.set(cal.eyesOpen);
  nextBlink = now + random(BLINK_MIN_GAP_MS, BLINK_MAX_GAP_MS);
}

static void eyesBlink(unsigned long now) {
  eyeState = BLINKING;
  eyeStateUntil = now + BLINK_MS;
  eyes.set(cal.eyesBlink);
}

static void eyesExtreme(unsigned long now) {
  eyeState = EXTREME;
  eyeStateUntil = now + EXTREME_HOLD_MS;
  extremeReadyAt = eyeStateUntil + EXTREME_COOLDOWN_MS;
  eyes.set(cal.eyesSurprised);
}

void eyesUpdate(unsigned long now, int level, bool buttonDown) {
  if (inManual(now)) return;
  // The button always works; audio spikes respect the cooldown; random ones
  // just happen now and then for fun.
  if (driveEyes) {
    // The server blinks and emotes; just the button, and the end of a hold.
    if (buttonDown && eyeState != EXTREME) {
      Serial.println("eyes: extreme (button)");
      eyesExtreme(now);
    } else if (eyeState != RESTING && eyeStateUntil != 0 && reached(now, eyeStateUntil)) {
      eyeState = RESTING;
      eyes.set(cal.eyesOpen);
    }
    return;
  }
  bool spike = level >= EXTREME_LEVEL && reached(now, extremeReadyAt);
  bool randomFire = reached(now, nextRandomExtreme);
  if (eyeState != EXTREME && (buttonDown || spike || randomFire)) {
    Serial.println(buttonDown ? "eyes: extreme (button)"
                   : spike    ? "eyes: extreme (audio)"
                              : "eyes: extreme (random)");
    eyesExtreme(now);
    scheduleRandomExtreme(now);
    return;
  }

  if (eyeState == RESTING && reached(now, nextBlink)) {
    eyesBlink(now);
  } else if (eyeState != RESTING && reached(now, eyeStateUntil)) {
    eyesRest(now);
  }
}

// --- Server driving ---

void animatronicsDrive(bool jaw, bool eyes) {
  if (jaw == driveJaw && eyes == driveEyes) return;
  Serial.printf("animatronics: server drives %s%s%s\n", jaw ? "jaw" : "", jaw && eyes ? " and " : "",
                eyes ? "eyes" : (jaw ? "" : "nothing"));
  driveJaw = jaw;
  driveEyes = eyes;
  unsigned long now = millis();
  if (!manual) {
    if (!jaw) jawOpen = false;
    if (!eyes) {
      eyesRest(now);
      scheduleRandomExtreme(now);
    }
  }
}

bool animatronicsDrivingJaw() {
  return driveJaw;
}

void animatronicsJaw(int pct) {
  if (!driveJaw || inManual(millis())) return;
  jaw.set(jawOpenBy(constrain(pct, 0, 100)));
}

void animatronicsEyes(EyePose pose, unsigned long holdMs) {
  unsigned long now = millis();
  if (!driveEyes || inManual(now)) return;
  int angle = pose == EYES_BLINK ? cal.eyesBlink : pose == EYES_SURPRISED ? cal.eyesSurprised : cal.eyesOpen;
  eyeState = pose == EYES_BLINK ? BLINKING : pose == EYES_SURPRISED ? EXTREME : RESTING;
  eyeStateUntil = holdMs ? now + holdMs : 0;
  eyes.set(angle);
}

// ---

unsigned long animatronicsMovingUntil() {
  return movingUntil;
}

Calibration animatronicsCalibration() {
  return cal;
}

void animatronicsSaveCalibration(const Calibration &c) {
  cal = c;
  cal.saved = true;
  calPrefs.putInt("jawClosed", cal.jawClosed);
  calPrefs.putInt("jawOpen", cal.jawOpen);
  calPrefs.putInt("eyesOpen", cal.eyesOpen);
  calPrefs.putInt("eyesBlink", cal.eyesBlink);
  calPrefs.putInt("eyesSurpr", cal.eyesSurprised);  // NVS keys max 15 chars
  Serial.printf("calibration saved: jaw %d-%d, eyes open %d blink %d surprised %d\n",
                cal.jawClosed, cal.jawOpen, cal.eyesOpen, cal.eyesBlink, cal.eyesSurprised);
}

bool animatronicsManual(const char *joint, int angle) {
  angle = constrain(angle, 0, 180);
  if (strcmp(joint, "jaw") == 0) {
    jaw.set(angle);
  } else if (strcmp(joint, "eyes") == 0) {
    eyes.set(angle);
  } else {
    return false;
  }
  if (!manual) Serial.println("calibration: page has the servos");
  manual = true;
  manualUntil = millis() + MANUAL_TIMEOUT_MS;
  return true;
}

void animatronicsEndManual() {
  if (!manual) return;
  manual = false;
  Serial.println("calibration: done, back to normal");
  jaw.set(cal.jawClosed);
  eyesRest(millis());
}

void animatronicsBegin() {
  calPrefs.begin("calib");
  if (calPrefs.isKey("jawClosed")) {
    cal = {calPrefs.getInt("jawClosed"), calPrefs.getInt("jawOpen"), calPrefs.getInt("eyesOpen"),
           calPrefs.getInt("eyesBlink"), calPrefs.getInt("eyesSurpr"), true};
  }
  Serial.printf("calibration (%s): jaw %d-%d, eyes open %d blink %d surprised %d\n",
                cal.saved ? "saved" : "defaults", cal.jawClosed, cal.jawOpen, cal.eyesOpen,
                cal.eyesBlink, cal.eyesSurprised);
  jaw.degPerMs = JAW_DEG_PER_MS;
  jaw.begin(JAW_PIN);
  eyes.begin(EYES_PIN);
  jaw.set(cal.jawClosed);
  eyesRest(millis());
  scheduleRandomExtreme(millis());
}
