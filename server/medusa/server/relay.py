"""The heads speaking as one: a chorus everyone says together, and the hive
mind, where a line is passed between them mid-sentence.

Chorus: the line is rendered in every head's voice at the same length (the
first voice sets it), every other take is warped onto the first syllable by
syllable (warp), then they're mixed into one track that every head plays, so
they can't drift apart.

Hive mind: the story is cut into runs of random lengths, each said by a
random head other than the last, and each run is rendered on its own in the
voice of the head that says it: distinct clips, so
no head carries a trace of anyone else's words. The room renders them in order
(Turn._tell_story) and sends each clip when the one before it should have
finished (Turn._play_sequence); the last line is the chorus.
"""

import random
import re
from collections.abc import Callable, Hashable

import numpy as np

# Words per run before the next head takes over, and how often each length
# comes up: mostly six or seven, now and then a longer stretch. (Runs of one
# to four words were too jarring to listen to.)
RUN_WORDS = {5: 2, 6: 3, 7: 3, 8: 2, 9: 1, 10: 1}
MIN_RUN = min(RUN_WORDS)

SENTENCE_END = re.compile(r"(?<=[.!?])[\"')\]]*\s+")


def sentences(text: str) -> list[str]:
    return [s.strip() for s in SENTENCE_END.split(text) if s.strip()]


def runs(words: list[str]) -> list[str]:
    """`words` cut into runs of random lengths (RUN_WORDS)."""
    out, i = [], 0
    while i < len(words):
        n = random.choices(list(RUN_WORDS), weights=list(RUN_WORDS.values()))[0]
        # No short leftover at the very end: it joins this run.
        if len(words) - (i + n) < MIN_RUN:
            n = len(words) - i
        out.append(" ".join(words[i:i + n]))
        i += n
    return out


def trim(pcm: bytes, level: int = 300, keep: int = 480) -> bytes:
    """Without the quiet lead-in and tail TTS pads each clip with (keeping
    `keep` samples, 20ms at 24kHz, either side so words aren't clipped)."""
    audio = np.frombuffer(pcm, "<i2")
    loud = np.flatnonzero(np.abs(audio) > level)
    if not len(loud):
        return pcm
    return audio[max(loud[0] - keep, 0):loud[-1] + keep + 1].tobytes()


def mix(pcms: list[bytes]) -> bytes:
    """Several takes of the same line as one track, as loud as the takes were."""
    if len(pcms) == 1:
        return pcms[0]
    takes = [np.frombuffer(p, "<i2").astype(np.float64) for p in pcms]
    n = max(len(t) for t in takes)
    total = sum(np.pad(t, (0, n - len(t))) for t in takes)
    rms = np.sqrt(np.mean(total ** 2)) or 1.0
    target = np.mean([np.sqrt(np.mean(t ** 2)) for t in takes])
    # Same loudness as one take; a soft limit instead of clipping the peaks.
    out = np.tanh(total * (target / rms) / 32767 * 1.2) * 32767
    return out.astype("<i2").tobytes()


def warp(take: np.ndarray, lead: np.ndarray, rate: int, anchor_ms: int = 120) -> np.ndarray:
    """`take` re-timed to follow `lead` syllable by syllable: dynamic time
    warping matches their sounds (MFCCs), then each stretch of `take` between
    matched anchors is time-stretched (pitch kept) to the lead's length for
    it, with short crossfades at the joins."""
    import librosa
    hop = rate // 100
    a, b = lead.astype(np.float32) / 32768, take.astype(np.float32) / 32768
    fa = librosa.feature.mfcc(y=a, sr=rate, n_mfcc=20, hop_length=hop, n_fft=hop * 4)
    fb = librosa.feature.mfcc(y=b, sr=rate, n_mfcc=20, hop_length=hop, n_fft=hop * 4)
    # Each take's features normalised on its own (different voices, different
    # timbres); Euclidean, as cosine breaks on frames of digital silence.
    norm = lambda f: (f - f.mean(axis=1, keepdims=True)) / (f.std(axis=1, keepdims=True) + 1e-6)
    _, path = librosa.sequence.dtw(X=norm(fa), Y=norm(fb), metric="euclidean")
    path = path[::-1]
    # The take's frame for each lead frame (the middle of the matches).
    match = np.zeros(fa.shape[1])
    for i in range(fa.shape[1]):
        match[i] = np.median(path[path[:, 0] == i, 1])
    step = max(anchor_ms // 10, 2)
    anchors = [(0, 0)]
    for i in range(step, fa.shape[1] - step // 2, step):
        j = int(match[i])
        if j > anchors[-1][1] + 2:
            anchors.append((i, j))
    anchors.append((len(a) // hop, len(b) // hop))
    xf = rate * 8 // 1000  # 8ms crossfades
    out = np.zeros(len(a) + xf * 2, np.float32)
    for (i0, j0), (i1, j1) in zip(anchors, anchors[1:]):
        src = b[j0 * hop:j1 * hop]
        want = (i1 - i0) * hop
        if len(src) < hop or want < hop:
            continue
        seg = librosa.effects.time_stretch(np.pad(src, (xf, xf)), rate=len(src) / want, n_fft=512)
        seg = librosa.util.fix_length(seg, size=want + 2 * xf)
        ramp = np.linspace(0, 1, xf)
        seg[:xf] *= ramp
        seg[-xf:] *= ramp[::-1]
        start = i0 * hop
        out[start:start + len(seg)] += seg[:len(out) - start]
    return (np.clip(out[xf:xf + len(a)], -1, 1) * 32767).astype(np.int16)


def takes(text: str, voices: list[Hashable], render: Callable[..., bytes], rate: int) -> list[bytes]:
    """`text` from every voice in `voices`, lined up: rendered at the same
    length (the first voice sets it), then every other take warped onto the
    first one syllable by syllable, so they land together.
    `render(voice, text, duration=None)` returns 16-bit PCM at `rate`."""
    first = render(voices[0], text)
    seconds = len(first) / 2 / rate
    lead = np.frombuffer(trim(first), "<i2")
    return [lead.tobytes()] + [warp(np.frombuffer(trim(render(v, text, duration=seconds)), "<i2"), lead, rate)
                               .tobytes() for v in voices[1:]]


def chorus(text: str, voices: list[Hashable], render: Callable[..., bytes], rate: int) -> bytes:
    """`text` said by every voice in `voices` at once (takes), as one mixed track."""
    return mix(takes(text, voices, render, rate))


def warmup(rate: int = 24000):
    """librosa compiles its DTW and MFCC code on first use (~13s); do it at
    startup rather than in front of the first chorus."""
    noise = (np.random.default_rng(0).standard_normal(rate) * 3000).astype(np.int16)
    warp(noise, noise, rate)


def plan(story: list[str], heads: list[Hashable]) -> list[tuple]:
    """Who says what in the hive mind, in order: [(head, words)], head None
    for the last line, which everyone says together."""
    # Runs carry on across sentence ends (a head may finish one sentence and
    # start the next), so the hand-offs don't fall on the full stops.
    body, last = (story[:-1], story[-1]) if len(story) > 1 else (story, None)
    out, speaker = [], None
    for words in runs(" ".join(body).split()):
        # Anyone but whoever just spoke, at random: no fixed circle.
        speaker = random.choice([h for h in heads if h is not speaker] or heads)
        out.append((speaker, words))
    if last:
        out.append((None, last))
    return out
