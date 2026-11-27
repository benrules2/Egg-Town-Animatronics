"""Traditional songs (all public domain) a head can sing to their real tune
(singing.py): the words, split as they're sung, each syllable with its note
and length in beats (a quarter note is 1). "-" after a syllable joins it to
the next one in the word. Written in C, or near it; the singer moves the
whole song to suit its voice.

Asked for one of these, a head sings it from here; anything else gets
original lyrics and a made-up tune. {name} in Happy Birthday is filled in.
"""

import re

SONGS = {
    "twinkle twinkle little star": [
        "Twin-:C4:1 kle:C4:1 twin-:G4:1 kle:G4:1 lit-:A4:1 tle:A4:1 star:G4:2",
        "How:F4:1 I:F4:1 won-:E4:1 der:E4:1 what:D4:1 you:D4:1 are:C4:2",
        "Up:G4:1 a-:G4:1 bove:F4:1 the:F4:1 world:E4:1 so:E4:1 high:D4:2",
        "Like:G4:1 a:G4:1 di-:F4:1 a-:F4:1 mond:E4:1 in:E4:1 the:D4:1 sky:D4:1",
        "Twin-:C4:1 kle:C4:1 twin-:G4:1 kle:G4:1 lit-:A4:1 tle:A4:1 star:G4:2",
        "How:F4:1 I:F4:1 won-:E4:1 der:E4:1 what:D4:1 you:D4:1 are:C4:2",
    ],
    "baa baa black sheep": [
        "Baa:C4:1 baa:C4:1 black:G4:1 sheep:G4:1",
        "have:A4:0.5 you:A4:0.5 a-:A4:0.5 ny:A4:0.5 wool:G4:2",
        "Yes:F4:1 sir:F4:1 yes:E4:1 sir:E4:1",
        "three:D4:1 bags:D4:1 full:C4:2",
        "One:G4:1 for:G4:0.5 the:G4:0.5 mas-:F4:1 ter:F4:1",
        "and:E4:1 one:E4:0.5 for:E4:0.5 the:E4:0.5 dame:D4:1.5",
        "And:G4:0.5 one:G4:0.5 for:G4:0.5 the:G4:0.5 lit-:F4:0.5 tle:F4:0.5 boy:F4:1",
        "who:E4:0.5 lives:E4:0.5 down:E4:0.5 the:E4:0.5 lane:D4:2",
    ],
    "happy birthday": [
        "Hap-:G3:0.75 py:G3:0.25 birth-:A3:1 day:G3:1 to:C4:1 you:B3:2",
        "Hap-:G3:0.75 py:G3:0.25 birth-:A3:1 day:G3:1 to:D4:1 you:C4:2",
        "Hap-:G3:0.75 py:G3:0.25 birth-:G4:1 day:E4:1 dear:C4:1 {name}",
        "Hap-:F4:0.75 py:F4:0.25 birth-:E4:1 day:C4:1 to:D4:1 you:C4:2",
    ],
    "mary had a little lamb": [
        "Ma-:E4:1 ry:D4:1 had:C4:1 a:D4:1 lit-:E4:1 tle:E4:1 lamb:E4:2",
        "lit-:D4:1 tle:D4:1 lamb:D4:2 lit-:E4:1 tle:G4:1 lamb:G4:2",
        "Ma-:E4:1 ry:D4:1 had:C4:1 a:D4:1 lit-:E4:1 tle:E4:1 lamb:E4:1 its:E4:1",
        "fleece:D4:1 was:D4:1 white:E4:1 as:D4:1 snow:C4:3",
    ],
    "row row row your boat": [
        "Row:C4:1.5 row:C4:1.5 row:C4:1 your:D4:0.5 boat:E4:1.5",
        "gent-:E4:1 ly:D4:0.5 down:E4:1 the:F4:0.5 stream:G4:3",
        "Mer-:C5:0.5 ri-:C5:0.5 ly:C5:0.5 mer-:G4:0.5 ri-:G4:0.5 ly:G4:0.5 "
        "mer-:E4:0.5 ri-:E4:0.5 ly:E4:0.5 mer-:C4:0.5 ri-:C4:0.5 ly:C4:0.5",
        "life:G4:1 is:F4:0.5 but:E4:1 a:D4:0.5 dream:C4:3",
    ],
    "old macdonald had a farm": [
        "Old:G4:1 Mac-:G4:1 Don-:G4:1 ald:D4:1 had:E4:1 a:E4:1 farm:D4:2",
        "E:B4:1 I:B4:1 E:A4:1 I:A4:1 O:G4:3",
        "And:D4:1 on:G4:1 that:G4:1 farm:G4:1 he:D4:1 had:E4:1 a:E4:1 cow:D4:2",
        "E:B4:1 I:B4:1 E:A4:1 I:A4:1 O:G4:3",
    ],
    "jingle bells": [
        "Jin-:E4:1 gle:E4:1 bells:E4:2 jin-:E4:1 gle:E4:1 bells:E4:2",
        "jin-:E4:1 gle:G4:1 all:C4:1.5 the:D4:0.5 way:E4:4",
        "Oh:F4:1 what:F4:1 fun:F4:1.5 it:F4:0.5 is:F4:1 to:E4:1 ride:E4:1",
        "in:E4:0.5 a:E4:0.5 one:E4:1 horse:D4:1 o-:D4:1 pen:E4:1 sleigh:D4:2 hey:G4:2",
        "Jin-:E4:1 gle:E4:1 bells:E4:2 jin-:E4:1 gle:E4:1 bells:E4:2",
        "jin-:E4:1 gle:G4:1 all:C4:1.5 the:D4:0.5 way:E4:4",
        "Oh:F4:1 what:F4:1 fun:F4:1.5 it:F4:0.5 is:F4:1 to:E4:1 ride:E4:1",
        "in:E4:0.5 a:E4:0.5 one:E4:1 horse:G4:1 o-:G4:1 pen:F4:1 sleigh:D4:1 hey:C4:3",
    ],
    "are you sleeping": [
        "Are:C4:1 you:D4:1 sleep-:E4:1 ing:C4:1 are:C4:1 you:D4:1 sleep-:E4:1 ing:C4:1",
        "Bro-:E4:1 ther:F4:1 John:G4:2 bro-:E4:1 ther:F4:1 John:G4:2",
        "Morn-:G4:0.5 ing:A4:0.5 bells:G4:0.5 are:F4:0.5 ring-:E4:1 ing:C4:1",
        "morn-:G4:0.5 ing:A4:0.5 bells:G4:0.5 are:F4:0.5 ring-:E4:1 ing:C4:1",
        "Ding:C4:1 dang:G3:1 dong:C4:2 ding:C4:1 dang:G3:1 dong:C4:2",
    ],
    "london bridge is falling down": [
        "Lon-:G4:1.5 don:A4:0.5 Bridge:G4:1 is:F4:1 fall-:E4:1 ing:F4:1 down:G4:2",
        "fall-:D4:1 ing:E4:1 down:F4:2 fall-:E4:1 ing:F4:1 down:G4:2",
        "Lon-:G4:1.5 don:A4:0.5 Bridge:G4:1 is:F4:1 fall-:E4:1 ing:F4:1 down:G4:2",
        "my:D4:2 fair:G4:2 la-:E4:1 dy:C4:3",
    ],
}
ALIASES = {
    "twinkle twinkle": "twinkle twinkle little star", "twinkle": "twinkle twinkle little star",
    "baa baa": "baa baa black sheep", "ba ba black sheep": "baa baa black sheep",
    "happy birthday to you": "happy birthday",
    "mary had a lamb": "mary had a little lamb", "row your boat": "row row row your boat",
    "old mcdonald": "old macdonald had a farm", "old macdonald": "old macdonald had a farm",
    "old mcdonald had a farm": "old macdonald had a farm",
    "frere jacques": "are you sleeping", "frère jacques": "are you sleeping",
    "brother john": "are you sleeping", "london bridge": "london bridge is falling down",
}
NOTE = re.compile(r"^([A-G])([#b]?)(-?\d)$")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-zè\s]", "", text.lower().replace("-", " "))).strip()


def find(title: str | None, request: str = "") -> str | None:
    """The songbook's name for `title` (or a song named in `request`)."""
    for text in (title or "", request):
        text = _norm(text)
        if not text:
            continue
        for key in sorted([*SONGS, *ALIASES], key=len, reverse=True):
            if key in text or (text in key and len(text) > 6):
                return ALIASES.get(key, key)
    return None


def midi(note: str) -> int:
    m = NOTE.match(note)
    pitch = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}[m.group(1)]
    return 12 * (int(m.group(3)) + 1) + pitch + {"#": 1, "b": -1}.get(m.group(2), 0)


def _name_notes(name: str) -> str:
    """Happy Birthday's "dear ___" over B3 then a held A3, however many
    syllables the name has."""
    # Syllables: split each consonant run between vowels down the middle (An-kush, Wal-ter).
    vowels = [m.span() for m in re.finditer(r"[aeiouy]+", name, re.IGNORECASE)]
    cuts = [(end + start) // 2 + (start - end) % 2 for (_, end), (start, _) in zip(vowels, vowels[1:])]
    parts = [name[a:b] for a, b in zip([0, *cuts], [*cuts, len(name)])]
    parts = [name] if len(parts) > 3 else parts
    if len(parts) == 1:
        return f"{name}:A3:3"
    *head, last = parts
    lead = 1 / len(head)
    return " ".join(f"{p}-:B3:{lead:g}" for p in head) + f" {last}:A3:2"


def lines(song: str, name: str = "") -> list[tuple[str, list[tuple[str, int, float]]]]:
    """(the line's words, [(syllable, MIDI note, beats)]) for each line."""
    out = []
    for line in SONGS[song]:
        line = line.replace("{name}", _name_notes(re.sub(r"[^A-Za-z' ]", "", name).strip() or "friend"))
        notes, words = [], ""
        for item in line.split():
            syllable, note, beats = item.rsplit(":", 2)
            joined = syllable.endswith("-")
            syllable = syllable.rstrip("-")
            notes.append((syllable, midi(note), float(beats)))
            words += syllable + ("" if joined else " ")
        out.append((words.strip(), notes))
    return out
