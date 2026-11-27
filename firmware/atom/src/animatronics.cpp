#include "animatronics.h"

#include <Arduino.h>
#include <ESP32Servo.h>
#include <Preferences.h>
#include "config.h"
#ifdef PUMPKIN_EYES
#include "pumpkin_eyes.h"
#endif

// True once `now` has passed `deadline` (safe across millis() wraparound).
static bool reached(unsigned long now, unsigned long deadline) {
  return (long)(now - deadline) >= 0;
}

static unsigned long movingUntil = 0;

// Servo that only sends a new pulse width when the angle changes.
struct Joint {
  Servo servo;
  int angle = -1;

  void begin(int pin) {
    servo.setPeriodHertz(50);
    servo.attach(pin, 500, 2400);
  }

  void set(int a) {
    if (a == angle) return;
    // First move: we don't know where it was, so assume the full range.
    int travel = angle < 0 ? 180 : abs(a - angle);
    unsigned long done = millis() + (unsigned long)(travel * SERVO_MS_PER_DEGREE);
    if (reached(done, movingUntil)) movingUntil = done;
    angle = a;
    servo.write(a);
  }
};

static Joint jaw;
#ifndef PUMPKIN_EYES
static Joint eyes;
#endif

// --- What the head is, and its calibration settings ---

#ifdef PUMPKIN_EYES
const char *const BODY_KIND = "pumpkin";
const BodyPart BODY_PARTS[] = {{"jaw", "servo"}, {"eyes", "led"}};
#else
const char *const BODY_KIND = "servo";
const BodyPart BODY_PARTS[] = {{"jaw", "servo"}, {"eyes", "servo"}};
#endif
const int BODY_PART_COUNT = sizeof(BODY_PARTS) / sizeof(BODY_PARTS[0]);

struct Setting {
  CalField field;
  const char *nvsKey;  // max 15 chars; the servo angles keep their old keys
  int stored;          // saved, or the config.h default
  int live;            // in use: stored, or what the page is previewing
};

static Setting settings[] = {
    {{"jaw_closed", "Closed", "jaw", "°", 0, 180}, "jawClosed", JAW_CLOSED, JAW_CLOSED},
    {{"jaw_open", "Open", "jaw", "°", 0, 180}, "jawOpen", JAW_OPEN, JAW_OPEN},
#ifdef PUMPKIN_EYES
    {{"eyes_brightness", "Brightness", "eyes", "%", 5, 100}, "eyesBright", EYES_BRIGHTNESS, EYES_BRIGHTNESS},
    {{"eyes_idle", "Resting glow", "eyes", "%", 0, 100}, "eyesIdle", EYES_IDLE, EYES_IDLE},
    {{"eyes_talk_floor", "Glow between words", "eyes", "%", 0, 100}, "eyesTalkFloor", EYES_TALK_FLOOR,
     EYES_TALK_FLOOR},
#else
    {{"eyes_open", "Open", "eyes", "°", 0, 180}, "eyesOpen", EYES_POS_REST, EYES_POS_REST},
    {{"eyes_blink", "Blink", "eyes", "°", 0, 180}, "eyesBlink", EYES_POS_BLINK, EYES_POS_BLINK},
    {{"eyes_surprised", "Surprised", "eyes", "°", 0, 180}, "eyesSurpr", EYES_POS_EXTREME, EYES_POS_EXTREME},
#endif
};
constexpr int NUM_SETTINGS = sizeof(settings) / sizeof(settings[0]);
static_assert(NUM_SETTINGS <= CAL_MAX_FIELDS, "raise CAL_MAX_FIELDS");
// Indexes into settings.
#ifdef PUMPKIN_EYES
enum { S_JAW_CLOSED, S_JAW_OPEN, S_EYES_BRIGHTNESS, S_EYES_IDLE, S_EYES_TALK_FLOOR };
#else
enum { S_JAW_CLOSED, S_JAW_OPEN, S_EYES_OPEN, S_EYES_BLINK, S_EYES_SURPRISED };
#endif
static bool calSaved = false;
static Preferences calPrefs;

static int setting(int i) {
  return settings[i].live;
}

#ifdef PUMPKIN_EYES
static void applyEyeLevels() {
  pumpkinEyesLevels(setting(S_EYES_BRIGHTNESS) / 100.0f, setting(S_EYES_IDLE) / 100.0f,
                    setting(S_EYES_TALK_FLOOR) / 100.0f);
}
#endif

static void printCalibration(const char *what) {
  Serial.printf("calibration (%s):", what);
  for (const Setting &s : settings) Serial.printf(" %s %d", s.field.key, s.stored);
  Serial.println();
}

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
  return setting(S_JAW_CLOSED) + (setting(S_JAW_OPEN) - setting(S_JAW_CLOSED)) * pct / 100;
}

void jawUpdate(unsigned long now, bool talking, int level) {
  if (inManual(now) || driveJaw) return;
  if (!talking) {
    jaw.set(setting(S_JAW_CLOSED));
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

// Eyes to a pose: the eye servo, or on the pumpkin the LED eyes.
static void showPose(EyePose pose) {
#ifdef PUMPKIN_EYES
  pumpkinEyesPose(pose, millis());
#else
  eyes.set(setting(pose == EYES_BLINK       ? S_EYES_BLINK
                   : pose == EYES_SURPRISED ? S_EYES_SURPRISED
                                            : S_EYES_OPEN));
#endif
}

static void eyesRest(unsigned long now) {
  eyeState = RESTING;
  showPose(EYES_OPEN);
  nextBlink = now + random(BLINK_MIN_GAP_MS, BLINK_MAX_GAP_MS);
}

static void eyesBlink(unsigned long now) {
  eyeState = BLINKING;
  eyeStateUntil = now + BLINK_MS;
  showPose(EYES_BLINK);
}

static void eyesExtreme(unsigned long now) {
  eyeState = EXTREME;
  eyeStateUntil = now + EXTREME_HOLD_MS;
  extremeReadyAt = eyeStateUntil + EXTREME_COOLDOWN_MS;
  showPose(EYES_SURPRISED);
}

void eyesUpdate(unsigned long now, int level, bool buttonDown) {
#ifdef PUMPKIN_EYES
  pumpkinEyesRender(now, level);
#endif
  if (inManual(now)) return;
  // The button always works; audio spikes respect the cooldown; random ones
  // just happen now and then for fun.
  if (driveEyes) {
#ifdef PUMPKIN_EYES
    // The server blinks and emotes, and the LED eyes time their own poses.
    if (buttonDown) {
      Serial.println("eyes: extreme (button)");
      pumpkinEyesPose(EYES_SURPRISED, now);
    }
    return;
#endif
    // The server blinks and emotes; just the button, and the end of a hold.
    if (buttonDown && eyeState != EXTREME) {
      Serial.println("eyes: extreme (button)");
      eyesExtreme(now);
    } else if (eyeState != RESTING && eyeStateUntil != 0 && reached(now, eyeStateUntil)) {
      eyeState = RESTING;
      showPose(EYES_OPEN);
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
#ifdef PUMPKIN_EYES
    if (randomFire && !buttonDown && !spike) pumpkinEyesRandom(now);  // any of its tricks
#endif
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
#ifdef PUMPKIN_EYES
  pumpkinEyesShow(pose == EYES_BLINK ? "blink" : pose == EYES_SURPRISED ? "surprised" : "open", holdMs, now);
  return;
#endif
  eyeState = pose == EYES_BLINK ? BLINKING : pose == EYES_SURPRISED ? EXTREME : RESTING;
  eyeStateUntil = holdMs ? now + holdMs : 0;
  showPose(pose);
}

int animatronicsEyePoseCount() {
#ifdef PUMPKIN_EYES
  return pumpkinEyesPoseCount();
#else
  return 3;
#endif
}

const char *animatronicsEyePose(int i) {
#ifdef PUMPKIN_EYES
  return pumpkinEyesPoseName(i);
#else
  static const char *const POSES[] = {"open", "blink", "surprised"};
  return POSES[i];
#endif
}

bool animatronicsEyesNamed(const char *pose, unsigned long holdMs) {
#ifdef PUMPKIN_EYES
  unsigned long now = millis();
  if (!driveEyes || inManual(now)) return true;
  return pumpkinEyesShow(pose, holdMs, now);
#else
  EyePose p = strcmp(pose, "blink") == 0       ? EYES_BLINK
              : strcmp(pose, "surprised") == 0 ? EYES_SURPRISED
              : strcmp(pose, "open") == 0      ? EYES_OPEN
                                               : (EyePose)-1;
  if (p == (EyePose)-1) return false;
  animatronicsEyes(p, holdMs);
  return true;
#endif
}

// ---

unsigned long animatronicsMovingUntil() {
  return movingUntil;
}

int animatronicsCalCount() {
  return NUM_SETTINGS;
}

const CalField &animatronicsCalField(int i) {
  return settings[i].field;
}

int animatronicsCalValue(int i) {
  return settings[i].stored;
}

bool animatronicsCalSaved() {
  return calSaved;
}

void animatronicsSaveCalibration(const int *values) {
  for (int i = 0; i < NUM_SETTINGS; i++) {
    Setting &s = settings[i];
    s.stored = s.live = constrain(values[i], s.field.min, s.field.max);
    calPrefs.putInt(s.nvsKey, s.stored);
  }
  calSaved = true;
#ifdef PUMPKIN_EYES
  applyEyeLevels();
#endif
  printCalibration("saved");
}

static void startManual() {
  if (!manual) Serial.println("calibration: page has the head");
  manual = true;
  manualUntil = millis() + MANUAL_TIMEOUT_MS;
}

bool animatronicsPreview(const char *key, int value) {
  for (int i = 0; i < NUM_SETTINGS; i++) {
    Setting &s = settings[i];
    if (strcmp(s.field.key, key) != 0) continue;
    s.live = constrain(value, s.field.min, s.field.max);
    if (strcmp(s.field.part, "jaw") == 0) {
      jaw.set(s.live);
    } else {
#ifdef PUMPKIN_EYES
      // Steady eyes at that level (brightness: at full, so it's what scales).
      applyEyeLevels();
      pumpkinEyesHold(i == S_EYES_BRIGHTNESS ? 1.0f : s.live / 100.0f);
#else
      eyes.set(s.live);
#endif
    }
    startManual();
    return true;
  }
  return false;
}

bool animatronicsManual(const char *joint, int angle) {
  angle = constrain(angle, 0, 180);
  if (strcmp(joint, "jaw") == 0) {
    jaw.set(angle);
#ifndef PUMPKIN_EYES
  } else if (strcmp(joint, "eyes") == 0) {
    eyes.set(angle);
#endif
  } else {
    return false;
  }
  startManual();
  return true;
}

void animatronicsEndManual() {
  if (!manual) return;
  manual = false;
  Serial.println("calibration: done, back to normal");
  // Anything previewed but not saved goes back.
  for (Setting &s : settings) s.live = s.stored;
#ifdef PUMPKIN_EYES
  applyEyeLevels();
  pumpkinEyesHold(-1);
#endif
  jaw.set(setting(S_JAW_CLOSED));
  eyesRest(millis());
}

void animatronicsBegin() {
  calPrefs.begin("calib");
  for (Setting &s : settings) {
    if (!calPrefs.isKey(s.nvsKey)) continue;
    s.stored = s.live = constrain(calPrefs.getInt(s.nvsKey), s.field.min, s.field.max);
    calSaved = true;
  }
  printCalibration(calSaved ? "saved" : "defaults");
  jaw.begin(JAW_PIN);
#ifdef PUMPKIN_EYES
  pumpkinEyesBegin();
  applyEyeLevels();
#else
  eyes.begin(EYES_PIN);
#endif
  jaw.set(setting(S_JAW_CLOSED));
  eyesRest(millis());
  scheduleRandomExtreme(millis());
}
