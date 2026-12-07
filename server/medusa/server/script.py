"""Script mode: feed in a script and the heads act it out, word for word.

A script is lines of dialogue, each with the role that says it:

    ROMEO: But soft, what light through yonder window breaks?
    JULIET (calling): Romeo? Is that you?

or screenplay style, the role on a line of its own in capitals and its lines
below. Stage directions, a line of their own in (brackets), are skipped;
inside a line, "(laughs)" becomes a laugh and any other (direction) is
dropped. A line with no role carries on the one before.

Casting decides who plays what: a role named for a head or its character goes
to it, "Human", "You" or "Me" goes to a person, and the rest are matched to
the heads by the chat model (pipeline.cast_script), else shared out by how
much each says, without one head playing both sides of an exchange where it
can be helped. Any role can be given to a human instead: the heads wait for a
person to say that line (by mic) before carrying on; the page shows it as a cue.

This module is the script and the show's state: Room (room.py) runs the lines.
"""

import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("robo-stub")

HUMAN = "human"
# Roles a person plays unless cast otherwise.
HUMAN_ROLES = {"human", "you", "me", "person", "visitor", "audience", "user"}
MAX_LINES = 400
MAX_LINE_CHARS = 600
# A human line counts as said once a person has said this share of its words
# (or its last words); a long line said in bits gets HUMAN_PAUSE_S of quiet
# after a part before the heads carry on anyway.
HUMAN_SHARE = 0.5
HUMAN_PAUSE_S = 4.0

# "ROMEO: line", "Lady Capulet (aside): line", "2ND WITCH. line".
_LABELLED = re.compile(r"^\s*([A-Za-z][\w .'&-]{0,30}?)\s*(\([^)]*\))?\s*[:：]\s*(.*)$")
_PLAY_STYLE = re.compile(r"^\s*([A-Z][A-Z0-9 .'&-]{0,30}[A-Z0-9])\.\s+(\S.*)$")
# A role on a line of its own, screenplay style: capitals, maybe "(V.O.)".
_HEADING = re.compile(r"^\s*([A-Z][A-Z0-9 .'&-]{0,30}[A-Z0-9])\s*(\([^)]*\))?\s*$")
_DIRECTION = re.compile(r"^\s*[(\[].*[)\]]\s*$")
_SCENE_HEADING = re.compile(r"^\s*(INT\.|EXT\.|SCENE\b|ACT\b|FADE\b|CUT TO\b|THE END\b|CURTAIN\b)", re.I)
# Directions said as sounds (OmniVoice's tags); every other one is dropped.
_SOUNDS = {"laugh": "[laughter]", "laughs": "[laughter]", "laughing": "[laughter]", "chuckles": "[laughter]",
           "giggles": "[laughter]", "laughter": "[laughter]"}


@dataclass
class Line:
    role: str
    text: str


@dataclass
class Role:
    name: str
    lines: int = 0
    words: int = 0
    sample: list[str] = field(default_factory=list)


def _spoken(text: str) -> str:
    """A line as said: (laughs) as a laugh, other (directions) and *actions* out."""
    def direction(m):
        said = m.group(1).strip().lower().rstrip(".")
        return f" {_SOUNDS[said]} " if said in _SOUNDS else " "
    text = re.sub(r"\(([^)]*)\)", direction, text)
    text = re.sub(r"\[([^\]]*)\]", lambda m: m.group(0) if m.group(0) in _SOUNDS.values() else " ", text)
    text = re.sub(r"\*[^*]+\*", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _role_name(name: str) -> str:
    """"ROMEO" -> "Romeo"; mixed case is kept as written."""
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name.title() if name.isupper() else name


def _is_label(name: str) -> bool:
    """"Lady Capulet" or "ROMEO", not "But soft" (every word a capital) or a sentence."""
    words = name.split()
    return 0 < len(words) <= 3 and all(w[0].isupper() or w[0].isdigit() for w in words) \
        and not (len(words) > 1 and name.istitle() and words[0].lower() in _NOT_NAMES)


_NOT_NAMES = {"but", "and", "so", "then", "now", "well", "oh", "the", "here", "this", "note", "what", "why"}


def parse(text: str) -> list[Line]:
    """The script's lines in order. ValueError if there are none."""
    lines: list[Line] = []
    role = ""
    for raw in text.replace("\r", "").split("\n"):
        if not raw.strip():
            continue
        if _DIRECTION.match(raw) or _SCENE_HEADING.match(raw) or raw.strip().startswith("#"):
            continue
        labelled = True
        if (m := _LABELLED.match(raw)) and _is_label(m.group(1)):
            role, said = _role_name(m.group(1)), m.group(3)
        elif (m := _PLAY_STYLE.match(raw)) and len(m.group(1).split()) <= 3:
            role, said = _role_name(m.group(1)), m.group(2)
        elif (m := _HEADING.match(raw)) and len(m.group(1).split()) <= 3:
            role = _role_name(m.group(1))
            continue
        else:
            said, labelled = raw, False
        said = _spoken(said or "")
        if not said or not role:
            continue
        if lines and lines[-1].role == role and not labelled:
            # A line with no role carries on the one before.
            lines[-1].text = f"{lines[-1].text} {said}"[:MAX_LINE_CHARS]
        else:
            lines.append(Line(role, said[:MAX_LINE_CHARS]))
        if len(lines) >= MAX_LINES:
            break
    if not lines:
        raise ValueError('that doesn\'t look like a script: write each line as "NAME: what they say"')
    return lines


def roles(lines: list[Line]) -> list[Role]:
    """Each role, in the order they first speak."""
    out: dict[str, Role] = {}
    for line in lines:
        r = out.setdefault(line.role, Role(line.role))
        r.lines += 1
        r.words += len(line.text.split())
        if len(r.sample) < 3:
            r.sample.append(line.text[:120])
    return list(out.values())


def _words(name: str) -> set[str]:
    return {w for w in re.findall(r"[a-z']+", name.lower()) if len(w) > 2}


def _exchanges(lines: list[Line]) -> dict[frozenset, int]:
    """How often each pair of roles speak one straight after the other."""
    pairs: dict[frozenset, int] = {}
    for a, b in zip(lines, lines[1:]):
        if a.role != b.role:
            key = frozenset((a.role, b.role))
            pairs[key] = pairs.get(key, 0) + 1
    return pairs


def named_cast(role_names: list[str], heads: list[tuple[str, str]]) -> dict[str, str]:
    """The roles settled by their names: "Human"/"You"/"Me" to a person, and
    one named for a head or its character to that head."""
    cast = {}
    for role in role_names:
        low = role.lower()
        if low in HUMAN_ROLES:
            cast[role] = HUMAN
            continue
        same = next((n for n, c in heads if low in (n.lower(), (c or "").lower())), None) \
            or next((n for n, c in heads if _words(role) & (_words(n) | _words(c or ""))), None)
        if same:
            cast[role] = same
    return cast


def auto_cast(lines: list[Line], heads: list[tuple[str, str]], picks: dict | None = None) -> dict[str, str]:
    """{role: head name or HUMAN} for every role. `heads`: (name, character)
    of each head in the room; `picks`: the model's {role: head} (pipeline.
    cast_script), used where it names a real head and a role isn't settled by
    its name."""
    names = [n for n, _ in heads]
    all_roles = roles(lines)
    cast = named_cast([r.name for r in all_roles], heads)
    if not names:
        return {r.name: HUMAN for r in all_roles}
    for role, head in (picks or {}).items():
        role = next((r.name for r in all_roles if r.name.lower() == str(role).strip().lower()), None)
        head = next((n for n in names if n.lower() == str(head).strip().lower()), None)
        if role and head and role not in cast:
            cast[role] = head
    # The rest, biggest part first: to the head that clashes least (doesn't
    # trade lines with a role it already plays), then is least busy, then
    # hasn't a part yet.
    pairs = _exchanges(lines)
    load = {n: sum(r.words for r in all_roles if cast.get(r.name) == n) for n in names}
    for r in sorted(all_roles, key=lambda r: -r.words):
        if r.name in cast:
            continue
        def cost(n):
            clash = sum(pairs.get(frozenset((r.name, other)), 0) for other, h in cast.items() if h == n)
            return clash, load[n], names.index(n)
        head = min(names, key=cost)
        cast[r.name] = head
        load[head] += r.words
    return cast


def check_cast(lines: list[Line], cast: dict, heads: list[str]) -> dict[str, str]:
    """A cast from the page, checked: each role to a head in the room or
    HUMAN. Roles left out (or given to a head that's gone) are filled by
    auto_cast. ValueError if a role is cast to someone unknown."""
    role_names = {r.name for r in roles(lines)}
    out = {}
    for role, who in (cast or {}).items():
        if role not in role_names or not who:
            continue
        who = str(who)
        if who.lower() == HUMAN:
            out[role] = HUMAN
        elif who in heads:
            out[role] = who
        else:
            raise ValueError(f"{role} is cast to {who}, who isn't in the room")
    return out


def covers(expected: str, heard: str) -> bool:
    """Has a person said (enough of) the line `expected`? Half its words, or
    its last few; a short line, anything at all."""
    want = re.findall(r"[a-z0-9']+", expected.lower())
    got = re.findall(r"[a-z0-9']+", heard.lower())
    if len(want) < 6:
        return bool(set(got) & set(want)) or len(got) >= len(want)
    if len(got) >= len(want) * HUMAN_SHARE:
        return True
    tail = want[-3:]
    return any(got[i:i + 3] == tail for i in range(len(got)))


class Show:
    """One script being acted out. `pos` is the next line not yet said."""

    def __init__(self, lines: list[Line], cast: dict[str, str], title: str = "", log_file: Path | None = None):
        self.lines = lines
        self.cast = cast
        self.title = title or "A script"
        self.pos = 0
        self.partial = ""            # what a person has said so far of the human line at pos
        self.partial_at = 0.0
        self.over = False
        self.started = time.strftime("%Y-%m-%d %H:%M:%S")
        self.log_file = log_file

    def current(self) -> Line | None:
        return self.lines[self.pos] if self.pos < len(self.lines) else None

    def player(self, line: Line) -> str:
        return self.cast.get(line.role, HUMAN)

    def is_human(self, line: Line | None) -> bool:
        return bool(line) and self.player(line) == HUMAN

    def said(self, index: int, text: str, who: str):
        """Line `index` has been said (by a head, or a person): on to the next."""
        if index != self.pos:
            return
        line = self.lines[index]
        self._log({"line": index + 1, "role": line.role, "who": who, "script": line.text,
                   **({"heard": text} if who == HUMAN else {})})
        self.pos = index + 1
        self.partial, self.partial_at = "", 0.0

    def heard(self, text: str) -> bool:
        """A person said `text` while it's a human line's turn: True once the
        line's been said (with what they said before, if they said it in bits)."""
        line = self.current()
        if not self.is_human(line):
            return False
        self.partial = f"{self.partial} {text}".strip()
        self.partial_at = time.monotonic()
        if covers(line.text, self.partial):
            self.said(self.pos, self.partial, HUMAN)
            return True
        return False

    def skip(self) -> bool:
        """From the page: the human line is said (or skip it)."""
        line = self.current()
        if not line:
            return False
        self.said(self.pos, self.partial or "(skipped)", HUMAN if self.is_human(line) else "skipped")
        return True

    def _log(self, row: dict):
        if not self.log_file:
            return
        try:
            with self.log_file.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"show": self.started, "title": self.title, "t": round(time.time(), 1), **row})
                        + "\n")
        except OSError as e:
            log.warning("couldn't write %s: %s", self.log_file.name, e)

    def status(self) -> dict:
        line = self.current()
        cue = {"role": line.role, "text": line.text, "heard": self.partial} if self.is_human(line) else None
        return {"title": self.title, "line_no": min(self.pos + 1, len(self.lines)), "lines": len(self.lines),
                "cast": self.cast, "cue": cue, "over": self.over,
                "next": [{"role": ln.role, "who": self.player(ln), "text": ln.text}
                         for ln in self.lines[self.pos:self.pos + 3]]}
