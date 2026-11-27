#pragma once

// Servo animations for the head.

// What the head is made of, for hello's "body" (docs/server-spec.md §4.2b):
// each part the server can drive, and whether it's a servo (noisy) or LEDs.
struct BodyPart {
  const char *name;  // "jaw" or "eyes"
  const char *type;  // "servo" or "led"
};
extern const char *const BODY_KIND;
extern const BodyPart BODY_PARTS[];
extern const int BODY_PART_COUNT;

// One calibration setting, as the server's page shows it: servo angles on the
// classic head, LED levels for the pumpkin's eyes. Saved on the head (NVS) by
// the page; config.h has the defaults for an uncalibrated head.
struct CalField {
  const char *key;    // as sent to the server, e.g. "jaw_open"
  const char *label;  // e.g. "Open"
  const char *part;   // "jaw" or "eyes"
  const char *unit;   // "°" or "%"
  int min, max;
};
constexpr int CAL_MAX_FIELDS = 8;
int animatronicsCalCount();  // at most CAL_MAX_FIELDS
const CalField &animatronicsCalField(int i);
// The stored value (not one being previewed).
int animatronicsCalValue(int i);
bool animatronicsCalSaved();  // false: still the defaults

void animatronicsBegin();
// Stores `values` (one per field, in order) and uses them from now on.
void animatronicsSaveCalibration(const int *values);
// Calibrating: shows setting `key` at `value` and pauses the animations, until
// animatronicsEndManual() or a minute without a move. Nothing's stored.
bool animatronicsPreview(const char *key, int value);
// The same for servers from before calibration fields: `joint` ("jaw" or
// "eyes") to `angle`.
bool animatronicsManual(const char *joint, int angle);
void animatronicsEndManual();
// Server driving: while on, the server moves the jaw (in step with the reply
// audio) and the eyes, and the random animations below stand down. Off again
// when the server goes away, so a head never freezes.
void animatronicsDrive(bool jaw, bool eyes);
bool animatronicsDrivingJaw();
// Jaw `pct` percent of the way from closed to open.
void animatronicsJaw(int pct);
enum EyePose { EYES_OPEN, EYES_BLINK, EYES_SURPRISED };
// Eyes to `pose`, back to open after `holdMs` (0: stay there).
void animatronicsEyes(EyePose pose, unsigned long holdMs);
// The poses the eyes have, for hello: open, blink and surprised, plus the
// pumpkin's LED animations.
int animatronicsEyePoseCount();
const char *animatronicsEyePose(int i);
// Eyes to a pose by name (the server's "eyes" message); false if there's no
// such pose.
bool animatronicsEyesNamed(const char *pose, unsigned long holdMs);
// Jaw: flaps at random while talking, louder = wider; closes when quiet.
void jawUpdate(unsigned long now, bool talking, int level);
// Eyes: open at rest, blink at random intervals, and go surprised for extreme
// emotion (loud audio spike, button press, or now and then at random).
void eyesUpdate(unsigned long now, int level, bool buttonDown);
// millis() when the last servo move should have finished (estimated from how
// far it had to travel). The mic hears the servos, so the mic gate ignores
// sounds that start around a move.
unsigned long animatronicsMovingUntil();
