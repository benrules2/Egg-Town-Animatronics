#pragma once

#include <stddef.h>
#include <stdint.h>

// echo-s3 mic (ICS-43434) and speaker (MAX98357A). They have separate pins,
// but this firmware still runs one at a time (listening or speaking). A background task owns I2S and switches
// modes when asked.
void audioBegin();

// Stop both mic and speaker (e.g. while disconnected).
void audioOff();

// --- Listening ---
// Start streaming the mic. Drops any reply audio still queued.
void audioListen();
// Copies one mic frame (MIC_FRAME_SAMPLES samples) into `out` if one is ready.
bool audioReadMicFrame(int16_t *out);

// --- Speaking ---
// Switch to the speaker for a reply at `sampleRate` (16-bit mono).
// `startAt` = 0: play once SPEAKER_PREBUFFER_MS is queued, pausing if it runs
// dry, after anything still queued from the last reply.
// `startAt` = a millis() time: drop what's left of the last reply and start
// exactly then, and on running dry skip ahead to stay on schedule, so heads
// given the same time play in step.
void audioSpeakBegin(int sampleRate, uint32_t startAt = 0);
// Queue reply PCM; returns false (writing nothing) if it doesn't all fit.
bool audioSpeakWrite(const uint8_t *data, size_t length);
// Reply bytes queued, and room left, in the speaker buffer.
size_t audioSpeakQueued();
size_t audioSpeakSpace();
// No more reply audio is coming; playback finishes once the queue drains.
void audioSpeakEnd();
// How many bytes of this reply have reached the speaker so far (written to
// I2S, less what's still waiting in its DMA buffers). For moving the jaw in
// step with the sound.
size_t audioPlayedBytes();
// True once, after the queued reply has fully played.
bool audioTakePlaybackFinished();
// Reply bytes skipped to stay on schedule (scheduled replies only).
size_t audioSkippedBytes();

// RMS of the latest speaker block; 0 when nothing is playing.
int audioLevel();
// Level above TALK_LEVEL, held for TALK_HOLD_MS after it drops.
bool audioTalking(unsigned long now, int level);
