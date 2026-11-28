#pragma once

// All pins and tuning values in one place.

// --- Pins (echo-s3 board) ---
// Jaw servo: header S1 (J4 on the silkscreen).
constexpr int JAW_PIN = 10;
// Eye servo: header S2 (J5). (S3/J6 = GPIO12, S4/J7 = GPIO13 are free for more servos.)
constexpr int EYES_PIN = 11;
// BOOT button: GPIO0, active low. It's also the chip's boot-mode pin, so it
// can't be held while powering on (that enters the USB flashing mode instead).
constexpr int BUTTON_PIN = 0;
// WS2812B-2020 status LED.
constexpr int LED_PIN = 48;
// Speaker: MAX98357A on I2S0. Its SD_MODE pin is driven from AMP_EN_PIN:
// high = on (mono L+R mix), low = shutdown (no idle hiss).
constexpr int I2S_BCK_PIN = 5;
constexpr int I2S_WS_PIN = 6;
constexpr int I2S_DATA_PIN = 7;
constexpr int AMP_EN_PIN = 8;
// Mic: ICS-43434 on I2S1 (standard I2S, 24-bit in 32-bit slots, left channel).
// Own pins, so the mic and speaker no longer share a clock.
constexpr int MIC_BCK_PIN = 41;
constexpr int MIC_WS_PIN = 42;
constexpr int MIC_DATA_PIN = 40;
// 32-bit mic samples are shifted down by this to make 16-bit audio. 16 = no
// gain; each step lower doubles the level (+6 dB). 14 puts speech near the
// Atom Echo's levels, so the gate settings below start in the right place.
constexpr int MIC_SHIFT = 14;

// Seconds after boot during which holding the button opens the WiFi setup
// hotspot (replaces "hold while powering on", which GPIO0 can't do).
constexpr unsigned long SETUP_BUTTON_WINDOW_MS = 3000;
// How long it has to be held inside that window.
constexpr unsigned long SETUP_BUTTON_HOLD_MS = 1000;

// --- Servo angles (degrees), defaults for an uncalibrated head ---
// Each head stores its own calibration (set from the server's Heads page); these
// apply until it has one. Jaw rests at JAW_CLOSED and flaps up to JAW_OPEN.
constexpr int JAW_CLOSED = 100;
constexpr int JAW_OPEN = 30;   // widest flap
constexpr int EYES_POS_BLINK = 90;     // position 1: eyes closed
constexpr int EYES_POS_REST = 0;       // position 2: eyes open
constexpr int EYES_POS_EXTREME = 180;  // position 3: excited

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
// On this board the speaker buffer lives in PSRAM (see audio.cpp), so it no
// longer competes with TLS for internal heap and could be made much larger.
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
// ~100-300 on the Atom Echo; retune for the ICS-43434 (or adjust MIC_SHIFT). Err towards opening: the server drops false alarms.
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
// Jaw speed limit (degrees per ms): it eases to each new angle at this speed
// rather than as fast as the servo can go, which is quieter. Slower = quieter
// but lags the speech more. Hobby servos run ~0.6 flat out.
constexpr float JAW_DEG_PER_MS = 0.3f;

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
