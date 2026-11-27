"""Audio primitives: loudness, a simple energy endpointer, WAV files, a test
beep, and the jaw track that makes a head's mouth follow its voice.

Everything here is plain Python (no numpy), so it runs anywhere. Swap in
something better (Silero VAD, a streaming STT's endpointing) when you need it.
"""

import array
import logging
import math
import wave
from pathlib import Path

from protocol import CUE_NONE, FRAME_MS

log = logging.getLogger("starter")


def rms(pcm: bytes) -> float:
    """Loudness of a chunk of s16le audio, with its DC offset removed (the
    Atom Echo's mic sits well above zero)."""
    samples = array.array("h", pcm[:len(pcm) // 2 * 2])
    if not samples:
        return 0.0
    mean = sum(samples) / len(samples)
    return math.sqrt(sum((s - mean) ** 2 for s in samples) / len(samples))


class Endpointer:
    """Decides when someone has finished talking. Feed it each 40 ms mic frame;
    it returns the whole utterance once enough silence follows speech.

    Speech starts when a frame is `ratio` times louder than the noise floor
    (and at least `min_level`); it ends after `end_silence_ms` of quiet.
    Anything shorter than `min_speech_ms` (a cough, a servo whirr) is dropped.
    """

    def __init__(self, ratio: float = 3.0, min_level: float = 120.0, min_speech_ms: int = 400,
                 end_silence_ms: int = 700, max_utterance_ms: int = 15000):
        self.ratio = ratio
        self.min_level = min_level
        self.min_speech_frames = min_speech_ms // FRAME_MS
        self.end_silence_frames = end_silence_ms // FRAME_MS
        self.max_frames = max_utterance_ms // FRAME_MS
        self.preroll_frames = 8   # keep the start of the first word
        self.noise = 50.0
        self.reset()

    def reset(self):
        """Call when the mic (re)starts. The first frames are a switch-on pop."""
        self.settling = 2
        self.frames: list[bytes] = []
        self.preroll: list[bytes] = []
        self.speech_frames = 0
        self.silence_frames = 0
        self.in_speech = False

    def feed(self, pcm: bytes) -> bytes | None:
        """The finished utterance, or None while it isn't over yet."""
        if self.settling:
            self.settling -= 1
            return None
        level = rms(pcm)
        loud = level > max(self.noise * self.ratio, self.min_level)
        voiced = level > max(self.noise * 2.0, self.min_level * 0.45)
        if not voiced:
            self.noise = min(0.95 * self.noise + 0.05 * level, 60.0)

        if not self.in_speech:
            self.preroll = (self.preroll + [pcm])[-self.preroll_frames:]
            if loud:
                self.in_speech = True
                self.frames = list(self.preroll)
                self.speech_frames, self.silence_frames = 1, 0
                log.debug("speech start (level %.0f, noise %.0f)", level, self.noise)
            return None

        self.frames.append(pcm)
        if voiced:
            self.speech_frames += 1
            self.silence_frames = 0
        else:
            self.silence_frames += 1
        if self.silence_frames < self.end_silence_frames and len(self.frames) < self.max_frames:
            return None
        utterance, real = b"".join(self.frames), self.speech_frames >= self.min_speech_frames
        log.info("speech end: %s (%d ms)", "utterance" if real else "too short, ignored",
                 len(self.frames) * FRAME_MS)
        self.reset()
        return utterance if real else None


def load_wav(path: Path) -> tuple[bytes, int]:
    """16-bit WAV as (mono PCM, sample rate)."""
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError(f"{path}: need 16-bit PCM")
        pcm = w.readframes(w.getnframes())
        if w.getnchannels() > 1:
            pcm = array.array("h", pcm)[::w.getnchannels()].tobytes()
        return pcm, w.getframerate()


def save_wav(path: Path, pcm: bytes, rate: int):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)


def beeps(rate: int = 16000) -> bytes:
    """A rising three-note 'boop boop beep'."""
    out = array.array("h")
    for freq, ms in [(523, 140), (0, 60), (659, 140), (0, 60), (784, 260)]:
        n = rate * ms // 1000
        for i in range(n):
            fade = min(1.0, i / 80, (n - i) / 80)
            out.append(int(9000 * fade * math.sin(2 * math.pi * freq * i / rate)) if freq else 0)
    return out.tobytes()


# ---- the jaw track (§4.2a): mouth positions carried inside the reply audio

JAW_MS = 20        # one jaw position per this much audio
JAW_LEAD_MS = 60   # open just ahead of the sound: servos are slow
JAW_STEP = 10      # whole steps of 10%, so the servo isn't nudged constantly


def jaw_track(pcm: bytes, rate: int) -> list[int]:
    """Percent open (0..100) for each JAW_MS of `pcm`, from its loudness."""
    samples = array.array("h", pcm[:len(pcm) // 2 * 2])
    step = rate * JAW_MS // 1000
    env = [math.sqrt(sum(s * s for s in samples[i:i + step]) / len(samples[i:i + step]))
           for i in range(0, len(samples), step)]
    if not env:
        return []
    ref = sorted(env)[int(len(env) * 0.9)]
    floor = max(ref * 0.15, 150.0)
    if ref <= floor:
        return [0] * len(env)
    smooth = [sum(env[max(0, i - 1):i + 2]) / len(env[max(0, i - 1):i + 2]) for i in range(len(env))]
    pct = [int(round((min((e - floor) / (ref - floor), 1.0) ** 0.6 if e > floor else 0.0)
                     * 100 / JAW_STEP)) * JAW_STEP for e in smooth]
    lead = JAW_LEAD_MS // JAW_MS
    return pct[lead:] + [0] * min(lead, len(pct))


def jaw_frames(pcm: bytes, rate: int, chunk_ms: int, cue: int = CUE_NONE):
    """`pcm` cut into frames of `chunk_ms`, each as [n][cue][n jaw %][PCM].
    The eye cue (CUE_SURPRISED, CUE_BLINK) rides on the first frame."""
    track = jaw_track(pcm, rate)
    chunk = rate * 2 * chunk_ms // 1000
    per = chunk_ms // JAW_MS
    for k, offset in enumerate(range(0, len(pcm), chunk)):
        moves = track[k * per:(k + 1) * per]
        yield bytes([len(moves), cue if k == 0 else CUE_NONE, *moves]) + pcm[offset:offset + chunk]
