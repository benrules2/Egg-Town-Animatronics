"""Interview mode: one head hosts and always drives; the others are guests who
speak only when the host calls on them. It replaces free-running banter for a
show, which drifted.

The show follows a rundown (beats in order, each with a budget of host turns).
On each host turn the host's model picks one move and who speaks next, as
{"move", "next_speaker", "line"}; after every guest line control returns to
the host. Guests have cards (premise, what they're promoting, a hidden reveal
they give up only once the host has pressed them twice).

Configured in interview.json beside settings.json (interview.example.json
shows the shape). Every turn is logged, with its beat and move, to the server
log and to interview-log.jsonl, so what works can be tuned.

This module is just the show's state: Room (room.py) runs the turns.
"""

import json
import logging
import re
import time
from pathlib import Path

log = logging.getLogger("robo-stub")

# The host's moves: the host prompt picks exactly one per turn.
MOVES = {
    "skeptical_repeat": "repeat the guest's weird detail back to them, doubtful",
    "literal_followup": "ask a follow-up that takes their claim completely literally",
    "word_correction": "correct a word or phrase the guest misused",
    "callback": "bring back an earlier joke from this conversation",
    "steamroll": "cut them off and move the show on to the next beat",
}
# Moves that press a guest on their story: two of these at the same guest and
# they give up their hidden reveal.
PRESSING = {"skeptical_repeat", "literal_followup"}
PRESSES_TO_REVEAL = 2
VISITOR = "visitor"

# Passive listening: a small sound the host makes while a guest is still
# talking, picked with the host's next move. Pre-rendered in the host's voice
# (Room.prepare_fillers). OmniVoice's own tags for the laugh and the "mm": a
# spelled-out "Mm-hm." or "Huh." came out as "ha ha".
REACTIONS = {
    "laugh": ["[laughter]", "Ha! [laughter]", "Ha ha ha."],
    "mm": ["[confirmation-en]"],
    "yeah": ["Yeah.", "Yeah, yeah."],
    "ok": ["Okay.", "Oh, okay."],
    "oh": ["[surprise-oh]"],
}
# Said over the end of the line (the punchline, the reveal) rather than at a
# break in the middle of it.
REACT_AT_END = {"laugh", "oh"}
# How often a listener's pick (the small model's, for heads other than the
# host) is kept: it picked an "mm" or "yeah" for nearly every line, which is
# noise; a laugh or an "oh" it saves for the lines that earn one.
REACTION_KEEP = {"laugh": 0.9, "oh": 0.8, "mm": 0.4, "yeah": 0.4, "ok": 0.4}
ALL_REACTIONS = [p for phrases in REACTIONS.values() for p in phrases]
_REACTION_NAMES = {"mm-hm": "mm", "mhm": "mm", "hmm": "mm", "mmm": "mm", "okay": "ok", "laughter": "laugh",
                   "laughs": "laugh", "ha": "laugh", "wow": "oh"}


def reaction_kind(said) -> str:
    """A model's name for a reaction as a key of REACTIONS; "" for none (or junk)."""
    kind = str(said or "").strip().lower().strip(".!")
    kind = _REACTION_NAMES.get(kind, kind)
    return kind if kind in REACTIONS else ""

DEFAULT_RUNDOWN = [
    {"beat": "intro", "turns": 1, "goal": "Open the show and introduce {guest1}."},
    {"beat": "guest1_promo", "turns": 2, "guest": 1,
     "goal": "Get {guest1} talking about what they're promoting."},
    {"beat": "guest1_dig", "turns": 4, "guest": 1,
     "goal": "Dig into {guest1}'s weirdest detail. Don't let it go: they're hiding something."},
    {"beat": "guest2_intro", "turns": 1, "guest": 2, "goal": "Bring in {guest2}."},
    {"beat": "guest2_premise", "turns": 3, "guest": 2,
     "goal": "Get {guest2}'s premise out of them, and press on the strangest part."},
    {"beat": "bit", "turns": 3, "goal": "Run a quick bit or game with both guests."},
    {"beat": "plugs", "turns": 2, "goal": "Let each guest plug what they're promoting, once."},
    {"beat": "sign_off", "turns": 1, "goal": "Thank the guests and sign off the show."},
]
# Demo mode: one exchange with the visitor in front of the heads (by mic),
# then a robot guest reacts to it.
DEMO_RUNDOWN = [
    {"beat": "intro", "turns": 1, "goal": "Open the show in one breath."},
    {"beat": "visitor", "turns": 1, "visitor": True,
     "goal": "Turn to the visitor in front of you and ask their name and what they do for a living."},
    {"beat": "react", "turns": 1, "guest": 1,
     "goal": "Pick on one detail of the visitor's answer and turn to {guest1} to react to it."},
    {"beat": "sign_off", "turns": 1, "goal": "Thank the visitor and sign off."},
]

DEFAULTS = {
    "host": {"character": "", "name": "", "voice": "", "max_sentences": 3, "max_words": 35},
    "guests": [],
    "guest_max_sentences": 2,
    "guest_max_words": 25,
    "visitor_wait_s": 20,
    "reactions": True,
    "demo": False,
    "rundown": DEFAULT_RUNDOWN,
    "demo_rundown": DEMO_RUNDOWN,
}


def load(path: Path) -> dict:
    """interview.json, with defaults for anything left out."""
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} should hold a JSON object")
    config = {**DEFAULTS, **data, "host": {**DEFAULTS["host"], **(data.get("host") or {})}}
    for key in ("rundown", "demo_rundown"):
        beats = config[key]
        if not isinstance(beats, list) or not beats or not all(
                isinstance(b, dict) and b.get("beat") and b.get("goal") for b in beats):
            raise ValueError(f'{path.name}: "{key}" should be a list of {{"beat", "goal", "turns"}}')
    return config


def sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?…])\s+", text.strip()) if s]


def trim(text: str, max_sentences: int, max_words: int = 0) -> str:
    """At most `max_sentences` sentences, dropping whole sentences from the end
    while it's over `max_words` (never the first): a short line is timing."""
    kept = sentences(text)[:max_sentences]
    while max_words and len(kept) > 1 and len(" ".join(kept).split()) > max_words:
        kept.pop()
    return " ".join(kept)


def _words(name: str) -> set[str]:
    return {w for w in re.findall(r"[a-z']+", name.lower()) if len(w) > 2}


class Interview:
    """One show's state. `host` and `guests` are the heads' names in the room;
    cards come from the config, matched by character or by name."""

    def __init__(self, config: dict, host: str, guests: list[tuple[str, str]], demo: bool = False,
                 log_file: Path | None = None):
        """`guests`: (head name, character) for each guest head, in order."""
        self.config = config
        self.host = config["host"].get("name") or host
        self.host_head = host
        self.demo = demo
        self.rundown = [dict(b) for b in config["demo_rundown" if demo else "rundown"]]
        cards = config.get("guests") or []
        self.guests: list[dict] = []
        for i, (name, character) in enumerate(guests):
            card = next((c for c in cards if c.get("character") == character), None) \
                or next((c for c in cards if c.get("name") and _words(c["name"]) & _words(name)), None) \
                or (cards[i] if i < len(cards) and not cards[i].get("character") else {})
            self.guests.append({"head": name, "name": card.get("name") or name,
                                "premise": card.get("premise", ""), "promoting": card.get("promoting", ""),
                                "hidden_reveal": card.get("hidden_reveal", ""),
                                "presses": 0, "revealed": False})
        self.beat_index = 0
        self.used = 0              # host turns spent in this beat
        self.turns = 0             # host turns in the show
        self.moves: list[str] = []
        self.asked: list[str] = []  # guests' names, as they spoke (latest last)
        self.crosstalk = False     # the host invited the next guest to talk to the other guest
        self.asked_in = ""         # the beat of the host's latest turn (a guest's answer belongs to it)
        self.reacting_to = ""      # the guest whose line the host may react to, while it plays
        self.over = False
        self.waiting_since = 0.0   # asked the visitor something; when
        self.show = time.strftime("%Y-%m-%d %H:%M:%S")
        self.log_file = log_file

    # --- Where the show is ---

    @property
    def beat(self) -> dict:
        return self.rundown[min(self.beat_index, len(self.rundown) - 1)]

    def last_beat(self) -> bool:
        return self.beat_index >= len(self.rundown) - 1

    def left(self) -> int:
        return max(1, int(self.beat.get("turns", 1)) - self.used)

    def _fill(self, text: str) -> str:
        for i in range(len(self.rundown)):
            name = self.guests[i]["name"] if i < len(self.guests) else "the guest"
            text = text.replace(f"{{guest{i + 1}}}", name)
        return text.replace("{host}", self.host)

    def focus(self) -> dict | None:
        """The guest this beat is about, if it's about one."""
        n = self.beat.get("guest")
        return self.guests[n - 1] if isinstance(n, int) and 0 < n <= len(self.guests) else None

    def skip_to_end(self):
        """"Cut"/End from the page: the next host turn signs off."""
        self.beat_index, self.used = len(self.rundown) - 1, 0

    def guest(self, name: str | None) -> dict | None:
        """The guest `name` means: their show name or head name, or part of it."""
        if not name:
            return None
        said = _words(name)
        return next((g for g in self.guests if said & (_words(g["name"]) | _words(g["head"]))), None)

    # --- The host ---

    def host_note(self, heard: str = "", already: str = "", silent: bool = False) -> str:
        """The private note for the host's next line, asking for its JSON.
        `heard`: what a person (the visitor) just said to the host; `silent`:
        the visitor was asked something and didn't answer."""
        beat, last = self.beat, self.last_beat()
        left = self.left()
        lines = [f"[Private note: you are {self.host}, hosting a live interview show. You drive it: guests "
                 f"speak only when you call on them, and after each guest it's your turn again.",
                 f'Beat {self.beat_index + 1} of {len(self.rundown)} ("{beat["beat"]}"): '
                 f"{self._fill(beat['goal'])}",
                 "This is the last beat: sign off now." if last else
                 f"Your turns left in this beat: {left}" + (" (this is the last)" if left == 1 else "") + ".",
                 "Guests:"]
        for g in self.guests:
            secret = (" They've given up their secret; you can call back to it." if g["revealed"] else
                      " They're hiding something: press them on their odd details to get it out." if g["hidden_reveal"]
                      else "")
            lines.append(f"- {g['name']}: {g['premise'] or 'no premise given; find one'}"
                         + (f" Promoting: {g['promoting']}." if g["promoting"] else "") + secret)
        lines.append("React only to what was actually said: never make up a guest's answer or what they did.")
        lines.append("Pick exactly one move:")
        lines += [f"- {m}: {d}" for m, d in MOVES.items()]
        if self.moves:
            lines.append(f"Your recent moves: {', '.join(self.moves[-4:])}. Vary them.")
        react = self.reacting_to and self.config.get("reactions", True)
        if react:
            lines.append(f"{self.reacting_to} is still finishing that line out loud. \"reaction\" is the small "
                         f"sound you make while you listen: laugh (only if it's actually funny), mm, yeah, ok, "
                         f"oh (surprised), or none. Don't overdo it: none is often right.")
        if heard:
            lines.append(f'The visitor (a real person in the room) just said to you: "{heard}"')
        elif silent:
            lines.append("The visitor didn't answer you. Make a quick joke of it and carry on with the show.")
        if already:
            lines.append(f'You\'ve already said "{already}" out loud: carry on from it without repeating it.')
        if last:
            to = '"none"'
        elif beat.get("visitor") and not heard:
            to = '"visitor" (the real person in front of you)'
            lines.append(f"Your line is said TO the visitor and must do this: {self._fill(beat['goal'])}")
        else:
            to = "one guest's name"
        host = self.config["host"]
        n, words = host.get("max_sentences", 3), host.get("max_words", 35)
        lines.append(f'Reply with JSON only: {{"move": "<one move>", "next_speaker": {to}, "line": "what you say '
                     f'out loud: up to {n} short sentences and {words} words in all, said to next_speaker", '
                     f'"crosstalk": false' + (', "reaction": "none"' if react else "") + "}. "
                     f"Set crosstalk true only if you're explicitly inviting that guest to talk to the other guest. "
                     f"No stage directions, no name labels.]")
        return "\n".join(lines)

    def apply_host(self, reply: dict) -> dict:
        """The host's JSON, checked and put into the show. Returns
        {"move", "next" (a guest dict, VISITOR or None), "line", "crosstalk"};
        the line is "" if there was nothing usable to say."""
        beat = self.beat
        move = str(reply.get("move") or "").strip().lower().replace(" ", "_").replace("-", "_")
        if move not in MOVES:
            log.info("interview: the host's move %r isn't one; taking it as literal_followup", move)
            move = "literal_followup"
        host = self.config["host"]
        line = trim(str(reply.get("line") or ""), host.get("max_sentences", 3), host.get("max_words", 35))
        line = re.sub(rf"^\W*{re.escape(self.host)}\s*:\s*", "", line).strip(' "')
        wanted = str(reply.get("next_speaker") or "").strip()
        last = self.last_beat()
        if last:
            nxt = None
        elif beat.get("visitor") and not self.waiting_since:
            nxt = VISITOR
        else:
            # Never "none" or a made-up name before the end: the beat's guest,
            # else whoever's been asked least lately.
            nxt = self.guest(wanted) or self.focus() or self._quietest()
        self.crosstalk = bool(reply.get("crosstalk")) and isinstance(nxt, dict) and len(self.guests) > 1
        if isinstance(nxt, dict) and move in PRESSING:
            nxt["presses"] += 1
        if nxt == VISITOR:
            self.waiting_since = time.monotonic()
        reaction = reaction_kind(reply.get("reaction"))
        if not (self.reacting_to and self.config.get("reactions", True)):
            reaction = ""
        self.reacting_to = ""
        self.moves.append(move)
        self.asked_in = beat["beat"]
        self.turns += 1
        self.used += 1
        record = {"beat": beat["beat"], "beat_no": self.beat_index + 1, "beat_turn": self.used,
                  "beat_turns": int(beat.get("turns", 1)), "move": move,
                  "next": nxt["name"] if isinstance(nxt, dict) else nxt, "crosstalk": self.crosstalk,
                  "reaction": reaction}
        log.info("interview: beat %s (%d/%d), host turn %d/%d, move %s -> %s%s%s", beat["beat"], self.beat_index + 1,
                 len(self.rundown), self.used, record["beat_turns"], move, record["next"] or "(end)",
                 ", crosstalk" if self.crosstalk else "", f", reacting: {reaction}" if reaction else "")
        self._log({"who": self.host, **record, "line": line})
        if last:
            self.over = True
        elif move == "steamroll" or self.used >= int(beat.get("turns", 1)):
            self.beat_index += 1
            self.used = 0
        return {"move": move, "next": nxt, "line": line, "crosstalk": self.crosstalk, "reaction": reaction}

    def _quietest(self) -> dict | None:
        """The guest who spoke least recently (or not yet)."""
        recent = self.asked[::-1]
        return min(self.guests, key=lambda g: -recent.index(g["name"]) if g["name"] in recent else -99,
                   default=None)

    def heard_visitor(self):
        self.waiting_since = 0.0

    # --- The guests ---

    def guest_note(self, g: dict) -> str:
        """The private note for a guest's line."""
        others = [o["name"] for o in self.guests if o is not g]
        n, words = self.config.get("guest_max_sentences", 2), self.config.get("guest_max_words", 25)
        parts = [f"[Private note: you are {g['name']}, a guest on {self.host}'s interview show. {self.host} just "
                 f"spoke to you. Answer {self.host}, in character, in {'one' if n == 1 else f'one or {n}'} short "
                 f"sentence{'s' if n > 1 else ''}, {words} words at most."]
        if g["premise"]:
            parts.append(f"Who you are on the show: {g['premise']}")
        if g["promoting"]:
            parts.append(f"You're here to promote {g['promoting']}; plug it when it fits.")
        if g["hidden_reveal"]:
            if g["revealed"]:
                parts.append(f"You've already let out your secret ({g['hidden_reveal']}); you can stand by it.")
            elif g["presses"] >= PRESSES_TO_REVEAL:
                parts.append(f"{self.host} has pressed you enough. This line MUST give up your secret, plainly, "
                             f"as the payoff (as if it slipped out): {g['hidden_reveal']}")
                g["revealed"] = True
            else:
                parts.append(f"You have a secret you're NOT ready to tell, so dodge or cover if it comes near: "
                             f"{g['hidden_reveal']}")
        if self.crosstalk and others:
            parts.append(f"{self.host} invited you to talk to {' and '.join(others)}: say it to them directly.")
        elif others:
            parts.append(f"Talk only to {self.host}, not to {' or '.join(others)}.")
        parts.append("Don't ask questions back unless it's in character, and never wrap up or move the show on.]")
        return " ".join(parts)

    def guest_said(self, g: dict, line: str):
        """`line` is final (it may still be playing): the host's next turn may react to it."""
        self.asked = [*self.asked, g["name"]][-6:]
        self.reacting_to = g["name"]
        self._log({"who": g["name"], "beat": self.asked_in or self.beat["beat"], "presses": g["presses"],
                   "revealed": g["revealed"], "line": line})

    def _log(self, row: dict):
        if not self.log_file:
            return
        try:
            with self.log_file.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"show": self.show, "demo": self.demo, "t": round(time.time(), 1), **row}) + "\n")
        except OSError as e:
            log.warning("couldn't write %s: %s", self.log_file.name, e)

    def status(self) -> dict:
        return {"host": self.host, "guests": [g["name"] for g in self.guests], "demo": self.demo,
                "beat": self.beat["beat"], "beat_no": min(self.beat_index + 1, len(self.rundown)),
                "beats": len(self.rundown), "left": self.left(), "moves": self.moves[-6:],
                "waiting_for_visitor": bool(self.waiting_since), "over": self.over}
