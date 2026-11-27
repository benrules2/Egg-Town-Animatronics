#pragma once

// All pins and tuning values in one place.

// --- Pins ---
// Jaw servo: first one wired, bottom header G21.
constexpr int JAW_PIN = 21;
// Eye servo: second one wired, bottom header G25.
constexpr int EYES_PIN = 25;
// Atom Echo front button: G39, active low (external pull-up on the board).
constexpr int BUTTON_PIN = 39;
// Atom Echo SK6812 RGB status LED.
constexpr int LED_PIN = 27;
// Atom Echo I2S: speaker amp (NS4168) and PDM mic (SPM1423) share the WS/clock
// pin, so only one can run at a time (half duplex).
constexpr int I2S_BCK_PIN = 19;
constexpr int I2S_WS_PIN = 33;   // speaker LRCK, mic PDM clock
constexpr int I2S_DATA_PIN = 22; // speaker data out
constexpr int I2S_MIC_PIN = 23;  // mic PDM data in

// --- Servo angles (degrees), defaults for an uncalibrated head ---
// Each head stores its own calibration (set from the server's Heads page); these
// apply until it has one. Jaw rests at JAW_CLOSED and flaps up to JAW_OPEN.
constexpr int JAW_CLOSED = 100;
constexpr int JAW_OPEN = 30;   // widest flap
constexpr int EYES_POS_BLINK = 90;     // position 1: eyes closed
constexpr int EYES_POS_REST = 0;       // position 2: eyes open
constexpr int EYES_POS_EXTREME = 180;  // position 3: excited
// Pumpkin LED eyes (percent), calibrated the same way.
constexpr int EYES_BRIGHTNESS = 100;  // scales everything (perceptual)
constexpr int EYES_IDLE = 60;         // resting glow
constexpr int EYES_TALK_FLOOR = 30;   // glow between syllables while talking

// --- WiFi ---
// Name of the setup hotspot; join it from a phone to pick a network.
constexpr const char *SETUP_AP_NAME = "Robo Head Setup";
// Hostname prefix (the MAC's last 4 hex digits are added, so heads don't
// clash), and the mDNS service a server advertises (_robohead._tcp).
constexpr const char *HOSTNAME = "robo-head";
constexpr const char *SERVER_MDNS_SERVICE = "robohead";
constexpr int DEFAULT_SERVER_PORT = 8765;
// Reboot (and retry the saved network) if setup isn't finished in this time.
constexpr unsigned long SETUP_PORTAL_TIMEOUT_MS = 5 * 60 * 1000;
// Look for the server again after failing to reach it for this long.
constexpr unsigned long SERVER_REDISCOVER_MS = 15000;
// Server order when no fixed address is set. true: the Cloudflare tunnel first,
// the LAN (mDNS) only if the tunnel won't connect (handy for testing the
// tunnel at home). false: the LAN first, the tunnel only away from home.
constexpr bool TUNNEL_FIRST = false;

// --- Audio streaming ---
// Mic audio sent to the server: 16-bit signed little-endian mono.
constexpr int MIC_SAMPLE_RATE = 16000;
// Mic samples per WebSocket frame (40ms at 16kHz).
constexpr int MIC_FRAME_SAMPLES = 640;
// Reply audio buffered on the device; the server must not get further ahead
// than this (~1s at 24kHz; the server's lead plus tunnel jitter peaks at
// ~430ms). Allocated at boot. TLS needs ~40-50KB of heap in big unbroken
// blocks, so don't grow this without checking "largest block" in the logs.
constexpr size_t SPEAKER_BUFFER_BYTES = 48 * 1024;
// Wait for this much reply audio before starting playback, to ride out jitter.
constexpr unsigned long SPEAKER_PREBUFFER_MS = 150;
// Stop reading the socket while the speaker buffer has less room than this
// (a 40ms frame at 24kHz is ~1.9KB), so TCP holds the server back instead of
// audio being dropped.
constexpr size_t SPEAKER_BACKPRESSURE_BYTES = 4096;
// Log every reply audio frame (arrival time, size, buffer fill, loop stalls),
// printed after the reply so the logging doesn't disturb the timing.
constexpr bool LOG_REPLY_FRAMES = true;

// --- Mic gate: only stream when there's sound; the server decides the rest ---
// Levels are RMS with the mic's DC offset removed. Room noise ~20, speech
// ~100-300 on this mic. Err towards opening: the server drops false alarms.
constexpr float GATE_OPEN_RATIO = 3.0f;  // open above this x the noise floor...
constexpr int GATE_MIN_LEVEL = 60;       // ...and never below this
// Audio from just before the gate opened, so first words aren't clipped.
constexpr unsigned long GATE_PREROLL_MS = 500;
// Keep streaming this long after the sound stops, so the server hears the
// trailing silence it needs to end the utterance.
constexpr unsigned long GATE_HANGOVER_MS = 1500;
// Ignore the mic this long after it switches on (startup pop, reply echo).
constexpr unsigned long MIC_SETTLE_MS = 400;
// The mic hears the servos: don't let sound open the gate while one is moving
// or for this long after it stops. Doesn't cut off speech already streaming.
constexpr unsigned long SERVO_NOISE_MS = 200;
// Rough servo speed, to estimate when a move finishes (hobby servos manage
// ~0.1-0.15s per 60 degrees; erring slow).
constexpr float SERVO_MS_PER_DEGREE = 2.5f;

// --- Audio levels (RMS, 0..32767); tune with the "level" serial output while speaking ---
constexpr int TALK_LEVEL = 400;      // above this counts as talking
constexpr int LOUD_LEVEL = 4000;     // jaw opens fully at this level
constexpr int EXTREME_LEVEL = 6000;  // spike that triggers extreme-emotion eyes
// Keep talking this long after the level drops, so the jaw doesn't snap shut
// on every tiny gap.
constexpr unsigned long TALK_HOLD_MS = 250;

// --- Eye timing ---
constexpr unsigned long BLINK_MS = 200;
constexpr unsigned long BLINK_MIN_GAP_MS = 3000;
constexpr unsigned long BLINK_MAX_GAP_MS = 8000;
constexpr unsigned long EXTREME_HOLD_MS = 1500;
constexpr unsigned long EXTREME_COOLDOWN_MS = 6000;
// Random extreme expressions, just for fun.
constexpr unsigned long RANDOM_EXTREME_MIN_GAP_MS = 15000;
constexpr unsigned long RANDOM_EXTREME_MAX_GAP_MS = 45000;
