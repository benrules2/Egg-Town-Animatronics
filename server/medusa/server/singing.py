"""Sing to me: a spoken line, sung. The voice is taken apart with the WORLD
vocoder (pyworld: pitch, spectral envelope, aperiodicity), its syllables are
put on a steady beat (vowels stretched, consonants kept), each gets a note
of a simple tune with a glide in and some vibrato, and it's put back
together. The voice stays the character's own; only its pitch and timing
change.

A Tune is one song: its key (from the singer's own speaking pitch), tempo
and melodies, so the lines of a song belong together. A known song comes with
its real melody (pipeline.song_melody), moved to suit the voice; otherwise
lines alternate two made-up phrases (A B A B), the first ending up in the
air, the second at home. A song whose chords were looked up
(pipeline.song_sheet) gets a tune in its key, made over its chords.
"""

import random
import re

import numpy as np
import pyworld
from scipy.signal import argrelmin

FRAME_MS = 5.0
# Major pentatonic: hard to make sound wrong.
SCALE = [0, 2, 4, 7, 9]
# A real song's scale, for the notes between its chords' own.
MAJOR, MINOR = [0, 2, 4, 5, 7, 9, 11], [0, 2, 3, 5, 7, 8, 10]
# Vibrato: how fast, how wide (semitones), and how long a note is held before it starts.
VIBRATO_HZ = 5.5
VIBRATO_ST = 0.2
VIBRATO_AFTER_S = 0.18
# A note slides from the last one over this long, like a singer.
GLIDE_S = 0.05
# Syllables are at least this long (a split closer than this is noise), and
# found by vowel loudness: this band, where vowels are loud and m, n, l aren't.
MIN_SYLLABLE_S = 0.08
VOWEL_BAND_HZ = (500, 2500)
# Only a syllable's vowel is held: voiced frames within this many dB of its
# loudest. Its consonants (m, n, l, r included) keep their own speed, or the
# words smear.
VOWEL_CORE_DB = 10.0
# Pitch tracking: harvest is slower than dio (~0.35s a line) but its voicing
# is steadier, and the words came through clearer.
F0_FLOOR, F0_CEIL = 60.0, 600.0


class Tune:
    def __init__(self, seed: int | None = None, bpm: float | None = None, key: tuple[int, bool] | None = None):
        self.rng = random.Random(seed)
        self.beat_s = 60 / (bpm or self.rng.uniform(92, 112))
        self.key = key  # a real song's (pitch class, minor), from its chords
        self.tonic: float | None = None  # MIDI note, set from the first line's voice
        self.shift: int | None = None    # semitones a known melody is moved to suit the voice
        self.phrases: dict[str, list[int]] = {}
        self.riffs: dict[tuple, list[int]] = {}  # chords -> the MIDI notes sung over them
        self.last: int | None = None  # the last note sung over chords
        self.lines = 0

    def place(self, speaking: float):
        """The tonic, a few semitones under the voice's own pitch (MIDI
        `speaking`); in the song's key, if it has one, as near there as can be."""
        tonic = round(speaking) - 4
        if self.key:
            up = (self.key[0] - tonic) % 12
            tonic += up if up <= 6 else up - 12
        self.tonic = tonic

    def _over_chords(self, n: int, chords: list[tuple[int, bool]]) -> list[int]:
        """MIDI notes for `n` syllables over `chords` ((root, minor) each,
        spread evenly): the chord's own notes on the beat and to end the line,
        the key's scale between, mostly moving by small steps. The same chords
        later get the same tune, so a chorus comes back the same."""
        known = self.riffs.get(tuple(chords))
        if known and len(known) >= 2:
            return [known[round(i * (len(known) - 1) / max(1, n - 1))] for i in range(n)]
        minor_key = self.key[1] if self.key else chords[0][1]
        scale = {(self.tonic + s) % 12 for s in (MINOR if minor_key else MAJOR)}
        prev = self.last if self.last is not None else self.tonic + 4
        out = []
        for i in range(n):
            root, minor = chords[min(i * len(chords) // n, len(chords) - 1)]
            third = (root + (3 if minor else 4)) % 12
            if i == n - 1:
                pool = {root, third}  # settle at the end of the line
            elif i % 2 == 0:
                pool = {root, third, (root + 7) % 12}
            else:
                pool = scale
            options = [m for m in range(self.tonic - 5, self.tonic + 13) if m % 12 in pool]
            # Near the last note, not too often the same one, drifting back to the middle.
            prev = min(options, key=lambda m: 0.6 * abs(m - prev) + 3.5 * (m == prev)
                       + 0.2 * abs(m - self.tonic - 5) + self.rng.uniform(0, 3))
            out.append(prev)
        self.last = prev
        self.riffs[tuple(chords)] = out
        return out

    def _phrase(self, name: str, n: int, home: bool) -> list[int]:
        """`n` scale degrees (0 = tonic; 5 = an octave up), reusing the
        phrase's contour if it's been sung before so the song repeats."""
        known = self.phrases.get(name)
        if known and len(known) >= 2:
            # Stretch or squeeze the melody to this many syllables.
            return [known[round(i * (len(known) - 1) / max(1, n - 1))] for i in range(n)]
        degree, out = self.rng.choice([2, 3, 4]), []
        for i in range(n):
            out.append(degree)
            degree = min(max(degree + self.rng.choice([-2, -1, -1, 0, 1, 1, 2]), 0), 7)
        if out:
            out[-1] = 0 if home else self.rng.choice([3, 4])  # home on the tonic, or up on the fifth
            if n > 2 and abs(out[-2] - out[-1]) > 2:
                out[-2] = out[-1] + (1 if out[-2] > out[-1] else -1)
        self.phrases[name] = out
        return out

    def notes(self, n: int, chords: list[tuple[int, bool]] | None = None) -> list[float]:
        """MIDI notes for the next line's `n` syllables, over its `chords` if it has them."""
        if chords:
            self.lines += 1
            return self._over_chords(n, chords)
        home = self.lines % 2 == 1
        degrees = self._phrase("B" if home else "A", n, home)
        self.lines += 1
        return [self.tonic + 12 * (d // len(SCALE)) + SCALE[d % len(SCALE)] for d in degrees]

    def lengths(self, n: int) -> list[float]:
        """Seconds for each of `n` syllables: mostly eighth notes, the odd
        quarter, and the last one held."""
        out = [self.beat_s / 2 * (2 if self.rng.random() < 0.18 else 1) for _ in range(n)]
        if out:
            out[-1] = self.beat_s * 2
        return out


def count_syllables(text: str) -> int:
    """Roughly, from the spelling: vowel groups, less a silent final e."""
    total = 0
    for word in re.findall(r"[a-z']+", text.lower()):
        n = len(re.findall(r"[aeiouy]+", word))
        if word.endswith("e") and not word.endswith(("le", "ee", "ye")) and n > 1:
            n -= 1
        total += max(1, n)
    return total


def _syllables(f0: np.ndarray, vowel: np.ndarray, want: int) -> list[int]:
    """Frame indices where `want` syllables start: every voiced run starts one,
    and the deepest vowel-loudness dips inside runs split them further
    (connected speech runs syllables together)."""
    voiced = f0 > 0
    edges = np.flatnonzero(np.diff(np.concatenate([[0], voiced.astype(int), [0]])))
    runs = [(a, b) for a, b in zip(edges[::2], edges[1::2]) if b - a >= 4]  # under 20ms isn't one
    min_gap = int(MIN_SYLLABLE_S * 1000 / FRAME_MS)
    starts = []
    for a, _ in runs:
        if not starts or a - starts[-1] >= min_gap:
            starts.append(a)
    smooth = np.convolve(vowel, np.ones(5) / 5, mode="same")
    dips = []
    for a, b in runs:
        for k in argrelmin(smooth[a:b], order=min_gap // 2)[0] + a:
            if k - a >= min_gap and b - k >= min_gap:
                depth = min(smooth[a:k].max(), smooth[k:b].max()) - smooth[k]
                dips.append((depth, k))
    for depth, k in sorted(dips, reverse=True):
        if len(starts) >= want or depth < 0.3:
            break
        if all(abs(k - s) >= min_gap for s in starts):
            starts.append(k)
    starts.sort()
    # Exactly `want`, so each note gets a syllable: halve the longest stretch
    # while there are too few, drop the shortest while there are too many.
    end = runs[-1][1] if runs else len(f0)
    while starts and len(starts) < want:
        spans = [b - a for a, b in zip(starts, starts[1:] + [end])]
        k = int(np.argmax(spans))
        if spans[k] < 2 * min_gap:
            break
        starts.insert(k + 1, starts[k] + spans[k] // 2)
    while len(starts) > max(want, 1):
        spans = [b - a for a, b in zip(starts, starts[1:] + [end])]
        del starts[1 + int(np.argmin(spans[1:]))]
    return starts


def _analyse(pcm: bytes, rate: int) -> dict | None:
    """The WORLD parts of a spoken line, or None if there's too little voice to sing."""
    x = np.frombuffer(pcm, "<i2").astype(np.float64) / 32768
    if len(x) < rate // 10:
        return None
    f0, t = pyworld.harvest(x, rate, frame_period=FRAME_MS, f0_floor=F0_FLOOR, f0_ceil=F0_CEIL)
    sp = pyworld.cheaptrick(x, f0, t, rate)
    ap = pyworld.d4c(x, f0, t, rate)
    fft = (sp.shape[1] - 1) * 2
    lo, hi = (int(hz * fft / rate) for hz in VOWEL_BAND_HZ)
    voiced = f0 > 0
    if voiced.sum() < 10:
        return None
    return {"x": x, "f0": f0, "sp": sp, "ap": ap, "voiced": voiced,
            "vowel": 10 * np.log10(sp[:, lo:hi].sum(axis=1) + 1e-12),
            "speaking": 69 + 12 * np.log2(np.median(f0[voiced]) / 440)}


def _score(a: dict, tune: Tune, text: str, melody: list | None,
           chords: list | None = None) -> tuple[list[int], list[float], list[float]]:
    """The line's syllable starts (frames of `a`), notes (MIDI) and lengths (seconds)."""
    if tune.tonic is None:
        # The tune sits around the voice's own pitch.
        tune.place(a["speaking"])
    if melody and tune.shift is None:
        # A known melody, moved so its middle sits a little under the speaking
        # voice: the further it's moved from how the words were spoken, the
        # crunchier they get (words heard right: 93% here, 88% two semitones up).
        tune.shift = round(a["speaking"] - 3 - float(np.median([m for _, m, _ in melody])))

    starts = _syllables(a["f0"], a["vowel"], len(melody) if melody else count_syllables(text))
    if not starts:
        return [], [], []
    if melody:
        # Fewer syllables found than notes (a very short line): the first ones.
        notes = [m + tune.shift for _, m, _ in melody[:len(starts)]]
        lengths = [beats * tune.beat_s for _, _, beats in melody[:len(starts)]]
        notes += notes[-1:] * (len(starts) - len(notes))
        lengths += lengths[-1:] * (len(starts) - len(lengths))
    else:
        notes = tune.notes(len(starts), chords)
        lengths = tune.lengths(len(starts))
    return starts, notes, lengths


def _render(spoken: dict, starts: list[int], notes: list[float], lengths: list[float], rate: int,
            beat_s: float) -> bytes:
    """`spoken` (_analyse) sung: syllable k from starts[k], on notes[k] for lengths[k] seconds."""
    f0, sp, ap, vowel, voiced, x = (spoken[k] for k in ("f0", "sp", "ap", "vowel", "voiced", "x"))
    frame_s = FRAME_MS / 1000

    # Each syllable runs from its start to the next one's (consonants before a
    # vowel end the previous beat, as singers do). Its unvoiced frames keep their
    # speed; its voiced frames stretch (or squeeze, a little) to fill its beat.
    bounds = [0] + starts[1:] + [len(f0)]
    src, pitch = [], []
    for k in range(len(starts)):
        a, b = bounds[k], bounds[k + 1]
        seg = np.arange(a, b)
        v = voiced[a:b]
        core = v & (vowel[a:b] >= vowel[a:b][v].max() - VOWEL_CORE_DB) if v.any() else v
        nv, nu = int(core.sum()), int((~core).sum())
        target = lengths[k] / frame_s
        rate_v = max((target - nu) / nv, 0.6) if nv else 1.0
        weights = np.where(core, rate_v, 1.0)
        out_n = max(1, int(round(weights.sum())))
        # Where each output frame reads from, on a cumulative-weight scale.
        edges = np.concatenate([[0], np.cumsum(weights)])
        positions = np.interp(np.arange(out_n) + 0.5, edges, np.concatenate([seg - 0.5, [b - 0.5]]))
        src.append(np.clip(positions, 0, len(f0) - 1))
        midi = np.full(out_n, notes[k], dtype=np.float64)
        prev = notes[k - 1] if k else notes[k]
        glide = int(GLIDE_S / frame_s)
        midi[:glide] = np.linspace(prev, notes[k], min(glide, out_n) + 1)[1:][:out_n] if glide else midi[:glide]
        held = np.arange(out_n) * frame_s - VIBRATO_AFTER_S
        depth = np.clip(held / 0.15, 0, 1) * VIBRATO_ST
        midi += depth * np.sin(2 * np.pi * VIBRATO_HZ * np.maximum(held, 0))
        pitch.append(midi)
    src, midi = np.concatenate(src), np.concatenate(pitch)

    # Read the envelope and aperiodicity at those positions, between frames.
    lo = np.floor(src).astype(int)
    hi = np.minimum(lo + 1, len(f0) - 1)
    w = (src - lo)[:, None]
    new_sp = np.ascontiguousarray(sp[lo] * (1 - w) + sp[hi] * w)
    new_ap = np.ascontiguousarray(ap[lo] * (1 - w) + ap[hi] * w)
    new_f0 = np.where(voiced[np.rint(src).astype(int)], 440 * 2 ** ((midi - 69) / 12), 0.0)

    y = pyworld.synthesize(new_f0, new_sp, new_ap, rate, FRAME_MS)
    # As loud as it was spoken, then a breath before the next line.
    gain = np.sqrt(np.mean(x ** 2) / max(np.mean(y ** 2), 1e-12))
    rest = np.zeros(int(rate * beat_s / 2))
    return (np.clip(np.concatenate([y * gain, rest]), -1, 1) * 32767).astype("<i2").tobytes()


def sing(pcm: bytes, rate: int, tune: Tune, text: str, melody: list[tuple[str, int, float]] | None = None,
         chords: list[tuple[int, bool]] | None = None) -> bytes:
    """`pcm` (16-bit mono), saying `text`, sung as the next line of `tune`:
    to `melody` ((syllable, MIDI note, beats) each) if it's a known song, or
    over `chords` ((root, minor) each) if its chords were looked up."""
    a = _analyse(pcm, rate)
    if a is None:
        return pcm
    starts, notes, lengths = _score(a, tune, text, melody, chords)
    return _render(a, starts, notes, lengths, rate, tune.beat_s) if starts else pcm


def sing_together(takes: list[bytes], rate: int, tune: Tune, text: str,
                  melody: list[tuple[str, int, float]] | None = None,
                  chords: list[tuple[int, bool]] | None = None) -> list[bytes]:
    """Several voices' takes of `text`, already lined up with the first
    (relay.takes), sung as one line of `tune`: the first take's syllables and
    notes for all of them, so they land together, each voice moved by whole
    octaves to stay near its own pitch (words further from how they were
    spoken get crunchier)."""
    parts = [_analyse(p, rate) for p in takes]
    lead = parts[0]
    if lead is None:
        return [sing(takes[0], rate, tune, text, melody, chords)]
    starts, notes, lengths = _score(lead, tune, text, melody, chords)
    if not starts:
        return [takes[0]]
    out = []
    for a in parts:
        if a is None:
            continue
        octave = 12 * round((a["speaking"] - lead["speaking"]) / 12)
        # Taken from the lead's frames: the takes are its length, near enough.
        own = [min(s, len(a["f0"]) - 1) for s in starts]
        out.append(_render(a, own, [n + octave for n in notes], lengths, rate, tune.beat_s))
    return out
