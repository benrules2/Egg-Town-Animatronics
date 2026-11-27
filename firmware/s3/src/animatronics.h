#pragma once

// Servo animations for the head.

// Servo angles (0..180) for each position. Saved on the head (NVS) by the
// server's calibration page; config.h has the defaults for an uncalibrated head.
struct Calibration {
  int jawClosed;
  int jawOpen;
  int eyesOpen;
  int eyesBlink;
  int eyesSurprised;
  bool saved;  // false: still the config.h defaults
};

void animatronicsBegin();
Calibration animatronicsCalibration();
// Stores `c` on the head and uses it from now on.
void animatronicsSaveCalibration(const Calibration &c);
// Calibrating: puts `joint` ("jaw" or "eyes") at `angle` and pauses the
// animations, until animatronicsEndManual() or a minute without a move.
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
// Jaw: flaps at random while talking, louder = wider; closes when quiet.
void jawUpdate(unsigned long now, bool talking, int level);
// Eyes: open at rest, blink at random intervals, and go surprised for extreme
// emotion (loud audio spike, button press, or now and then at random).
void eyesUpdate(unsigned long now, int level, bool buttonDown);
// millis() when the last servo move should have finished (estimated from how
// far it had to travel). The mic hears the servos, so the mic gate ignores
// sounds that start around a move.
unsigned long animatronicsMovingUntil();
