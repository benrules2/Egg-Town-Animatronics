#pragma once

#include "animatronics.h"

// Pumpkin build (-DPUMPKIN_EYES): LED eyes in place of the eye servo. The jaw
// is still a servo. animatronics.cpp decides when to blink or look surprised
// and calls these.
void pumpkinEyesBegin();
// The head's own animations: blink or surprised plays out (over BLINK_MS or
// EXTREME_HOLD_MS) on top of whatever's held; open ends it early.
void pumpkinEyesPose(EyePose pose, unsigned long now);
// A random one-shot (surprised, wink, spin...), for the head's own fun.
void pumpkinEyesRandom(unsigned long now);
// The server's poses, by name (docs/server-spec.md §4.2b), for hello.
int pumpkinEyesPoseCount();
const char *pumpkinEyesPoseName(int i);
// Shows the server's `pose`. One-shots (blink, surprised, wink, glare, spin,
// lightning, yawn) play on top of the held pose, then it's back. Others are
// held, for `holdMs` (0: until the next pose); "open" ends one. Blink with
// holdMs 0 keeps the eyes shut. False if there's no such pose.
bool pumpkinEyesShow(const char *pose, unsigned long holdMs, unsigned long now);
// Draw the eyes; call every loop. `level` is the speaker level, so the eyes
// glow brighter with the voice.
void pumpkinEyesRender(unsigned long now, int level);
// The calibrated levels, 0..1: overall brightness, the resting glow, and the
// glow between syllables while talking.
void pumpkinEyesLevels(float brightness, float idle, float talkFloor);
// Calibrating: both eyes open at a steady `level` (0..1, times brightness)
// instead of animating; a negative level animates again.
void pumpkinEyesHold(float level);
