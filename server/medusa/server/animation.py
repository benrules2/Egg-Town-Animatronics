"""The server driving the heads' servos, for firmware that offers it ("drive" in
hello's features): the jaw follows the reply audio, the eyes blink on a timer
the page sets and go wide on surprising lines, and since the server knows when
every servo moves, all the mics can ignore that noise.

Not every head has servos: hello's "body" says what each part is (servo, LED,
a face on a screen), whether moving it makes noise, and which eye poses it
has; "calibration" lists the settings it can be calibrated with. See
parse_body and parse_calibration.

The jaw moves travel inside the reply's audio frames (see jaw_frames), so the
head makes them as it plays the sound they belong to; sent as separate
messages, WiFi jitter would put the mouth out of step with the voice.
"""

import array
import math
import re

# One jaw position per this much audio.
JAW_MS = 20
# Move the jaw this far ahead of the sound: a servo takes a while to get there,
# and mouths open just before the syllable anyway.
JAW_LEAD_MS = 60
# Jaw positions in steps of this many percent, so the servo isn't nudged by
# every tiny change (each nudge is noise and wear).
JAW_STEP = 10
# And only move once it's this far from where the jaw is (a full close always
# goes): one-step flickers (40, 50, 40...) were half of all moves, too small to
# see but loud in the gears.
JAW_MIN_MOVE = 20

# As the firmware (config.h): blink length, and roughly how fast a servo moves.
BLINK_MS = 200
SERVO_MS_PER_DEGREE = 2.5
# Mics ignore the room for this much longer after a move should have finished.
NOISE_MARGIN_S = 0.3

# Cue codes in a tracked audio frame's header (firmware link.cpp).
CUE_NONE, CUE_SURPRISED, CUE_BLINK = 0, 1, 2
# At most one surprised look per head this often.
SURPRISE_COOLDOWN_S = 8
# A chorus blinks every head together: as it starts, then where it pauses for
# breath (quiet this long), at most this often.
BREATH_MS = 160
CHORUS_BLINK_EVERY_S = 2.0
# Eyes that blink silently (LEDs, a face on a screen) also blink where a head
# pauses mid-line, at most this often. On a timer alone (blink_min_s..
# blink_max_s, kept slow for noisy servo eyes) the pumpkin's barely moved.
TALK_BLINK_EVERY_S = 3.5

SURPRISE = re.compile(
    r"\b(wow|whoa|woah|no way|wait,? what|what\?!|seriously\?|oh my (god|gosh)|holy|unbelievable|"
    r"are you kidding|you'?re kidding|can'?t believe|cannot believe|shocking|mind[- ]blown|"
    r"plot twist|gasp)\b|\?!|!\?", re.IGNORECASE)


def is_surprised(text: str) -> bool:
    return bool(SURPRISE.search(text))


# --- The LED eyes' other poses (the pumpkin's; hello lists which a head has) ---

# These run until the next "eyes" message (or for its "ms"); the rest (wink,
# glare, spin, lightning, yawn) play once and go back. Blinks and surprised
# looks play on top of either.
HELD_POSES = ("squint", "cat", "computing", "scanner", "heartbeat", "crazy", "asleep")
# Held for the line that set them, then back to open.
LINE_POSES = ("squint", "heartbeat")
# At most one pose per head this often (blinks and surprised looks aside).
POSE_EVERY_S = 2.0
# Thinking eyes end when the reply's audio starts; this is in case it never does.
COMPUTING_MS = 20000
SCANNER_MS = 1500
CRAZY_MS = 2000
# Going to sleep: a yawn this long, then the dim breathing line.
YAWN_S = 2.0
# Awake and nobody talking: one of these every IDLE_EVERY_S, (pose, ms).
IDLE_POSES = (("wink", 0), ("squint", 2000), ("cat", 3000), ("spin", 0), ("lightning", 0))
IDLE_EVERY_S = (20.0, 60.0)

# A line's mood as an eye pose, (pose, ms, pattern); the first that matches.
MOODS = (
    ("lightning", 0, re.compile(r"\bboo+\b|\bbeware\b|\bdoom|\bspooky\b|\bdark and stormy\b|"
                                r"\bm[uw]?a+h+a+(h+a+)+|\bbwa+h+a+(h+a+)*", re.IGNORECASE)),
    ("glare", 0, re.compile(r"\bhow dare\b|\brude\b|\bexcuse me\?|\boutrageous\b|\binsult(ed|ing)?\b",
                            re.IGNORECASE)),
    ("heartbeat", 0, re.compile(r"\b(?<!'d )(?<!would )love\b|\bdarling\b|\bsweetheart\b|\bmy dear\b|"
                                r"\badore\b|<3|❤", re.IGNORECASE)),
    ("squint", 0, re.compile(r"\bhmm+\b|\breally\?|\bi don'?t buy it\b|\bsuspicious\b|\bi doubt\b|"
                             r"\bdoubtful\b", re.IGNORECASE)),
    ("wink", 0, re.compile(r"\bjust kidding\b|\bheh+\b|\bbetween you and me\b|😉|;\)", re.IGNORECASE)),
    ("crazy", CRAZY_MS, re.compile(r"\byay+\b|\bwoo+-?hoo+\b|\bhooray\b|\blet'?s go+\b|\bamazing!|!!",
                                   re.IGNORECASE)),
)


def mood(text: str) -> tuple[str, int] | None:
    """The eye pose for a line's mood, as (pose, ms), if it has one."""
    for pose, ms, pattern in MOODS:
        if pattern.search(text):
            return pose, ms
    return None


def jaw_track(pcm: bytes, rate: int) -> list[int]:
    """Percent open (0..100) for each JAW_MS of `pcm`, from its loudness:
    normalised to this line's own loud parts, and shifted JAW_LEAD_MS early."""
    samples = array.array("h", pcm[:len(pcm) // 2 * 2])
    step = rate * JAW_MS // 1000
    env = []
    for i in range(0, len(samples), step):
        block = samples[i:i + step]
        env.append(math.sqrt(sum(s * s for s in block) / len(block)) if block else 0.0)
    if not env:
        return []
    ranked = sorted(env)
    ref = ranked[int(len(ranked) * 0.9)]
    floor = max(ref * 0.15, 150.0)
    if ref <= floor:
        return [0] * len(env)
    # Smooth over three steps: per-20ms loudness is too jumpy for a jaw.
    smooth = [sum(env[max(0, i - 1):i + 2]) / len(env[max(0, i - 1):i + 2]) for i in range(len(env))]
    pct = []
    for e in smooth:
        x = min(max((e - floor) / (ref - floor), 0.0), 1.0) ** 0.6 if e > floor else 0.0
        pct.append(int(round(x * 100 / JAW_STEP)) * JAW_STEP)
    lead = JAW_LEAD_MS // JAW_MS
    return pct[lead:] + [0] * min(lead, len(pct))


def jaw_deadband(track: list[int], last: int = 0) -> list[int]:
    """`track` with moves under JAW_MIN_MOVE from where the jaw is (`last`)
    held instead, except closing all the way."""
    out = []
    for pct in track:
        if pct == 0 or abs(pct - last) >= JAW_MIN_MOVE:
            last = pct
        out.append(last)
    return out


def jaw_frames(pcm: bytes, rate: int, chunk_ms: int, cue: int = CUE_NONE, blinks: list[float] = (),
               track: list[int] | None = None):
    """`pcm` as tracked frames of `chunk_ms` audio each:
    [n][cue][n jaw percents][PCM]. The cue rides on the first frame, and a
    blink on the frame holding each of `blinks` (seconds into `pcm`). `track`:
    its jaw track, if already made."""
    track = jaw_track(pcm, rate) if track is None else track
    chunk = rate * 2 * chunk_ms // 1000
    per = chunk_ms // JAW_MS
    blink_at = {int(t * 1000) // chunk_ms for t in blinks}
    for k, offset in enumerate(range(0, len(pcm), chunk)):
        moves = track[k * per:(k + 1) * per]
        c = cue if k == 0 and cue != CUE_NONE else CUE_BLINK if k in blink_at else CUE_NONE
        yield bytes([len(moves), c, *moves]) + pcm[offset:offset + chunk]


def chorus_blinks(pcm: bytes, rate: int, since_s: float,
                  every_s: float = CHORUS_BLINK_EVERY_S) -> tuple[list[float], float]:
    """When to blink, in seconds into a chorus clip, given the last blink was
    `since_s` before it: at its start and at each pause for breath, no more
    often than `every_s`. Also returns the time from the last blink
    to the clip's end, for the next clip."""
    track = jaw_track(pcm, rate)
    need = BREATH_MS // JAW_MS
    blinks, last = [], -since_s
    if since_s >= every_s:
        blinks, last = [0.0], 0.0
    quiet = 0
    for i, pct in enumerate(track):
        quiet = quiet + 1 if pct == 0 else 0
        t = (i + 1 - need) * JAW_MS / 1000
        if quiet == need and t - last >= every_s:
            blinks.append(t)
            last = t
    return blinks, len(track) * JAW_MS / 1000 - last


def move_noise_s(degrees: int, hold_ms: int = 0, there_and_back: bool = True) -> float:
    """How long the mics should ignore the room for a move of `degrees`."""
    travel = degrees * SERVO_MS_PER_DEGREE * (2 if there_and_back else 1)
    return (travel + hold_ms) / 1000 + NOISE_MARGIN_S


# --- What a head is made of (hello's "body" and "calibration") ---

# Firmware from before "body": a servo jaw and servo eyes, calibrated in degrees.
LEGACY_BODY = {"kind": "servo", "legacy": True, "parts": {
    "jaw": {"type": "servo", "noisy": True, "poses": []},
    "eyes": {"type": "servo", "noisy": True, "poses": ["open", "blink", "surprised"]},
}}
LEGACY_FIELDS = (("jaw_closed", "jaw", "Closed"), ("jaw_open", "jaw", "Open"), ("eyes_open", "eyes", "Open"),
                 ("eyes_blink", "eyes", "Blink"), ("eyes_surprised", "eyes", "Surprised"))


def parse_body(body) -> dict:
    """hello's "body", tidied: {"kind", "legacy", "parts": {name: {"type",
    "noisy", "poses"}}}. Missing (older firmware) means the classic servo head
    ("legacy"). A part
    is noisy if it says so, or by default if it's a servo."""
    if not isinstance(body, dict) or not isinstance(body.get("parts"), dict):
        return LEGACY_BODY
    parts = {}
    for name, part in body["parts"].items():
        part = part if isinstance(part, dict) else {}
        kind = str(part.get("type", "servo"))
        poses = part.get("poses")
        parts[str(name)] = {"type": kind, "noisy": bool(part.get("noisy", kind == "servo")),
                            "poses": [str(p) for p in poses] if isinstance(poses, list) else []}
    return {"kind": str(body.get("kind", "custom")), "legacy": False, "parts": parts}


def parse_calibration(cal) -> dict | None:
    """hello's (or a "calibration" message's) calibration, as {"saved",
    "fields": [{"key", "label", "part", "unit", "min", "max", "value"}],
    "legacy"}. Older firmware sends the five servo angles as flat keys
    ("legacy": preview them with "servo" moves). None: nothing to calibrate."""
    if not isinstance(cal, dict):
        return None
    saved = bool(cal.get("saved"))
    if isinstance(cal.get("fields"), list):
        fields = []
        for f in cal["fields"]:
            if not isinstance(f, dict) or not f.get("key") or "value" not in f:
                continue
            try:  # a setting that isn't numbers is skipped, not the head
                lo, hi, value = int(f.get("min", 0)), int(f.get("max", 100)), int(f["value"])
            except (TypeError, ValueError):
                continue
            fields.append({"key": str(f["key"]), "label": str(f.get("label", f["key"])),
                           "part": str(f.get("part", "")), "unit": str(f.get("unit", "")),
                           "min": lo, "max": hi, "value": min(max(value, lo), hi)})
        return {"saved": saved, "fields": fields, "legacy": False}
    fields = [{"key": key, "label": label, "part": part, "unit": "°", "min": 0, "max": 180,
               "value": int(cal[key])} for key, part, label in LEGACY_FIELDS
              if isinstance(cal.get(key), (int, float))]
    return {"saved": saved, "fields": fields, "legacy": True}


def calibration_values(cal: dict | None) -> dict[str, int]:
    return {f["key"]: f["value"] for f in (cal or {}).get("fields", [])}
