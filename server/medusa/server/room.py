"""--ai mode with any number of heads in one room.

Only one head speaks at a time, and while it does every mic is ignored, so the
heads never hear each other (or themselves) as speech. What a head says goes to
the others as text ("Ivy: ..."), so nothing needs transcribing. With
conversation mode on, the heads answer each other after someone speaks, up to
`max_lines` lines before they wait for a person again. A person can cut in
during the short gap between lines.
"""

import array
import asyncio
import collections
import hashlib
import itertools
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import math
import os
import random
import re
import threading
import time
import types
from pathlib import Path

from websockets.asyncio.server import ServerConnection
from websockets.exceptions import ConnectionClosed

import animation
import characters
import interview
import script as scripts
import relay
import singing
import songbook

log = logging.getLogger("robo-stub")

# Pre-rendered lines (fillers and the like) are kept here between restarts:
# rendering them takes the GPU a minute or more per voice, and until then that
# voice's replies start with nothing ready to say. Unused for this long, a
# line is deleted (voices and settings change).
LINE_CACHE = Path(__file__).parent / "cache" / "lines"
LINE_CACHE_DAYS = 30

# Rooms echo: keep mics deaf this long after a head stops talking.
ECHO_TAIL_S = 0.5
# Calibrate room: listen this long, then speech has to start this much louder
# than the loudest of the room's own noise (its 95th percentile), up to a cap
# so a burst of noise while it listened can't leave a head deaf.
ROOM_LISTEN_S = 5.0
# Another mic takes the person when it hears them this much more clearly.
BETTER_MIC = 1.3
SAME_SPEECH_S = 1.5
# Another assistant in the room (Settings "yield_to"): after its wake word,
# whatever's heard within ASSISTANT_REPLY_S is taken for its answer, and each
# piece of the answer keeps the heads quiet ASSISTANT_GAP_S longer. Naming a
# head cuts through.
ASSISTANT_REPLY_S = 6.0
ASSISTANT_GAP_S = 4.0
ROOM_MARGIN = 1.4
ROOM_MAX_LEVEL = 1200
# Pause between heads' lines; a person who starts talking here takes over.
GAP_S = 1.2
# Someone speaking this soon after a head asked them something, without
# naming anyone, is answering that head, whichever mic heard them.
REPLY_WINDOW_S = 25
# After a person speaks, at most this many other heads add to the answer
# before the floor goes back to them (none if they asked a head by name).
PERSON_FOLLOW_UPS = 1
# The heads were carrying on between themselves this recently: a person's
# nudge of a few words ("Mr. Pumpkin.", "Go on.") puts them back to it. Taken
# as ordinary chat, "Mr. Pumpkin." after Theo's interview question got "That's
# me!" and the floor straight back.
NUDGE_WINDOW_S = 90
NUDGE_WORDS = 3
# A person is only answered when they name a head or look to be talking to the
# heads (pipeline.addressed), not when they chat among themselves. If a head
# spoke this recently, that check is shown the conversation so far: once a
# head spoke, every line was answered for this long, and each answer started
# it over, so a family building Lego at the table got a remark on all of it.
ENGAGED_S = 120
# Except a line of at most this many words, said then: answered without the
# check. What's said to the heads is short ("What am I holding up?", "No, it's
# not sheet music."), and the check, even thinking 1.6s, ignored those; the
# chatter it was for runs long, several people at once in one transcript.
# Raised (12 -> 20, ENGAGED_S 60 -> 120) on the porch, Oct 31: chiming in
# more is fine there.
REPLY_WORDS = 20
# An everyday line is cut off after this many sentences (the filler first
# counts as one); a looked-up answer isn't.
MAX_SENTENCES = 3
# After Cohere says we're over the per-minute limit, don't send it anything for
# this long; retrying straight away just keeps us over it.
RATE_LIMIT_BACKOFF_S = 30
# While a head talks, the other heads' mics listen for "stop please": the last
# EAR_S of audio is checked every EAR_EVERY_S if any of it is loud.
EAR_S = 2.5
EAR_EVERY_S = 0.75
EAR_LOUD = 120  # RMS, as the endpointer's minimum speech level
# How long to wait, in the gap between heads' lines, to find out whether a
# person who started talking said something real (or just "yeah").
CUT_IN_WAIT_S = 8

# Volume by voice ("louder", "volume 7"): 1-10 in steps of this many dB, the
# voices as they are at VOLUME_AS_IS (so 10 is +6 dB, 1 is -21, inside the
# Settings page's -24..6).
VOLUME_STEP_DB = 3
VOLUME_AS_IS = 8
NUMBER_WORDS = "zero one two three four five six seven eight nine ten".split()
VOLUME_LINES = ["How's this?", "Is this better?", "How about now?", "Like this?"]

# The secret phrase (pipeline.UNISON_CALL) has every head say the answer
# together, every time. Now and then a line of their own banter is said
# together too, for emphasis: this chance per line (never two in a row).
UNISON_CHANCE = 0.06

# A request for every head ("all of you introduce yourselves"): each answers
# in turn, past the judge and max_lines, before the usual rules take over.
TO_ALL = re.compile(r"\b(?:all|each|every one|both)(?: (?:two|three|four))? of you\b|\byou (?:all|guys|two|three|four)\b"
                    r"|\b(?:y'?all|everyone|everybody|yourselves|one by one|in turn)\b", re.I)
UNISON_NOTE = ("[Private note: every head in the room will say your reply together, in unison, as one "
               "chorus. If the person asked for something (a poem, a song, a speech), say exactly that, "
               "its best few lines, at most six; otherwise one or two short, punchy sentences, spoken as "
               "\"we\", fun and a little dramatic. Plain words only: no asterisks or italics (anything "
               "in asterisks is cut as a stage direction), no title, names, labels or comments.]")
# Hive mind: when the next clip starts relative to the end of the one before
# (negative: a touch early, over the 20ms of quiet each clip keeps at its
# ends, so the words run on), and how long a head rests after a clip before
# its next (its speaker drains the last of the clip in the meantime).
HIVE_GAP_S = -0.06
HIVE_REST_S = 0.25
# With no one talking for this long, the heads close their eyes and stop
# blinking; they open them when one of them next speaks.
SLEEP_AFTER_S = 30
# Voice quality steps for the hive mind (the page's setting is for everything
# else): each clip renders ~3x faster, so it starts sooner, and rougher suits it.
HIVE_STEPS = 8
# A recited poem is voiced this many lines at a time.
RECITE_LINES = 4
# Said by the head that was asked, straight away, when a person asks for
# everyone together or a story: either takes a while to make (a chorus is a
# render per voice; a story has to be ready before it starts, see relay.py).
# Pre-rendered in each head's voice, with the fillers.
ACK_LINE = "Sure, hold on a moment and we'll get to it."
# Queued in a Turn's audio as a tool starts: thinking eyes till the next audio.
THINKING = (b"", "")
# Said the moment a head decides to search the web mid-reply (pre-rendered with
# the fillers), so the search isn't dead air.
LOOKUP_LINES = ["Hang on, let me look that up.", "Ooh, one sec, I'll check.", "Good question. Let me look.",
                "Hold that thought, I'm looking it up."]
# In a head's system prompt while web search is on (the tool itself is only
# offered on everyday replies). As a note in the conversation, heads kept
# bringing it up: "if you ever need sports scores, just ask!"
SEARCH_HINT = ("\n\nWhen you have the web_search tool: if someone asks about anything current or that you don't "
               "know for sure (sports results, news, weather, prices, recent releases), search instead of guessing "
               "or saying you'd have to check. Otherwise just answer, and never offer to look things up.")
LOOKUP_NOTE = ('You already told them "{line}" out loud. Now answer from these results in two or three short '
               "spoken sentences, in character, with just what they asked: no reading out sources, no saying "
               "you'll look it up again. Numbers and units as words (sixteen degrees, not 16°C). Today is {today}.")
# The same for running Python on an everyday reply: said before the sandbox
# runs, so there's no dead air while it does.
COMPUTE_LINES = ["Hang on, napkin math.", "One sec, let me crunch that.", "Ooh, hold on, I'm computing.",
                 "Let me run the numbers.", "Give me a second, I'll work it out."]
COMPUTE_HINT = ("\n\nWhen you have the run_python tool: if answering takes anything exact (arithmetic, counting "
                "letters or words, dates and weekdays, unit conversions, puzzles), run it instead of guessing. If "
                "someone asks you to write a program or some code, write it and run it with run_python, then say "
                "what it does and what it printed: everything you say is spoken aloud, so never read code out. "
                "Otherwise just answer, and never mention the tool.")
CODE_NOTE = ("[Private note: they asked for a program. Write it and call run_python with it now, before "
             "saying anything else; don't describe it or say you'll run it.]")
LOG_LINES = ["Hang on, let me check my logs.", "One sec, I'll look at the server log.",
             "Ooh, let me see what the logs say."]
LOG_HINT = ("\n\nWhen you have the read_server_log tool: if someone asks what's been happening with you or the "
            "other heads, why something didn't work, or what was said earlier, read the log instead of guessing.")
LOG_NOTE = ('You already told them "{line}" out loud. Now answer from the log in one to three short spoken '
            "sentences, in character, with just what they asked: never read out log lines, timestamps or IDs.")
COMPUTE_NOTE = ('You already told them "{line}" out loud. Now give what it worked out in one to three short '
                "spoken sentences, in character: never read out code, symbols or long numbers digit by digit. "
                "Numbers as words, rounded the way people say them.")
# After the heads say something together they blink together for this long,
# this often, then drift apart again.
SYNC_BLINKS_S = 20
SYNC_BLINK_EVERY_S = (3.0, 6.0)

# Deep thinking: the lead hands out jobs, thinks hard (pipeline.DEEP_MODEL),
# and the others mutter its reasoning while it does; then it answers.
# A muttered line marked "over" starts this far through the line before it.
DEEP_OVER = (0.35, 0.7)
# The pause before a muttered line that isn't over the last one, and before
# the answer, once everyone has gone quiet.
DEEP_PAUSE_S = (0.1, 0.7)
DEEP_ANSWER_PAUSE_S = 0.6
DEEP_NOTE = ("[Private note: you've thought hard about this while the other heads researched parts of it "
             "for you. Report back the answer in two to four short spoken sentences, still in character. "
             "Stick to the question: no plugs for the company this time. Plain words only.]")
# What the helpers say straight after the handoff, before they have anything
# to mutter (pre-rendered in each voice with the fillers): thinking, tool
# calls and the muttering's own call can leave several seconds otherwise.
HELPER_ACKS = ["On it.", "Ugh, fine.", "Ooh, okay.", "Yep, yep, yep.", "Leave it to me.", "Hmm. Okay.",
               "Way ahead of you.", "Why is it always me?", "Ooh, I love this one.", "Alright, alright."]
# Left to itself it counted letters in its head rather than check.
DEEP_TOOLS_NOTE = " [Anything exact (counts, dates, sums, word puzzles): check it with run_python first.]"
DEEP_SEARCH_NOTE = (" [Today is {today}. Anything current or that you aren't sure of (news, recent events, "
                    "people, prices): look it up with web_search first, and report what it found, not a guess.]")

UNISON_EMPHASIS_NOTE = ("[Private note for your next line: every head in the room will say it together, in "
                        "unison, for emphasis. One short, punchy sentence that caps what {last} just said, "
                        "spoken as \"we\". No names or labels.]")

# The private note for each line of a heads-only conversation, so they don't
# just agree with each other. One note leaving the choice to the head: a random
# move each line ("Disagree with Alex", "Change the subject") ignored what was
# just said, and read as forced.
# A person asked the heads to carry on between themselves (pipeline.hands_over).
HANDED_OVER_NOTE = ("Carry on with what the person asked you all to do, picking up from what {last} just "
                    "said: ask, answer or react, in your own way. Keep it going; don't wrap it up.")
NUDGE_NOTE = ("[Private note for your next line: the person is nudging you all to carry on with what they "
              "asked you to do. Pick up where it left off: if you were just asked something, answer it now.]")
BANTER_NOTE = ("React to what {last} actually said. Don't just agree: push back if you see it "
               "differently, ask someone a pointed question, make a joke, or add something specific "
               "nobody has mentioned. Pick whatever fits the moment.")


# Listening reactions (Room._react): a laugh starts this long before the end of
# the line it's for (its last piece ends in silence); an "mm" this long after a
# sentence break, if the break is at least REACT_LEAD_S away; after the line, a
# laugh may still go in the gap before the next line, up to REACT_GAP_S in.
REACT_END_S = 0.4
REACT_AFTER_BREAK_S = 0.15
REACT_LEAD_S = 0.2
REACT_GAP_S = 0.5
# At most this many listeners react to one line, this far apart.
MAX_REACTIONS = 2
REACT_APART_S = 0.6

# Script mode (script.py): the pause between two heads' lines, mics off (a
# play's lines follow each other closer than a conversation's).
SCRIPT_GAP_S = 0.35

# Scenes: lines per beat of the outline before moving on (the beat's lead, then
# someone answering), and the private notes for the "places" and curtain lines.
LINES_PER_BEAT = 2
# Said (not generated) while a scene is being cast: a generated line answered
# the request before the cast existed ("I'm Max" while he was being cast as
# "Jordan").
# Said straight away when a person says something, while the real answer is
# made, which then carries on from it; pre-rendered in each head's voice. One
# that fits what they said (filler_kind), with how often one is said: a hello
# or a thanks always gets an "Oh, hey!", an everyday remark often goes without.
FILLERS = {
    "greeting": (1.0, ["Oh, hey!", "Hey there!", "Oh, hi!"]),
    "thanks": (1.0, ["Aw, anytime.", "Oh, you're welcome!"]),
    "me": (1.0, ["Me? Hmm.", "Oh, me? Okay."]),
    "request": (0.8, ["Sure thing!", "Ooh, okay, sure.", "You got it."]),
    "question": (0.8, ["Hmm, good question.", "Sure, let me think about that.", "Oh, good one.",
                       "Hmm, let me think.", "Ooh, okay."]),
    "statement": (0.7, ["Huh, interesting.", "Yeah, I hear you.", "Oh, really?", "Right, so.", "Ooh, okay."]),
}
ALL_FILLERS = list(dict.fromkeys(p for _, lines in FILLERS.values() for p in lines))
GREETING = re.compile(r"^(?:hi|hello|hey|hiya|howdy|yo|good (?:morning|afternoon|evening))\b", re.I)
THANKS = re.compile(r"\b(?:thanks|thank you|cheers|much appreciated)\b", re.I)
ASKED_ME = re.compile(r"\b(?:what do you think|what about you|how about you|your (?:take|turn|thoughts|opinion))\b", re.I)
REQUEST = re.compile(r"^(?:(?:can|could|would|will) you (?!believe\b)|please\b|tell\b|give\b|sing\b|say\b|show\b|"
                     r"make\b|write\b|describe\b|explain\b|let's\b|try\b|go on\b)", re.I)
QUESTION = re.compile(r"^(?:who|what|when|where|why|how|which|is|are|am|was|were|do|does|did|can|could|would|"
                      r"will|should|have|has|any)\b", re.I)

PLACES_LINES = ["Places, everyone!", "Ooh, let's do it. Places!", "Lights, camera, places, everyone!",
                "Oh, I love this. Places, please!", "Give us a second. Places!"]
CURTAIN_NOTE = ("[Private note for your next line: The scene is ending now. In one or two short lines, "
                "give it a fitting final moment in character, then break character and thank the audience.]")
# Said straight away when a person shows the heads something from the page,
# while it's read and written up for them (pipeline.describe_share).
SHARE_LINES = ["Ooh, let me see.", "Oh, what have we got here?", "Ooh, show me!", "Hang on, let me have a look."]
# The Home page's soundboard: every head says one together (Room.say). Their
# choruses are made ahead for the heads in the room (prepare_fillers), so a
# button plays in a moment instead of half a minute.
# Empty for now: one-off lines go in the box under it. (The Halloween set,
# "Trick or treat!" and the rest, came out on 2026-12-06.)
BOARD_LINES: list[str] = []
SHARE_FAILED = "Hmm. I can't make that out. Try showing us again?"
SHARE_NOTE = ("[Private note: you go first. Say what you honestly think of it, in character: specific, "
              "opinionated, funny if it fits. A sentence or two, then ask {other} what they make of it.]")


def strip_filler_echo(piece: str, filler: str) -> str:
    """The answer often repeats the filler it follows ("Huh, interesting. Huh,
    interesting. I'm..."; "Yeah, I hear you. I hear you."; "Right, so. So I'm"):
    drops leading words that repeat the start or end of `filler`."""
    norm = lambda w: re.sub(r"[^a-z']", "", w.lower())
    words, fw = piece.split(), [norm(w) for w in filler.split()]
    pw = [norm(w) for w in words]
    for k in range(min(len(fw), len(pw)), 0, -1):
        if pw[:k] in (fw[:k], fw[-k:]):
            rest = " ".join(words[k:]).lstrip(" ,.!?—-")
            return rest[:1].upper() + rest[1:] if rest else ""
    return piece


def filler_kind(text: str, names: list[str] = ()) -> str:
    """What `text` is, as far as a filler goes: a key of FILLERS."""
    # "Max, what's up?": what comes after a name it starts with.
    if names:
        text = re.sub(r"^\W*(?:" + "|".join(re.escape(n) for n in names) + r")\b\W*", "", text, flags=re.I)
    text = text.strip()
    words = len(text.split())
    if THANKS.search(text) and words <= 8:
        return "thanks"
    if GREETING.match(text) and words <= 6:
        return "greeting"
    if ASKED_ME.search(text):
        return "me"
    if REQUEST.match(text):
        return "request"
    if text.endswith("?") or QUESTION.match(text):
        return "question"
    return "statement"


def instructions_prompt(text: str) -> str:
    """The Home page's instructions for every head, as added to each prompt."""
    return (f"\n\nYour host's instructions for every head, for now (they come before your usual "
            f"habits; don't mention them):\n{text}") if text else ""


def volume_level(db: float) -> int:
    """A head's volume in dB (Settings.volume) as said aloud, 1-10 (VOLUME_STEP_DB)."""
    return max(1, min(10, round(db / VOLUME_STEP_DB) + VOLUME_AS_IS))


def volume_db(level: int) -> float:
    return (level - VOLUME_AS_IS) * VOLUME_STEP_DB


def sound_key(word: str) -> str:
    """A name as it sounds, roughly: its first letter and consonants, so
    speech-to-text's "Alix" or "Aleks" is still Alex, and "Maks" Max."""
    w = re.sub(r"[^a-z]", "", word.lower()).replace("ck", "k").replace("ph", "f")
    return (w[:1] + re.sub(r"(.)\1+", r"\1", re.sub(r"[aeiouyhw]", "", w[1:]))) if w else ""


def scene_note(scene: dict | None, me: str, beat: str) -> str:
    """The private note for a scene line. A beat is often about another
    character ("Jasper answers..."): without the reminder, heads spoke for them."""
    character = (scene or {}).get("roles", {}).get(me, {}).get("character", me)
    return (f"[Private note for your next line: {beat} You are {character}: say {character}'s line, "
            f"reacting to this moment; let the other characters speak for themselves.]")


# Each draft of the interview host's line takes another angle, so the judge
# (pipeline.pick_funniest) has a real choice: the same prompt three times gave
# near-copies.
DRAFT_ANGLES = ["",
                " For this line, go for the most specific, absurd detail you can.",
                " For this line, try a different move from the obvious one."]


def host_drafts(brain, note: str, n: int, is_rate_limit=lambda e: False) -> list[dict]:
    """`n` of the interview host's JSON replies to `note`, made at once (the
    first as usual, the rest hotter and each from another angle); the ones
    that came back with a line, in order. A rate limit is raised."""
    def one(i: int) -> dict | None:
        angle = DRAFT_ANGLES[i % len(DRAFT_ANGLES)] if n > 1 else ""
        note_i = note[:-1] + angle + "]" if angle and note.endswith("]") else note + angle
        try:
            reply = brain.json_reply(note_i, **({"temperature": 0.9} if i else {}))
        except Exception as e:
            if is_rate_limit(e):
                raise
            log.warning("interview: a draft of the host's line failed: %s", e)
            return None
        return reply if isinstance(reply, dict) and str(reply.get("line") or "").strip() else None
    if n == 1:
        reply = one(0)
        return [reply] if reply else []
    with ThreadPoolExecutor(n) as pool:
        return [r for r in pool.map(one, range(n)) if r]


def reaction_time(kind: str, durations: list[float], now: float) -> tuple[float | None, float]:
    """When, in seconds into a line made of pieces `durations` long, a
    listener's `kind` of reaction should start, given it's `now` seconds in:
    a laugh or an "oh" just after the last words (each piece ends in a little
    silence), an "mm" at the first sentence break still to come, else near the
    end. None if it's too late for it. Returns (when, now)."""
    ends = list(itertools.accumulate(durations))
    total = ends[-1] if ends else 0.0
    if kind in interview.REACT_AT_END:
        at = total - REACT_END_S
    else:
        breaks = [e for e in ends[:-1] if now + REACT_LEAD_S < e < total - 1.0]
        at = breaks[0] + REACT_AFTER_BREAK_S if breaks else total - REACT_END_S - 0.3
    at = max(at, now + 0.1)
    late = total + REACT_GAP_S if kind in interview.REACT_AT_END else total - 0.3
    return (at if at <= late else None), now


class Head:
    """One connected device."""

    def __init__(self, ws: ServerConnection, endpointer, brain):
        self.ws = ws
        self.device_id = ""
        self.peer = ""  # "lan <ip>" or "tunnel <ip>"
        self.since = time.time()
        self.mic_rate = 16000
        self.speaker_buffer_bytes: int | None = None
        self.endpointer = endpointer
        self.brain = brain
        self.played = asyncio.Event()  # set by the device's playback_done
        self.last_spoke = 0.0
        self.last_asked = False  # its last line asked something
        # What it's made of (hello's "body"; see animation.parse_body), and its
        # calibration as it reports it (animation.parse_calibration; None:
        # nothing to calibrate, or firmware too old).
        self.body = animation.LEGACY_BODY
        self.calibration: dict | None = None
        self.calibration_saved: asyncio.Future | None = None
        self.last_filler = ""
        self.email = ""  # a stage window's Cloudflare login (see Room.serve)
        # A bridge that's a call (Meet) gets a copy of every head's voice; a
        # stage window's mic, which plays the heads itself, doesn't.
        self.voice_copies = True
        # Listening for "stop please" while another head talks: recent frames
        # (with whether each was loud), and when to check next.
        self.ear: collections.deque = collections.deque(maxlen=int(EAR_S * 25))
        self.ear_next = 0.0
        self.ear_busy = False
        # The server moves this head's servos (its firmware offered "drive").
        self.drive = False
        self.next_blink = 0.0
        self.last_surprise = 0.0
        # LED eye poses (Room._pose): the held one, if any, when the last went,
        # and when to do something idle next.
        self.held = ""
        self.last_pose = 0.0
        self.next_idle = 0.0

    def noisy(self, part: str) -> bool:
        """Moving `part` makes a sound the mics would hear (a servo; not LEDs or
        a face drawn on a screen)."""
        return self.body["parts"].get(part, {}).get("noisy", False)

    def can(self, pose: str) -> bool:
        return pose in self.body["parts"].get("eyes", {}).get("poses", [])


class Turn:
    """One head's line, made on a worker thread: transcribe what a person said
    (if anything), pick who answers, stream the answer and voice it. Audio is
    queued as it's made but nothing is sent until play(), so a turn started
    early (on a pause, or while another head is still talking) can be dropped."""

    # Interview mode's (see __init__); here too for a Turn made without it.
    compose = None
    interview_next = None
    voice_name = ""
    sentences = 0
    durations: list[float] | None = None  # each piece's length (s), as made
    started_at = 0.0                      # when it began playing (monotonic)
    reacts: list[float] | None = None     # when listeners' reactions to it start (s into it)
    # Script mode's (Room._script_turn): the script's line this says, and of
    # which show; for a person's turn, the human line it may be (script_heard).
    scripted = False
    script_show = None
    script_index: int | None = None
    script_for: int | None = None

    def __init__(self, room: "Room", *, utterance: bytes = b"", source: Head | None = None,
                 responder: Head | None = None, pending: list[tuple[str | None, str]] | None = None,
                 script: str = "", unison: bool = False,
                 judge: tuple[list[str], float, float] | None = None,
                 compose=None, voice_name: str = "", sentences: int = 0):
        self.room = room
        self.source = source
        self.responder = responder
        self.pending = list(pending or [])
        self.loop = asyncio.get_running_loop()
        self.audio: asyncio.Queue[tuple[bytes, str] | None] = asyncio.Queue()  # (pcm, its text)
        self.cancelled = threading.Event()
        self.heard = ""  # what a person said, if this answers one
        self.transcribed = threading.Event()  # set once `heard` is known
        self.stop_scene = False  # the person said "cut" during a scene
        self.script = script     # a fixed line to say instead of generating one
        # Interview mode's host: compose(turn), on the worker, makes the line
        # (and picks who's next, as turn.interview_next); it's said as a script.
        self.compose = compose
        self.interview_next = None
        self.voice_name = voice_name  # a voice to use instead of the head's own
        self.sentences = sentences    # the most sentences this line may run to (0: the usual)
        # For a listener's reaction (Room._react): where the sentence breaks fall.
        self.durations = []
        self.reacts = []
        self.unison = unison     # every head says this line together
        self.relay = False       # story time: the heads take turns mid-sentence (implies unison)
        self.recital: list[str] = []  # a poem's real lines, if asked to recite one
        self.song = False             # asked to sing: lyrics written, then sung (singing.py)
        self.melody: list | None = None  # a known song's real notes, per line (songbook.py)
        self.sheet: dict | None = None   # a real song's key, tempo and chords, looked up (pipeline.song_sheet)
        self.deep = False        # deep thinking: the others think aloud, then the responder answers
        self.ack = False         # a person asked for one of those: say ACK_LINE first
        self.looked_up = False   # it called a tool: the answer may run longer
        # The person asked the heads to carry on between themselves; asked
        # alongside the reply (_ask_floor), known by the time it's said.
        self.hand_over = False
        self.asking_floor: threading.Thread | None = None
        # The heads were idle and nobody named one: whether it was said to
        # them at all (pipeline.addressed). If not, the turn's cancelled.
        self.checking: threading.Thread | None = None
        # (recent lines, odds of speaking if the small model says the last one
        # calls for an answer, odds if it doesn't); None: just speak.
        self.judge = judge
        self.answer: list[str] = []
        self.t0 = time.monotonic()
        self.times: dict[str, float] = {}
        self.worker = asyncio.create_task(asyncio.to_thread(self._run, utterance))
        # Tracked so Stop can cancel every line in the making.
        room.turns.add(self)
        self.worker.add_done_callback(lambda _: room.turns.discard(self))

    def _mark(self, name: str):
        self.times[name] = time.monotonic() - self.t0

    def _check_addressed(self, names: list[str], recent: list[str]):
        t = time.monotonic()
        if not self.room.ai.addressed(self.heard, names, recent):
            log.info("ignoring %r (not said to the heads; %.2fs to tell)", self.heard, time.monotonic() - t)
            self.cancel()

    def _said_to_us(self) -> bool:
        """Waits for the check (on the worker thread), for what can't be undone."""
        if self.checking:
            self.checking.join()
        return not self.cancelled.is_set()

    def _run(self, utterance: bytes):
        ai = self.room.ai
        try:
            if utterance:
                self.heard = ai.transcribe(utterance, self.source.mic_rate)
                self._mark("heard")
                names = [self.room.name(h) for h in list(self.room.heads.values())]
                show = self.room.script_show
                cue = bool(show) and show.is_human(show.current())  # "Yes." may be a human's whole line
                if self.heard and not cue and ai.is_filler(self.heard, names):
                    log.info("ignoring %r (just filler)", self.heard)
                    self.heard = ""
                self.transcribed.set()
                if not self.heard or self.cancelled.is_set():
                    return
                if self.room.yielding(self.heard):
                    return
                if ai.is_stop_command(self.heard):
                    log.info("heard %r: stopping", self.heard)
                    self.loop.call_soon_threadsafe(lambda: asyncio.ensure_future(self.room.stop()))
                    return
                volume = ai.volume_command(self.heard, bool(self.room.named(self.heard)))
                if volume:
                    log.info("heard %r: volume %s %+d" if volume[0] == "step" else "heard %r: volume %s %d",
                             self.heard, *volume)
                    named = self.room.named(self.heard)
                    self.loop.call_soon_threadsafe(
                        lambda: asyncio.ensure_future(self.room.set_volume(volume, named)))
                    return
                if self.room.script_show:
                    # Acting out a script: nobody answers; it may be a human's line.
                    self.room.script_heard(self, ai.is_scene_stop(self.heard))
                    return
                if self.room.interview:
                    # During a show the host answers whoever speaks ("cut": sign off).
                    self.room.interview_heard(self, ai.is_scene_stop(self.heard))
                elif self.room.scene and ai.is_scene_stop(self.heard):
                    log.info("heard %r: ending the scene", self.heard)
                    self.stop_scene = True
                    return
                if not self.room.engaged() and not self.room.named(self.heard) \
                        and not self.room.answers_head(self.heard):
                    # Asked alongside the reply, and waited on before it plays.
                    self.checking = threading.Thread(target=self._check_addressed,
                                                     args=(names, self.room.conversation()),
                                                     daemon=True, name="addressed")
                    self.checking.start()
                if self.compose:
                    pass  # the interview's host answers (above)
                elif not self.room.scene and ai.is_deep_call(self.heard) and len(self.room.heads) > 1:
                    if not self._said_to_us():
                        return
                    log.info("heard %r: deep thinking", self.heard)
                    self.deep = True
                    self._ask_floor(names)
                    self.pending.append(("Human", self.heard))
                    self.responder = self.responder or self.room.pick_responder(self.heard, self.source)
                elif not self.room.scene and ai.is_story_call(self.heard) and len(self.room.heads) > 1:
                    log.info("heard %r: hive mind", self.heard)
                    self.unison = self.relay = self.ack = True
                    self.pending.append(("Human", self.heard))
                    self.responder = self.responder or self.room.pick_responder(self.heard, self.source)
                elif not self.room.scene and ai.is_sing_call(self.heard):
                    self.song = True
                    # "Everyone sing": a sung chorus, after an acknowledgement.
                    self.unison = self.ack = len(self.room.heads) > 1 and ai.is_group_sing(self.heard)
                    log.info("heard %r: %s", self.heard, "singing together" if self.unison else "singing")
                    self.responder = self.responder or self.room.pick_responder(self.heard, self.source)
                elif not self.room.scene and ai.is_unison_call(self.heard) and len(self.room.heads) > 1:
                    log.info("heard %r: all together", self.heard)
                    self.unison = self.ack = True
                    self.pending += [("Human", self.heard), (None, UNISON_NOTE)]
                    self.responder = self.responder or self.room.pick_responder(self.heard, self.source)
                elif not self.room.scene and not self.room.planning and ai.wants_scene(self.heard, names):
                    if not self._said_to_us():
                        return
                    # Plan the scene while a head calls places.
                    self.loop.call_soon_threadsafe(self.room.plan_scene, self.heard)
                    self.script = random.choice(PLACES_LINES)
                    self.responder = self.responder or self.room.pick_responder(self.heard, self.source)
                elif self.room.nudging(self.heard):
                    log.info("heard %r: a nudge to carry on", self.heard)
                    self.hand_over = True
                    self.pending += [("Human", self.heard), (None, NUDGE_NOTE)]
                    self.responder = self.responder or self.room.pick_responder(self.heard, self.source)
                else:
                    self.pending.append(("Human", self.heard))
                    self.responder = self.responder or self.room.pick_responder(self.heard, self.source)
                    self._ask_floor(names)
            head = self.responder
            if not head:
                return
            names = [self.room.name(h) for h in list(self.room.heads.values())]
            if self.judge is not None:
                history, if_yes, if_no = self.judge
                t = time.monotonic()
                verdict = ai.should_continue(names, history)
                go = random.random() < (if_yes if verdict else if_no)
                log.info("another line after %r? judge %s, %s (%.2fs)", history[-1][:50],
                         "yes" if verdict else "no", "carrying on" if go else "going quiet",
                         time.monotonic() - t)
                if not go:
                    return
            own = [self.room.name(head)]
            if self.room.scene:
                # So a "Mercutio:" label gets stripped too.
                names += [r["character"] for r in self.room.scene["roles"].values()]
                own.append(self.room.scene["roles"].get(self.room.name(head), {}).get("character", ""))
            voice = ai.settings.voice_kwargs(self.voice_name or ai.settings.head(head.device_id)["voice"])
            filler = None
            if self.deep:
                self._think_deep(head, names, own, voice)
                return
            if self.heard and not self.script and not self.room.scene and not self.unison:
                # Answering a person: say a ready-made filler now, and have the
                # answer carry on from it.
                filler = self.room.pick_filler(head, voice, filler_kind(self.heard, names))
                if filler:
                    text, pcm = filler
                    self._mark("first words")
                    self._mark("first audio")
                    self.answer.append(text)
                    self.loop.call_soon_threadsafe(self.audio.put_nowait, (pcm, text))
                    self.pending.append((None, f'[Private note: you\'ve already started your reply with "{text}" '
                                               f"Carry on from there, without repeating it.]"))
            if self.compose:
                # The host's JSON (Room._compose_host), while any filler plays.
                self.script = self.compose(self) or ""
                if not self.script or self.cancelled.is_set():
                    return
            if self.ack:
                self._acknowledge(head, voice)
            # Asked to recite a poem: its real text (pipeline.find_poem), looked
            # up while the filler or acknowledgement plays.
            if self.song:
                # Written while the filler (or acknowledgement) plays.
                settings = ai.settings
                bio = ai.persona_bio(settings.prompt(settings.head(head.device_id)["persona"]))
                # Meanwhile, a song the songbook doesn't have is looked up on the web.
                found: dict = {}
                looking = None
                if settings.values.get("web_search") and not songbook.find(None, self.heard):
                    looking = threading.Thread(target=lambda: found.update(sheet=ai.song_sheet(self.heard)),
                                               daemon=True, name="song-sheet")
                    looking.start()
                title, person, self.recital = ai.write_song(self.heard, self.room.name(head), bio)
                if song := songbook.find(title, self.heard):
                    self.recital, self.melody = map(list, zip(*songbook.lines(song, person)))
                elif looking:
                    looking.join(timeout=20)
                    self.sheet = found.get("sheet")
                    words = [w for w, _ in self.sheet["lines"]] if self.sheet else []
                    if words and all(words):
                        # Only ever a traditional song's (pipeline.song_sheet).
                        self.recital = words
                log.info("%s sings %s: %s", "Everyone" if self.unison else self.room.name(head),
                         f"{song!r} (its real tune)" if song
                         else f"{self.sheet['title']!r} to its chords" if self.sheet
                         else "a song of its own", " / ".join(self.recital))
            elif self.heard and not self.script and not self.room.scene:
                found = ai.find_poem(self.heard)
                if found:
                    self.recital = found[1]
            if self.relay:
                self._tell_story(names)
                return
            tools = ({} if self.script or self.room.scene or self.room.interview or self.unison or self.recital
                     else self._lookup_tools(head, voice))
            if self.song:
                sheet = self.sheet or {}
                pieces = list(self.recital)
                tune = singing.Tune(bpm=100 if self.melody else sheet.get("bpm"), key=sheet.get("key"))
                melodies = iter(self.melody or [])
                # Over the song's chords, line by line (round again if the lyrics run longer).
                chords = [c for _, c in sheet.get("lines", [])]
                harmony = iter([chords[i % len(chords)] for i in range(len(pieces))] if chords else [])
            elif self.recital:
                # A few lines at a time: each piece is one render (one chorus).
                pieces = [" ".join(self.recital[i:i + RECITE_LINES]) for i in range(0, len(self.recital), RECITE_LINES)]
            else:
                # Asked to write a program: run one, don't describe it.
                if self.heard and "run_python" in tools and ai.is_code_request(self.heard):
                    self.pending.append((None, CODE_NOTE))
                pieces = ((interview.sentences(self.script) if self.compose or self.scripted else [self.script])
                          if self.script
                          else head.brain.chunks(self.pending, names, own, tools=tools or None))
            # A line, not a speech (pieces are sentences; the filler counts).
            limit = self.sentences or (0 if self.script or self.recital or self.room.scene or self.unison
                                       else MAX_SENTENCES)
            for piece in pieces:
                if self.cancelled.is_set():
                    return
                if limit and len(self.answer) >= limit and not self.looked_up:
                    log.info("%s's line is long enough; cutting it there", self.room.name(head))
                    break
                if filler and len(self.answer) == 1:
                    while piece and (stripped := strip_filler_echo(piece, filler[0])) != piece:
                        piece = stripped
                    if not piece:
                        continue
                if "first words" not in self.times:
                    self._mark("first words")
                self.answer.append(piece)
                # Nothing said yet (no filler): the first words sooner, a little rougher.
                quick = ai.settings.values.get("first_steps", 0)
                say = ({**voice, "steps": min(voice["steps"], quick)} if quick and "first audio" not in self.times
                       else voice)
                pcm = (self._sung_chorus(piece, tune, next(melodies, None), next(harmony, None))
                       if self.song and self.unison
                       else self._chorus(piece) if self.unison
                       else singing.sing(ai.voice.speak(piece, **voice), ai.tts_rate, tune, piece,
                                         next(melodies, None), next(harmony, None)) if self.song
                       else self.script and self.room.ready_line(voice, piece) or ai.voice.speak(piece, **say))
                if not self.cancelled.is_set():
                    if "first audio" not in self.times:
                        self._mark("first audio")
                    if self.durations is not None and isinstance(pcm, bytes):
                        self.durations.append(len(pcm) / 2 / ai.tts_rate)
                    self.loop.call_soon_threadsafe(self.audio.put_nowait, (pcm, piece))
        except Exception as e:
            if ai.is_rate_limit(e):
                self.room.rate_limited_until = time.monotonic() + RATE_LIMIT_BACKOFF_S
                log.warning("Cohere rate limit hit; ignoring speech for %ds", RATE_LIMIT_BACKOFF_S)
            else:
                log.warning("reply failed: %s", e)
        finally:
            self.transcribed.set()
            if self.asking_floor:
                # Usually long done: the reply takes longer to make.
                self.asking_floor.join(timeout=5)
            self.loop.call_soon_threadsafe(self.audio.put_nowait, None)

    def _ask_floor(self, names: list[str]):
        """Asks, alongside the reply, whether the person wants the heads to
        carry on between themselves (hand_over)."""
        if len(self.room.heads) < 2:
            return

        def ask():
            self.hand_over = self.room.ai.hands_over(self.heard, names)
        self.asking_floor = threading.Thread(target=ask, daemon=True, name="hands-over")
        self.asking_floor.start()

    def _lookup_tools(self, head: Head, voice: dict) -> dict:
        """The tools an everyday reply may use: web_search (if it's switched
        on) and run_python (once the sandbox is ready), each wrapped so the
        head first says out loud what it's doing (LOOKUP_LINES, COMPUTE_LINES),
        once per reply, and the result says how to answer from it."""
        ai = self.room.ai
        tools = {**ai.web_search_tool(), **ai.python_tool(), **ai.log_tool()}
        said: dict[str, str] = {}

        def announced(name: str, lines: list[str], note: str, what):
            definition, run = tools[name]

            def call(args: dict) -> dict:
                self.looked_up = True
                if name not in said:
                    line = said[name] = random.choice(lines)
                    log.info("%s %s: %r", self.room.name(head), what(args)[0], what(args)[1][:120])
                    pcm = self.room.ready_line(voice, line) or ai.voice.speak(line, **voice)
                    if not self.cancelled.is_set():
                        for mark in ("first words", "first audio"):
                            if mark not in self.times:
                                self._mark(mark)
                        self.answer.append(line)
                        self.loop.call_soon_threadsafe(self.audio.put_nowait, (pcm, line))
                if not self.cancelled.is_set():
                    self.loop.call_soon_threadsafe(self.audio.put_nowait, THINKING)
                result = run(args)
                result["note"] = note.format(line=said[name], today=time.strftime("%A, %B %-d, %Y"))
                return result
            return definition, call

        out = {}
        if "web_search" in tools:
            out["web_search"] = announced("web_search", LOOKUP_LINES, LOOKUP_NOTE,
                                          lambda a: ("looks it up", str(a.get("query", ""))))
        if "run_python" in tools:
            out["run_python"] = announced("run_python", COMPUTE_LINES, COMPUTE_NOTE,
                                          lambda a: ("does some napkin math", str(a.get("code", ""))))
        if "read_server_log" in tools:
            out["read_server_log"] = announced("read_server_log", LOG_LINES, LOG_NOTE,
                                               lambda a: ("reads the server log", str(a.get("contains") or "")))
        return out

    def _voices(self, steps: int | None = None):
        """({head: voice key}, render(key, text, duration=None)), the
        responder first, so its voice sets a chorus's pace; `steps` overrides
        the voice quality steps."""
        ai, room = self.room.ai, self.room
        heads = list(room.heads.values())
        heads.sort(key=lambda h: h is not self.responder)
        voices, kwargs = {}, {}
        for h in heads:
            kw = ai.settings.voice_kwargs(ai.settings.head(h.device_id)["voice"])
            if steps:
                kw["steps"] = steps
            voices[h] = room._voice_key(kw)
            kwargs[voices[h]] = kw
        return voices, lambda key, text, duration=None: ai.voice.speak(text, duration=duration, **kwargs[key])

    def _chorus(self, piece: str) -> dict[Head, bytes]:
        """`piece` from every head at once: each voice at the same length, mixed
        into one track that every head plays (relay.chorus)."""
        voices, render = self._voices()
        pcm = relay.chorus(piece, list(dict.fromkeys(voices.values())), render, self.room.ai.tts_rate)
        return {h: pcm for h in voices}

    def _sung_chorus(self, piece: str, tune: singing.Tune, melody: list | None,
                     chords: list | None = None) -> dict[Head, bytes]:
        """`piece` sung by every head at once (singing.sing_together), mixed
        into one track that every head plays."""
        voices, render = self._voices()
        rate = self.room.ai.tts_rate
        takes = relay.takes(piece, list(dict.fromkeys(voices.values())), render, rate)
        pcm = relay.mix(singing.sing_together(takes, rate, tune, piece, melody, chords))
        return {h: pcm for h in voices}

    def _acknowledge(self, head: Head, voice: dict):
        """ACK_LINE from `head` now, while the chorus or story is made. Before a
        chorus the other heads play the same length of silence, so all of them
        start the chorus together."""
        pcm = relay.trim(self.room.ready_line(voice, ACK_LINE) or self.room.ai.voice.speak(ACK_LINE, **voice))
        if self.cancelled.is_set():
            return
        self._mark("first words")
        self._mark("first audio")
        if self.relay:
            item = ([(head, pcm, ACK_LINE)], ACK_LINE)
        else:
            silence = bytes(len(pcm))
            item = ({h: pcm if h is head else silence for h in self.heads()}, ACK_LINE)
        self.loop.call_soon_threadsafe(self.audio.put_nowait, item)

    def _tell_story(self, names: list[str]):
        """Hive mind: the story's clips (relay.plan), rendered in order, after
        the head that was asked has acknowledged it (_acknowledge). Playback
        can't keep up with rendering clip by clip, so clips are held back until
        what's ready covers the estimated time to render the rest, then
        released as they come: no gaps, and less of a wait than making it all
        first."""
        voices, render = self._voices(HIVE_STEPS)
        rate = self.room.ai.tts_rate
        put = lambda clips, text: self.loop.call_soon_threadsafe(self.audio.put_nowait, (clips, text))
        story = list(self.recital)
        for attempt in range(0 if story else 2):
            try:
                story = self.room.ai.hive_text(self.heard, names, list(self.room.recent))
            except Exception as e:
                log.warning("couldn't write the hive mind's lines (%s)", e)
            if len(story) >= 3 or self.cancelled.is_set():
                break
            log.warning("hive mind came back as %r; asking again", " ".join(story)[:80])
        if not story or self.cancelled.is_set():
            return
        self.answer += story
        lines = relay.plan(story, list(voices))
        log.info("hive mind: %s", " | ".join(f"{self.room.name(h) if h else 'all'}: {w}" for h, w in lines))
        held, t0, released = [], time.monotonic(), False
        for k, (who, words) in enumerate(lines):
            if self.cancelled.is_set():
                return
            if who is None:
                pcm = relay.chorus(words, list(dict.fromkeys(voices.values())), render, rate)
            else:
                pcm = relay.trim(render(voices[who], words))
            held.append((who, pcm, words))
            per_clip = (time.monotonic() - t0) / (k + 1)
            ready_s = sum(len(c[1]) for c in held) / 2 / rate
            # A chorus takes a render per voice; count it as that many clips.
            left = sum(len(set(voices.values())) if w is None else 1 for w, _ in lines[k + 1:])
            if released or ready_s >= per_clip * left * 1.15 + 0.5:
                if not released:
                    log.info("hive mind starts after %.1fs of rendering, %d of %d clips made",
                             time.monotonic() - t0, k + 1, len(lines))
                released = True
                put(held, words)
                held = []
        if held:
            put(held, " ".join(story))

    def _think_deep(self, head: Head, names: list[str], own: list[str], voice: dict):
        """Deep thinking: `head` says a filler and hands out research jobs while
        it thinks hard; the others then mutter its reasoning (overlapping now
        and then), and once they're quiet it gives the answer. Queued as clips
        for _play_sequence: [(head, pcm, words, offset)], offset being when it
        starts relative to the end of the clips before it."""
        ai, room = self.room.ai, self.room
        put = lambda clip: self.loop.call_soon_threadsafe(self.audio.put_nowait, ([clip], clip[2]))
        helpers = [h for h in list(room.heads.values()) if h is not head]
        persona = lambda h: ai.settings.prompt(ai.settings.head(h.device_id)["persona"])
        bio = lambda h: ai.persona_bio(persona(h))
        thinking: list[str] = []
        answer: list[str] = []

        stream = ai.deep_stream()
        tools = stream.get("tools") or {}
        note = (DEEP_NOTE + (DEEP_TOOLS_NOTE if "run_python" in tools else "")
                + (DEEP_SEARCH_NOTE.format(today=time.strftime("%A, %B %-d, %Y")) if "web_search" in tools else ""))

        def think():
            try:
                answer.extend(head.brain.chunks(self.pending + [(None, note)], names, own,
                                                on_thinking=thinking.append, **stream))
            except Exception as e:
                log.warning("deep thinking failed (%s)", e)
        thinker = threading.Thread(target=think, daemon=True, name="deep-think")
        thinker.start()

        # Always: the handoff has to be written and voiced first (4-5s).
        filler = room.pick_filler(head, voice, always=True)
        if filler:
            self._mark("first words")
            self._mark("first audio")
            put((head, filler[1], filler[0], 0.0))
        tasks = {}
        try:
            line, tasks = ai.deep_handoff(self.heard, room.name(head), bio(head), [room.name(h) for h in helpers])
            if line and not self.cancelled.is_set():
                self.answer.append(line)
                put((head, relay.trim(ai.voice.speak(line, **voice)), line, 0.1))
                self._mark("first audio")
        except Exception as e:
            log.warning("couldn't hand out the research (%s)", e)
        if not self.cancelled.is_set():
            self._helper_acks(helpers)
        styles = {}
        for h in [head] + helpers:
            try:
                styles[room.name(h)] = ai.mutter_style(persona(h))
            except Exception as e:
                log.warning("couldn't work out how %s mutters (%s)", room.name(h), e)
                styles[room.name(h)] = "in their own way"
        thinker.join()
        if self.cancelled.is_set() or not answer:
            return
        thought = "".join(thinking)
        log.info("deep thinking: %d characters of reasoning; %s answers %r", len(thought), room.name(head),
                 " ".join(answer)[:80])
        voices, render = self._voices(HIVE_STEPS)
        by_name = {room.name(h): h for h in [head] + helpers}
        try:
            musings = ai.deep_musings(self.heard, room.name(head), list(styles.items()), tasks,
                                      thought) if thought else []
        except Exception as e:
            log.warning("couldn't voice the thinking (%s)", e)
            musings = []
        last = 0.0  # the last muttered line's length, to talk over it
        for name, words, over in musings:
            if self.cancelled.is_set():
                return
            pcm = relay.trim(render(voices[by_name[name]], words))
            offset = -last * random.uniform(*DEEP_OVER) if over else random.uniform(*DEEP_PAUSE_S)
            log.info("%s %s: %r", name, "(over)" if over else "mutters", words)
            put((by_name[name], pcm, words, offset))
            last = len(pcm) / 2 / ai.tts_rate
        for k, piece in enumerate(answer):
            if self.cancelled.is_set():
                return
            # The personas' lowercase style leaks into the answer's sentences.
            piece = re.sub(r"(^|[.!?]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), piece)
            self.answer.append(piece)
            put((head, relay.trim(ai.voice.speak(piece, **voice)), piece, DEEP_ANSWER_PAUSE_S if k == 0 else 0.0))

    def _helper_acks(self, helpers: list[Head]):
        """One or two of `helpers` answer the handoff straight away, the second
        sometimes over the first, from the pre-rendered HELPER_ACKS."""
        room = self.room
        last, said = 0.0, set()
        for h in random.sample(helpers, k=min(len(helpers), random.choice((1, 2, 2)))):
            voice = room.ai.settings.voice_kwargs(room.ai.settings.head(h.device_id)["voice"])
            phrase = random.choice([p for p in HELPER_ACKS if p not in said and p not in room.recent_acks]
                                   or HELPER_ACKS)
            pcm = room.ready_line(voice, phrase)
            if not pcm:
                continue
            said.add(phrase)
            room.recent_acks.append(phrase)
            log.info("%s answers the handoff: %r", room.name(h), phrase)
            pcm = relay.trim(pcm)
            offset = -last * random.uniform(*DEEP_OVER) if last and random.random() < 0.5 else 0.15
            self.loop.call_soon_threadsafe(self.audio.put_nowait, ([(h, pcm, phrase, offset)], phrase))
            last = len(pcm) / 2 / room.ai.tts_rate

    def cancel(self):
        self.cancelled.set()

    async def _play_sequence(self, send_reply, item) -> bool:
        """Hive mind and deep thinking: each queued clip [(head, pcm, words,
        offset=0)] goes to its head (every head, for None) when the clips before
        it should have finished, by their lengths, plus `offset` seconds
        (negative: over the end of the last one). A head never starts a clip
        while its last one may still be draining. True if anything played."""
        rate = self.room.ai.tts_rate
        clock = None
        free_at: dict[Head, float] = {}
        sends = []

        async def send(head: Head, pcm: bytes, cue: int, blinks: list[float]):
            try:
                head.played.clear()
                reply = send_reply(head)
                await reply.begin()
                await reply.write(pcm, cue, blinks)
                await reply.end()
            except ConnectionClosed:
                pass

        while item is not None:
            clips, _ = item
            item = None
            for head, pcm, words, *offset in clips:
                targets = list(self.room.heads.values()) if head is None else [head]
                now = time.monotonic()
                # Late (the story was still being made): carry on from now.
                start = max((clock or now) + (offset[0] if offset else 0), now,
                            *(free_at.get(h, 0) for h in targets))
                if not sends:
                    log.info("%s starts the %s %.2fs after the turn began", self.room.name(self.responder),
                             "deep thinking" if self.deep else "hive mind", now - self.t0)
                await asyncio.sleep(start - now)
                if self.cancelled.is_set():
                    break
                cue, blinks = animation.CUE_NONE, []
                if self.deep:
                    cue = self.room.cue(head, words)
                elif head is None:
                    cue = self.room.cue(targets[0], words)
                    blinks, _ = animation.chorus_blinks(pcm, rate, animation.CHORUS_BLINK_EVERY_S)
                sends += [asyncio.create_task(send(h, pcm, cue, blinks)) for h in targets]
                end = start + len(pcm) / 2 / rate + HIVE_GAP_S
                # A line said over another may end first: the clock follows the latest.
                clock = max(clock or end, end)
                for h in targets:
                    free_at[h] = end + HIVE_REST_S
            if not self.cancelled.is_set():
                item = await self.audio.get()
        await asyncio.gather(*sends)
        return bool(sends)

    async def play(self, send_reply) -> str:
        """Plays the line on the responder; returns what it said ("" if nothing)."""
        try:
            return await self._play(send_reply)
        finally:
            # Thinking eyes (a person spoke, or a tool ran) and a line's mood end with it.
            self.room._unpose(self.room.heads.values(), "computing")
            self.room._unpose(self.heads(), *animation.LINE_POSES)

    def _eyes(self, text: str):
        """LED eyes for a piece of the line: a spin as a song starts (after any
        filler), else the piece's mood (animation.mood)."""
        pose = ("spin", 0) if self.song and self.recital[:1] == [text] else animation.mood(text)
        if pose:
            for h in self.heads():
                self.room._pose(h, *pose)

    async def _play(self, send_reply) -> str:
        # Whether it's the hive mind is only known once the worker has heard
        # the request, so look at the first piece before deciding.
        first = await self.audio.get()
        if self.checking:
            # Nothing plays until it's known the person was talking to the heads.
            await asyncio.to_thread(self.checking.join)
            if self.cancelled.is_set():
                return ""
        if first is not None:
            self.room._unpose(self.room.heads.values(), "computing")
        if first is not None and (self.relay or self.deep):
            if not await self._play_sequence(send_reply, first):
                return ""
            said = " ".join(self.answer)
            log.info("%s: %r (%s)", self.room.name(self.responder) if self.deep else "hive mind", said,
                     self.room.ai.memory())
            return said
        reply = None
        since_blink = animation.CHORUS_BLINK_EVERY_S  # so the chorus starts with one
        talk_blinks = self.room.blinks_silently(self.responder) and not self.unison
        since_talk_blink = 0.0
        item = first
        while item is not None:
            if item is THINKING:
                # A tool's running, its announcement already on the way.
                self.room._pose(self.responder, "computing", animation.COMPUTING_MS, force=True)
                item = await self.audio.get()
                continue
            self.room._unpose(self.heads(), "computing")
            pcm, text = item
            self._eyes(text)
            if reply is None:
                reply = Chorus(send_reply, list(pcm)) if self.unison else send_reply(self.responder)
                for head in self.heads():
                    head.played.clear()
                await reply.begin()
                self.started_at = time.monotonic()
                t = self.times
                if self.heard:
                    log.info("heard: %r", self.heard)
                log.info("%s starts talking %.2fs after the turn began (transcribe %.2f, first words %.2f, "
                         "voice %.2f)", self.room.name(self.responder), time.monotonic() - self.t0,
                         t.get("heard", 0), t.get("first words", 0) - t.get("heard", 0),
                         t.get("first audio", 0) - t.get("first words", 0))
            if self.unison:
                blinks = []
                if text != ACK_LINE:
                    blinks, since_blink = animation.chorus_blinks(next(iter(pcm.values())),
                                                                  self.room.ai.tts_rate, since_blink)
                await reply.write(pcm, {h: self.room.cue(h, text) for h in pcm}, blinks)
            else:
                blinks = []
                if talk_blinks:
                    blinks, since_talk_blink = animation.chorus_blinks(
                        pcm, self.room.ai.tts_rate, since_talk_blink, animation.TALK_BLINK_EVERY_S)
                await reply.write(pcm, self.room.cue(self.responder, text), blinks)
            item = await self.audio.get()
            if self.cancelled.is_set():
                break
        if reply is None:
            if self.heard:
                log.info("heard %r but had no answer", self.heard)
            return ""
        await reply.end()
        said = " ".join(self.answer)
        log.info("%s: %r (%s)", self.room.name(self.responder), said, self.room.ai.memory())
        return said


    def heads(self) -> list[Head]:
        """Who says this line: the responder, or every head for a chorus."""
        if self.unison:
            return list(self.room.heads.values())
        return [self.responder] if self.responder else []


class Chorus:
    """Several heads' replies started on the same tick and fed in step, for a
    line every head says together."""

    def __init__(self, send_reply, heads: list[Head]):
        self.replies = {head: send_reply(head) for head in heads}

    async def _each(self, fn):
        # A head that drops out mid-line shouldn't silence the rest.
        await asyncio.gather(*(fn(h, r) for h, r in self.replies.items()), return_exceptions=True)

    async def begin(self):
        await self._each(lambda h, r: r.begin())
        # One clock for all: each reply paces its audio from the same start, so
        # the heads stay in step for the whole line.
        start = max((r.start for r in self.replies.values()), default=0)
        for r in self.replies.values():
            r.start = start

    async def write(self, pcm: dict[Head, bytes], cues: dict[Head, int], blinks: list[float] = ()):
        await self._each(lambda h, r: r.write(pcm[h], cues[h], blinks) if h in pcm else asyncio.sleep(0))

    async def end(self):
        await self._each(lambda h, r: r.end())


class Tap:
    """A head's reply, with a copy of its audio for every bridge, so a Meet
    call (say) hears the heads too. Each copy is its own stream, numbered, as
    lines can overlap (a chorus, the hive mind): tap_start, then binary
    [stream id][PCM] messages, then tap_end."""

    def __init__(self, reply, room: "Room", head: Head):
        self.reply, self.room, self.head = reply, room, head
        room.taps = room.taps % 255 + 1
        self.id = room.taps

    # Chorus sets every reply's start, to keep the heads in step.
    @property
    def start(self) -> float:
        return self.reply.start

    @start.setter
    def start(self, value: float):
        self.reply.start = value

    async def _tell(self, msg):
        for ws, bridge in list(self.room.bridges.items()):
            if not bridge.voice_copies:
                continue
            try:
                await ws.send(msg if isinstance(msg, bytes) else json.dumps(msg))
            except ConnectionClosed:
                pass

    async def begin(self):
        await self.reply.begin()
        if self.room.bridges:
            await self._tell({"type": "tap_start", "id": self.id, "device_id": self.head.device_id,
                              "sample_rate": self.reply.input_rate})

    async def write(self, pcm: bytes, cue: int = animation.CUE_NONE, blinks: list[float] = ()):
        # Ahead of the head's own paced copy; the bridge queues it to play in time.
        if self.room.bridges and pcm:
            await self._tell(bytes([self.id]) + pcm)
        await self.reply.write(pcm, cue, blinks)

    async def end(self):
        await self.reply.end()
        if self.room.bridges:
            await self._tell({"type": "tap_end", "id": self.id})


class Room:
    # Interview mode's state (set per show in start_interview); here too so a
    # Room made without __init__ (tests) has none on.
    interview: "interview.Interview | None" = None
    interview_voice = ""
    interview_fails = 0
    reactions: dict | None = None  # head -> its listening reaction playing (_react)
    # Script mode (script.py): the script being acted out, and the line after
    # a human's, made ahead while they say theirs.
    script_show: "scripts.Show | None" = None
    script_ready: Turn | None = None

    def __init__(self, ai, args, reply_stream, save_utterance):
        self.ai = ai
        self.args = args
        self.reply_stream = lambda head: Tap(reply_stream(head), self, head)  # Head -> ReplyStream
        self.save_utterance = save_utterance  # (pcm, rate) -> None, for --save
        self.heads: dict[ServerConnection, Head] = {}
        # Bridges: connections that hear for the room but never speak (a
        # browser tab passing on a Meet call's audio). They get a copy of
        # every head's voice (see Tap).
        self.bridges: dict[ServerConnection, Head] = {}
        self.taps = 0
        self.turn: Turn | None = None       # a reply being prepared for a person
        self.person: Turn | None = None     # the latest thing a person said, until answered
        self.scene: dict | None = None      # the scene being acted out (see pipeline.plan_scene)
        self.planning: asyncio.Task | None = None  # a scene plan on its way
        self.scene_ending = False           # someone said "cut": curtain next
        # Interview mode (interview.py): the show on, if any; the host's voice
        # override; host turns that came out empty in a row.
        self.interview: interview.Interview | None = None
        self.interview_voice = ""
        self.interview_fails = 0
        self.wrapping = False               # wrap up: the line playing is the last
        self.talking: asyncio.Task | None = None
        self.speaking = False               # a head is talking right now: mics off
        self.current: Turn | None = None    # the line being spoken
        self.paused = False                 # Pause on the page: heads ignore everyone
        # What each character remembers once it's left a head (see recast).
        self.memories: dict[str, list[dict]] = {}
        # Fillers rendered per voice setting: {voice key: {phrase: pcm}}.
        self.fillers: dict[tuple, dict[str, bytes]] = {}
        self.filler_task: asyncio.Task | None = None
        self._prune_line_cache()
        self.turns: set[Turn] = set()       # lines being made
        self.tasks: set[asyncio.Task] = set()  # conversations in progress
        # The Home page's instructions for every head are in every prompt
        # (Settings "instructions"); with "nudge_quiet_s", the heads are also
        # reminded of them once none has spoken for that long (_nudge_loop).
        self.nudged_at = time.monotonic()
        self.nudges = 0
        self.nudge_task = asyncio.ensure_future(self._nudge_loop())
        self.deaf_until = 0.0
        self.rate_limited_until = 0.0
        self.assistant_until = 0.0  # another assistant is answering until then (yielding)
        self.measuring = False              # Calibrate room: mics measure, nobody's heard
        # Servos the server moves are noisy: until then, sounds can't start speech.
        self.motors_until = 0.0
        # Nobody's said anything for SLEEP_AFTER_S: eyes closed, no blinking,
        # until a head next speaks.
        self.last_active = time.monotonic()
        self.asleep = False
        self.sync_blinks_until = 0.0  # just said something together: blink together
        self.recent: collections.deque[str] = collections.deque(maxlen=6)  # "Ivy: ..." for the judge
        self.recent_acks: collections.deque[str] = collections.deque(maxlen=5)  # HELPER_ACKS lately
        self.handed_over_at = 0.0  # last line of the heads carrying on between themselves
        self.animator: asyncio.Task | None = None

    # --- Who's who ---

    def nudging(self, text: str) -> bool:
        """Is `text` a few words nudging the heads back to what they were
        carrying on with (NUDGE_WINDOW_S)?"""
        return (time.monotonic() - self.handed_over_at < NUDGE_WINDOW_S
                and len(re.findall(r"[\w']+", text)) <= NUDGE_WORDS)

    def name(self, head: Head) -> str:
        return self.ai.settings.head(head.device_id)["name"]

    def engaged(self) -> bool:
        """A scene's on: anything said is for the heads."""
        return bool(self.scene or self.planning or self.script_show)

    def answers_head(self, text: str) -> bool:
        """A short line while the heads are talking (REPLY_WORDS, ENGAGED_S)."""
        spoke = max((h.last_spoke for h in self.heads.values()), default=0.0)
        return time.monotonic() - spoke < ENGAGED_S and len(text.split()) <= REPLY_WORDS

    def conversation(self) -> list[str]:
        """The recent lines, if a head spoke lately (ENGAGED_S), for pipeline.addressed."""
        spoke = max((h.last_spoke for h in self.heads.values()), default=0.0)
        return list(self.recent) if time.monotonic() - spoke < ENGAGED_S else []

    def pick_responder(self, text: str, source: Head | None) -> Head | None:
        """Whoever was addressed by name first (or a name that sounds like
        theirs). Any word of a longer name will do ("Theo" for Browser Theo); a
        short one has to be said exactly, or "theory" would be Theo. Else the head
        that just spoke, as they're answering it; else the head whose mic heard
        it; else whoever has been quiet longest, so they take turns. (A stage
        mic or a call is a bridge, not a head: falling back to the first head,
        it answered everything; and the last speaker always answering, it
        kept the floor for good.)"""
        named = self.named(text)
        if named:
            return named[0]
        heads = list(self.heads.values())
        if not heads:
            return None
        last = max(heads, key=lambda h: h.last_spoke)
        if last.last_asked and time.monotonic() - last.last_spoke < REPLY_WINDOW_S:
            return last
        if source in heads:
            return source
        return min(heads, key=lambda h: (h.last_spoke, random.random()))

    def yielding(self, text: str) -> bool:
        """Whether `text` is for another assistant in the room (it starts with
        its wake word) or is that assistant answering; the heads keep out of it."""
        words = self.ai.settings.values.get("yield_to", "")
        wake_word = getattr(self.ai, "wake_word", None)
        now = time.monotonic()
        if not words or not wake_word:
            return False
        if word := wake_word(text, words):
            log.info("heard %r: that's for %s; the heads keep quiet", text, word)
            self.assistant_until = now + ASSISTANT_REPLY_S
            return True
        if now < self.assistant_until and not self.named(text):
            log.info("heard %r: taken for the assistant's answer; the heads keep quiet", text)
            self.assistant_until = now + ASSISTANT_GAP_S
            return True
        return False

    def named(self, text: str) -> list[Head]:
        """The heads `text` names (see pick_responder), in the order named."""
        lowered = text.lower()
        words = [(m.start(), m.group(), sound_key(m.group())) for m in re.finditer(r"[a-z']+", lowered)]
        named = []
        for h in list(self.heads.values()):
            name = self.name(h).lower()
            if name in lowered:
                named.append((lowered.find(name), h))
                continue
            parts = [p for p in re.findall(r"[a-z']+", name) if len(p) >= 3]
            at = next((i for i, w, k in words for p in parts
                       if (w == p or (len(p) >= 4 and k == sound_key(p)))
                       and not (len(parts) > 1 and self._someone_else(text, i, len(w)))), None)
            if at is not None:
                named.append((at, h))
        return [h for _, h in sorted(named, key=lambda m: m[0])]

    @staticmethod
    def _someone_else(text: str, at: int, length: int) -> bool:
        """Whether the word at `at` that's part of a head's longer name (the
        "Theo" of Browser Theo) is really a person's: "Theo Turner", "my name is Theo"."""
        after = re.match(r"\s+([A-Z][a-z']+)", text[at + length:])
        before = text[max(0, at - 20):at].lower()
        return bool(after) or bool(re.search(r"(name is|i'm|i am|call me|this is)\s+$", before))

    def ears(self) -> list[Head]:
        """Everything that listens: the heads and any bridges."""
        return [*self.heads.values(), *self.bridges.values()]

    def busy(self) -> bool:
        return self.talking is not None and not self.talking.done()

    def status(self) -> list[dict]:
        idle = not self.busy() and self.turn is None
        return [{"id": h.device_id, "name": self.name(h), "idle": idle, "calibration": h.calibration,
                 "body": h.body, "drive": h.drive, "peer": h.peer, "since": h.since}
                for h in self.heads.values()]

    # --- Device connections ---

    async def serve(self, ws: ServerConnection, endpointer, peer: str = ""):
        settings = self.ai.settings
        head = Head(ws, endpointer, None)
        head.peer = peer
        # A stage window through the tunnel: who's logged in (people.py), so a
        # guest's window can only bring their own characters on stage. Heads
        # and the LAN have no Cloudflare login ("").
        headers = ws.request.headers if ws.request else {}
        if ws.request and ws.request.path == "/stage-ws" and headers.get("Cf-Access-Jwt-Assertion"):
            head.email = await asyncio.to_thread(self.ai.settings.access.email, headers)
        # Looked up on every request, so persona and name changes on the page, and
        # heads coming and going, apply mid-conversation.
        def prompt() -> str:
            others = [(self.name(h), self.ai.persona_bio(settings.prompt(settings.head(h.device_id)["persona"])))
                      for h in list(self.heads.values()) if h is not head]
            scene = self.ai.scene_prompt(self.scene, self.name(head)) if self.scene else ""
            return (settings.prompt(settings.head(head.device_id)["persona"]) + self.ai.knowledge_prompt()
                    + instructions_prompt(settings.values.get("instructions", ""))
                    + (SEARCH_HINT if settings.values.get("web_search") else "")
                    + (COMPUTE_HINT if self.ai.python_tool() else "") + LOG_HINT
                    + self.ai.group_prompt(self.name(head), others) + scene)
        head.brain = self.ai.new_brain(prompt, lambda: settings.head(head.device_id)["model"])
        self.heads[ws] = head
        try:
            async for message in ws:
                # Looked up each time: a reconnecting device takes over its old
                # Head (see _on_control), so this socket may now feed that one.
                current = self.heads.get(ws) or self.bridges.get(ws)
                if current is None:
                    break
                if isinstance(message, str):
                    self._on_control(current, json.loads(message))
                else:
                    self._on_mic(current, message)
        except ConnectionClosed:
            pass
        finally:
            # Gone from the room, unless it was replaced (and its Head moved on).
            head = self.bridges.pop(ws, None)
            if head:
                log.info("bridge %s left", peer)
            head = self.heads.pop(ws, None) or head
            if head:
                # It won't say playback_done now; whatever waits for it, stop.
                head.played.set()
                # Nor finish what its mic was hearing: left holding the turn,
                # every other mic would be ignored for good.
                if self.turn and self.turn.source is head:
                    self.turn.cancel()
                    self.turn = None

    def _on_control(self, head: Head, msg: dict):
        kind = msg.get("type")
        if kind == "hello" and msg.get("role") == "bridge":
            self.heads.pop(head.ws, None)
            self.bridges[head.ws] = head
            head.device_id = msg.get("device_id", "bridge")
            head.mic_rate = msg.get("mic", {}).get("sample_rate", head.mic_rate)
            head.voice_copies = msg.get("voice", True)
            log.info("%s joined (%s)", "bridge" if head.voice_copies else "stage mic", head.peer)
        elif kind == "hello":
            head.device_id = msg.get("device_id", "")
            if head.device_id.startswith("face-") and not self.ai.settings.may_play(head.email, head.device_id):
                log.info("%s isn't allowed to put %s on stage; closing", head.email or "someone", head.device_id)
                self._task(head.ws.close(4003, "not your character"))
                head.device_id = ""
                return
            head.mic_rate = msg.get("mic", {}).get("sample_rate", head.mic_rate)
            for ws, old in list(self.heads.items()):
                # The device reconnected before its old connection timed out.
                # The new socket takes over its old Head, so lines being made for
                # it (a hive mind's clips, a chorus) and what it remembers carry
                # on there, and the old socket is dropped.
                if old is not head and old.device_id == head.device_id:
                    log.info("%s reconnected (%s); dropping its old connection (%s)",
                             self.name(head), head.peer, old.peer)
                    del self.heads[ws]
                    old.played.set()  # nothing more comes from the old socket
                    if self.turn and self.turn.source is old:
                        self.turn.cancel()
                        self.turn = None
                    self._task(self._drop(ws))
                    old.ws, old.peer, old.since = head.ws, head.peer, head.since
                    old.mic_rate, old.endpointer = head.mic_rate, head.endpointer
                    self.heads[head.ws] = old
                    head = old
            capacity = msg.get("speaker_buffer_bytes")
            if capacity is not None and (type(capacity) is not int or capacity <= 0):
                log.warning("invalid speaker_buffer_bytes from %s: %r; using legacy pacing",
                            head.device_id, capacity)
                capacity = None
            head.speaker_buffer_bytes = capacity
            self.ai.settings.saw_head(head.device_id)
            log.info("hello says: %s", json.dumps({k: v for k, v in msg.items() if k != "calibration"})[:1500])
            head.body = animation.parse_body(msg.get("body"))
            self._got_calibration(head, msg.get("calibration"))
            self._use_mic_level(head)
            log.info("hello from %s (%s, %s, %s body)", self.name(head), head.device_id, head.peer,
                     head.body["kind"])
            self.prepare_fillers()
            if "drive" in msg.get("features", []):
                head.drive = True
                head.next_blink = time.monotonic() + random.uniform(1, 4)
                head.next_idle = time.monotonic() + random.uniform(*animation.IDLE_EVERY_S)
                parts = head.body["parts"]
                self._task_send(head, {"type": "drive", "jaw": "jaw" in parts, "eyes": "eyes" in parts})
                if self.asleep and not self._pose(head, "asleep", force=True) and head.can("blink"):
                    self._task_send(head, {"type": "eyes", "pose": "blink", "ms": 0})
                if not self.animator or self.animator.done():
                    self.animator = asyncio.ensure_future(self._animate())
        elif kind == "calibration":
            self._got_calibration(head, msg.get("calibration"))
            if head.calibration_saved and not head.calibration_saved.done():
                head.calibration_saved.set_result(head.calibration)
        elif kind == "listening":
            head.endpointer.reset()
        elif kind == "playback_done":
            head.played.set()

    async def _drop(self, ws: ServerConnection):
        """Closes a replaced connection (4000 tells a stage window not to fight
        back), but cuts it after a second: the device has usually gone, and a
        polite close waits 10 s for it while lines sent there stall."""
        try:
            await asyncio.wait_for(ws.close(4000, "replaced by a newer connection"), timeout=1)
        except asyncio.TimeoutError:
            ws.transport.abort()

    def _on_mic(self, head: Head, pcm: bytes):
        if self.measuring:
            head.endpointer.measure(pcm)
            return
        motors = time.monotonic() < self.motors_until
        if self.speaking and not self.paused:
            if not motors:
                self._listen_for_stop(head, pcm)
            return
        if self.paused or time.monotonic() < self.deaf_until:
            return
        if self.turn and self.turn.source is not head:
            return  # another head's mic already has this person
        event = head.endpointer.feed(pcm, motors)
        if event is None:
            return
        kind, utterance = event
        if kind in ("pause", "end") and not self.turn and self._better_mic(head, kind):
            return
        if time.monotonic() < self.rate_limited_until:
            if kind == "end":
                log.info("ignoring that (backing off from Cohere's rate limit)")
            return
        if kind == "pause":
            self.turn = self.person = Turn(self, utterance=utterance, source=head)
        elif kind == "resume":
            if self.turn:
                log.info("they kept talking; dropping the head start")
                self.turn.cancel()
                self.turn = self.person = None
        elif kind == "end":
            if self.args.save:
                self.save_utterance(utterance, head.mic_rate)
            turn = self.person = self.turn or Turn(self, utterance=utterance, source=head)
            self.turn = None
            self._thinking()
            # The other heads' mics heard the same words: mute them now, not just
            # once the reply starts, or they'd each send their copy in too.
            self.speaking = True
            for other in self.ears():
                other.endpointer.reset()
            self._then(self._converse(turn))

    def _better_mic(self, head: Head, kind: str) -> bool:
        """Every head's mic listens, and the first to hear a pause or an end
        used to take the person, however faintly it heard them. If another mic
        is mid-way through the same speech and hearing it clearly better, leave
        it to that one (which then reports its own pause or end)."""
        mine = head.endpointer.last_clarity if kind == "end" else head.endpointer.clarity()
        # Only mics that started hearing it about when this one did: one stuck
        # "in speech" on its own fan or chatter isn't hearing this person.
        best = max((h for h in self.heads.values() if h is not head and h.endpointer.in_speech
                    and abs(h.endpointer.started - head.endpointer.started) < SAME_SPEECH_S),
                   key=lambda h: h.endpointer.clarity(), default=None)
        if best is None or best.endpointer.clarity() < mine * BETTER_MIC:
            return False
        if kind == "end":
            log.info("%s's mic hears them better (%.1f vs %.1f); leaving it to that one",
                     self.name(best), best.endpointer.clarity(), mine)
        return True

    def _task(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    async def stop(self, pause: bool | None = None) -> int:
        """Stop button: everyone stops talking now, mid-word; lines being made,
        conversations and any scene are dropped. `pause` True also keeps them
        quiet until resumed, False resumes. Returns how many heads were cut off."""
        if pause is not None:
            self.paused = pause
            log.info("paused: the heads ignore everyone" if pause else "resumed")
            # Pausing opens their eyes (below); resuming starts the sleep clock again.
            self.asleep = False
            self.last_active = time.monotonic()
            if not pause:
                return 0
        for task in list(self.tasks):
            task.cancel()
        for turn in list(self.turns):
            turn.cancel()
        if self.planning:
            self.planning.cancel()
            self.planning = None
        if self.scene:
            log.info("scene stopped: %r", self.scene["title"])
            self.scene, self.scene_ending = None, False
        if self.interview:
            log.info("interview stopped")
            self.interview = None
        if self.script_show:
            log.info("script stopped at line %d", self.script_show.pos + 1)
            self.script_show = self.script_ready = None
        self.turn = self.person = None
        self.speaking = False
        stopped = 0
        for head in list(self.heads.values()):
            try:
                # The head drops what it has queued and goes back to listening.
                await head.ws.send(json.dumps({"type": "audio_cancel"}))
                if head.drive and (pause or head.held):
                    # Eyes back to open, in case they were mid-blink, wide or
                    # holding a pose.
                    head.held = ""
                    await head.ws.send(json.dumps({"type": "eyes", "pose": "open", "ms": 0}))
                stopped += 1
            except ConnectionClosed:
                pass
        for ws in list(self.bridges):
            try:
                await ws.send(json.dumps({"type": "audio_cancel"}))
            except ConnectionClosed:
                pass
        self._listen_after()
        log.info("stopped")
        return stopped

    def _then(self, coro):
        """Runs `coro` once whatever the heads are saying now has finished."""
        before = self.talking

        async def run():
            if before and not before.done():
                await asyncio.wait({before})
            await coro
        self.talking = self._task(run())

    # --- Talking ---

    async def _play(self, turn: Turn, on_text=None) -> str:
        """Plays one line and waits for the head to finish it; tells the others
        what was said. `on_text(said)` is called as soon as the line's text is
        final, usually well before it has finished playing, so the next line can
        be made meanwhile instead of after (which left 3-5s of dead air)."""
        reacting = (self.reactions or {}).get(turn.responder)
        if reacting and not reacting.done():
            # Its "ha!" over the end of the last line goes first.
            await asyncio.wait({reacting})
        self.speaking = True
        self.current = turn
        playing = asyncio.create_task(turn.play(self.reply_stream))
        try:
            # The worker finishes once every piece is generated; playback lags
            # behind it. (asyncio.wait: a failed worker shouldn't raise here.)
            await asyncio.wait({turn.worker})
            said = " ".join(turn.answer) if not turn.cancelled.is_set() else ""
            head = turn.responder
            if said and head:
                head.last_spoke = time.monotonic()
                head.last_asked = said.rstrip().endswith("?")
                if turn.heard:
                    self.recent.append(f"Human: {turn.heard}")
                    for other in self.heads.values():
                        other.brain.hear("Human", turn.heard)
                self.recent.append(f"{'Everyone' if turn.unison else self.name(head)}: {said}")
                if turn.unison:
                    for h in turn.heads():
                        h.brain.said(said)
                else:
                    self._remember(head, said)
                self._listener_reactions(turn, said)
                # Anyone it names looks round.
                for h in self.named(said):
                    if h not in turn.heads():
                        self._pose(h, "scanner", animation.SCANNER_MS)
                if on_text:
                    on_text(said)
            if not await playing:
                return ""
            await asyncio.gather(*(self._wait_played(h) for h in turn.heads()))
            if turn.unison:
                self._sync_blinks()
            return said
        except ConnectionClosed:
            return ""
        finally:
            if not playing.done():
                playing.cancel()
            self.speaking = False
            self.current = None

    def _remember(self, head: Head, said: str):
        head.brain.said(said)
        # In a scene, say who's playing whom ("Ivy (as Evelyn)"): with just
        # "Ivy", heads mixed up who was who in the story.
        speaker = self.name(head)
        role = (self.scene or {}).get("roles", {}).get(speaker)
        if role and role.get("character") and role["character"] != speaker:
            speaker = f"{speaker} (as {role['character']})"
        for other in self.heads.values():
            if other is not head:
                other.brain.hear(speaker, said)

    async def _wait_played(self, head: Head):
        """The device says when the last sample has played; with a backstop."""
        try:
            await asyncio.wait_for(head.played.wait(), timeout=30)
        except asyncio.TimeoutError:
            pass

    def _next_speaker(self, last: Head, said: str) -> Head | None:
        """Whoever `said` named, else whoever has been quiet longest."""
        others = [h for h in self.heads.values() if h is not last]
        lowered = said.lower()
        named = [h for h in self.named(said) if h in others]
        pool = named or others
        return min(pool, key=lambda h: h.last_spoke) if pool else None

    async def _person_spoke(self) -> bool:
        """In the gap between heads' lines: did a person say something real?
        Waits for anyone mid-sentence to finish and be transcribed, so "yeah"
        or a cough doesn't stop the heads, but a real question does."""
        deadline = time.monotonic() + CUT_IN_WAIT_S
        while time.monotonic() < deadline:
            person = self.person
            if person is None and not self._someone_talking():
                return False
            if person is not None and person.transcribed.is_set():
                return bool(person.heard)
            await asyncio.sleep(0.1)
        return bool(self.person and self.person.heard)

    def _eyes_all(self, pose: str, but: list[Head] = ()):
        """Every driven head's eyes (bar `but`) to `pose` and kept there
        ("blink" = closed)."""
        heads = [h for h in self.heads.values() if h.drive and h not in but and (pose == "open" or h.can(pose))]
        if not heads:
            return
        noise = max(self._eye_noise_s(h, "blink", there_and_back=False) for h in heads)
        if noise:
            self.motors_until = max(self.motors_until, time.monotonic() + noise)
        for h in heads:
            h.held = ""
            self._task_send(h, {"type": "eyes", "pose": pose, "ms": 0})

    def _pose(self, head: Head, pose: str, ms: int = 0, force: bool = False) -> bool:
        """Plays one of the LED eyes' poses (wink, squint, computing...; see
        animation.HELD_POSES) on `head`, if it has it. Never on noisy eyes, so
        the mics needn't care. At most one per POSE_EVERY_S, but `force`d ones
        (the room's state: thinking, asleep, awake) always go, and don't count.
        True if it went."""
        now = time.monotonic()
        if not (head.drive and head.can(pose) and not head.noisy("eyes")):
            return False
        if not force:
            if now - head.last_pose < animation.POSE_EVERY_S:
                return False
            head.last_pose = now
        if pose in animation.HELD_POSES:
            head.held = pose
        self._task_send(head, {"type": "eyes", "pose": pose, "ms": ms})
        return True

    def _unpose(self, heads, *poses: str):
        """Eyes back to open on any of `heads` holding one of `poses`."""
        for h in heads:
            if h.held and h.held in poses:
                h.held = ""
                self._task_send(h, {"type": "eyes", "pose": "open", "ms": 0})

    def _thinking(self):
        """A person's finished: thinking eyes on the heads that have them, till
        the reply's audio starts (Turn.play)."""
        for h in self.heads.values():
            self._pose(h, "computing", animation.COMPUTING_MS, force=True)

    def _doze(self):
        """The room's gone quiet: eyes closed, or on LED eyes that can, a yawn
        and then a dim, slow-breathing line."""
        sleepy = [h for h in self.heads.values() if h.drive and h.can("asleep") and not h.noisy("eyes")]
        self._eyes_all("blink", but=sleepy)
        yawned = [h for h in sleepy if self._pose(h, "yawn", force=True)]

        async def settle():
            if yawned:
                await asyncio.sleep(animation.YAWN_S)
            for h in sleepy:
                if self.asleep and h in self.heads.values():
                    self._pose(h, "asleep", force=True)
        if sleepy:
            self._task(settle())

    def _wake(self):
        """Eyes open, with a look round on LED eyes that can."""
        alert = [h for h in self.heads.values() if h.drive and h.can("scanner") and not h.noisy("eyes")]
        self._eyes_all("open", but=alert)
        for h in alert:
            self._pose(h, "scanner", animation.SCANNER_MS, force=True)

    def _idle(self, now: float):
        """Awake and nobody talking: now and then an LED head does something
        with its eyes (animation.IDLE_POSES)."""
        busy = self.speaking or self.turn or self._someone_talking()
        for h in self.heads.values():
            if not h.drive:
                continue
            if busy:
                h.next_idle = max(h.next_idle, now + animation.IDLE_EVERY_S[0] / 2)
                continue
            if now < h.next_idle:
                continue
            poses = [(p, ms) for p, ms in animation.IDLE_POSES if h.can(p)]
            if not poses:
                h.next_idle = now + animation.IDLE_EVERY_S[1]
            elif self._pose(h, *random.choice(poses)):
                h.next_idle = now + random.uniform(*animation.IDLE_EVERY_S)

    def _someone_talking(self) -> bool:
        return any(h.endpointer.in_speech for h in self.ears())

    async def _converse(self, turn: Turn):
        """Plays `turn`, then lets the heads answer each other while conversation
        mode is on, until the line limit or a person cuts in. Each next line is
        made while the current one is still playing."""
        ctx = {"lines": 0, "bonus": False, "answers": 0}
        self.wrapping = False  # a wrap-up was for whatever was going on before
        try:
            while turn:
                if turn is self.person:
                    self.person = None  # being answered now
                prepared: dict = {}
                said = await self._play(turn, lambda said: prepared.update(
                    next=None if self.planning else self._decide_next(turn, said, ctx)))
                if self.wrapping and not self.scene:
                    if prepared.get("next"):
                        prepared["next"].cancel()
                    break
                if turn.stop_scene:
                    self.scene_ending = True

                # Scenes: the "places" line has played; start once the plan is in.
                if self.planning:
                    turn = await self._open_scene()
                    continue
                upcoming = prepared["next"] if "next" in prepared else self._decide_next(turn, said, ctx)
                if upcoming is None or not await self._gap(upcoming):
                    break
                turn = upcoming
        finally:
            self.wrapping = False
            self.speaking = False
            self._listen_after()

    def _decide_next(self, turn: Turn, said: str, ctx: dict) -> Turn | None:
        """Who speaks after `turn` said `said`, and their line, already being
        made; None to stop and wait for a person."""
        if self.script_show:
            return self._script_next(turn, said)
        if self.scene:
            return self._scene_next(turn, said)
        if self.interview:
            return self._interview_next(turn, said)
        if not said:
            return None
        if turn.unison or (turn.deep and not turn.hand_over):
            # A chorus, a story or a thought-through answer is the last word:
            # the heads wait for a person (unless they asked them to carry on).
            return None
        ctx["lines"] += 1
        if turn.heard and turn.hand_over:
            # "Interview each other": the floor is theirs, as if no person had
            # spoken, till max_lines or someone cuts in.
            log.info("%r hands the floor to the heads", turn.heard)
            ctx.update(person=None, handed_over=True, unanswered=set())
        elif turn.heard:
            self.handed_over_at = 0.0  # something new from them
            # A person spoke: it's their conversation. Asked for something, one
            # more head may respond to it (not to the usual banter note: a
            # random improv move buried "interview Max"); asked a head by
            # name, or just "yeah", the floor goes straight back to them.
            ctx["person"], ctx["after_person"], ctx["handed_over"] = turn.heard, 0, False
            asking = len(turn.heard.split()) >= 3 or "?" in turn.heard
            ctx["follow_ups"] = PERSON_FOLLOW_UPS if asking and not self.named(turn.heard) else 0
            ctx["unanswered"] = (set(self.heads.values()) if TO_ALL.search(turn.heard) else set())
        unanswered = ctx.get("unanswered", set())
        unanswered.discard(turn.responder)
        unanswered &= set(self.heads.values())  # minus any that went away
        settings = self.ai.settings.values
        if unanswered:
            nxt = min(unanswered, key=lambda h: h.last_spoke)
            log.info("%s answers too: the request was for everyone", self.name(nxt))
            return Turn(self, responder=nxt, pending=[(None, (
                "[Private note for your next line: the person asked all of you. Answer it yourself, "
                "in your own way; don't repeat what the others said.]"))])
        last = self.name(turn.responder)
        if "?" in said:
            # Questions to heads by name: each of them answers, in the order
            # asked. With only the next speaker told, Browser Theo asking Alex,
            # Ivy and Max a question each got one answer (and Alex, told to
            # answer the person, took over the asking).
            # Not a head of the same name: Marco saying "It's-a me, Marco!"
            # had the other Marco (a stage face) answer what he asked the person.
            new = [(h, last) for h in self.named(said) if self.name(h) != last]
            ctx["asked"] = new + [a for a in ctx.get("asked", []) if a[0] not in {h for h, _ in new}]
        live = set(self.heads.values())
        queue = ctx["asked"] = [a for a in ctx.get("asked", []) if a[0] is not turn.responder and a[0] in live]
        # With a person in it, one head answering another is the most the
        # heads go on between themselves.
        if queue and settings["conversation"] and ctx["answers"] < (1 if ctx.get("person") else 2 * len(live)):
            nxt, asker = queue.pop(0)
            ctx["answers"] += 1
            me = self.name(nxt)
            log.info("%s answers what %s asked them", me, asker)
            return Turn(self, responder=nxt, pending=[(None, (
                f"[Private note for your next line: you are {me}, and {asker} just asked you, {me}, a "
                f"question by name. Answer that question yourself, in your own way; don't answer the "
                f"questions meant for the others, and don't ask {me} anything.]"))])
        nxt = self._next_speaker(turn.responder, said)
        if not (settings["conversation"] and nxt):
            return None
        if ctx.get("person") and ctx["after_person"] >= ctx["follow_ups"]:
            log.info("back to the person")
            return None
        # A question naming them, or with just two heads, one that can only be
        # for them ("First question: what was going through your head...?").
        asked = "?" in said and (self.name(nxt).lower() in said.lower() or len(live) == 2)
        if ctx["lines"] >= settings["max_lines"]:
            # Never stop on a question to someone: they get to answer it.
            if asked and not ctx["bonus"]:
                ctx["bonus"] = True
                log.info("%s was asked a question, so they answer it before the heads stop",
                         self.name(nxt))
            else:
                return None
        note = banter = BANTER_NOTE.format(last=last)
        if ctx.get("handed_over"):
            self.handed_over_at = time.monotonic()
            note = HANDED_OVER_NOTE.format(last=last)
        elif ctx.get("person"):
            ctx["after_person"] += 1
            # Not quoting their words: heads read them straight back out.
            note = (f"Respond to what the person last said: add your own take on it, "
                    f"or react to {last}'s answer to it.")
        # Asked something by name: they answer. Otherwise chattiness (0..100)
        # decides: at 0 they stop, at 100 they carry on (to max_lines); between,
        # the small model says whether the line calls for an answer, and
        # chattiness sets the odds of going with a "yes" (below 50) or of
        # carrying on anyway after a "no" (above 50).
        judge = None
        if not asked:
            chat = settings.get("chattiness", 30) / 100
            if chat <= 0:
                return None
            if ctx.get("handed_over"):
                pass  # they were asked to keep going: no judge
            elif ctx.get("person"):
                # After a person: another head only if the line calls for it.
                judge = (list(self.recent), min(chat * 2, 1), 0.0)
            elif chat < 1:
                judge = (list(self.recent), min(chat * 2, 1), max(chat * 2 - 1, 0))
        if ctx["bonus"]:
            note = "Answer the question you were just asked."
        elif (note is banter and len(self.heads) > 1 and not turn.unison
              and random.random() < UNISON_CHANCE):
            # Only on ordinary banter, not when answering a person or a question.
            log.info("%s leads everyone in unison", self.name(nxt))
            return Turn(self, responder=nxt, unison=True, judge=judge,
                        pending=[(None, UNISON_EMPHASIS_NOTE.format(last=last))])
        log.info("%s's note: %s", self.name(nxt), note[:60])
        return Turn(self, responder=nxt, judge=judge,
                    pending=[(None, f"[Private note for your next line: {note}]")])

    async def _gap(self, upcoming: Turn) -> bool:
        """The pause before `upcoming` plays, with mics on. False if a person
        said something real in it (they get answered next, and `upcoming` is
        dropped)."""
        if self.script_show and upcoming.script_show is self.script_show:
            # A script's next line: no cutting in (Stop, or saying "stop", still works).
            await asyncio.sleep(SCRIPT_GAP_S)
            return True
        self._listen_after()
        await asyncio.sleep(ECHO_TAIL_S + GAP_S)
        if await self._person_spoke():
            log.info("a person cut in; the heads stop to listen")
            upcoming.cancel()
            return False
        return True

    # --- Scenes ---

    def plan_scene(self, request: str):
        """Starts planning a scene from `request` (on the event loop)."""
        if self.planning or self.scene:
            return
        settings = self.ai.settings
        cast = [(self.name(h), self.ai.persona_bio(settings.prompt(settings.head(h.device_id)["persona"])))
                for h in self.heads.values()]
        log.info("planning a scene: %r", request)
        self.planning = asyncio.create_task(asyncio.to_thread(self.ai.plan_scene, request, cast))

    def _head_named(self, name: str) -> Head | None:
        return next((h for h in self.heads.values() if self.name(h) == name), None)

    def _scene_turn(self, head: Head, note: str) -> Turn:
        return Turn(self, responder=head, pending=[(None, scene_note(self.scene, self.name(head), note))])

    async def _open_scene(self) -> Turn | None:
        """Waits for the plan, then returns the scene's first line."""
        try:
            scene = await self.planning
        except Exception as e:
            log.warning("couldn't plan the scene: %s", e)
            return None
        finally:
            self.planning = None
        scene.update(beat=0, beat_lines=0, lines=0, curtain=False)
        self.scene, self.scene_ending = scene, False
        log.info("scene: %r. %s", scene["title"], "; ".join(
            f"{n} as {r['character']}" for n, r in scene["roles"].items()))
        first = scene["beats"][0]
        head = self._head_named(first["lead"]) or next(iter(self.heads.values()), None)
        return head and self._scene_turn(head, f"Open the scene. Beat 1 of {len(scene['beats'])}: {first['what']}")

    def _scene_next(self, turn: Turn | None, said: str) -> Turn | None:
        """The scene's next line: the beat's lead, then someone answering, beat
        by beat; then the curtain; None once the curtain has been said."""
        scene = self.scene
        if scene["curtain"]:
            self._end_scene()
            return None
        beats = scene["beats"]
        if said:
            scene["lines"] += 1
            scene["beat_lines"] += 1
            if scene["beat_lines"] >= LINES_PER_BEAT:
                scene["beat"] += 1
                scene["beat_lines"] = 0
        too_long = scene["lines"] >= len(beats) * LINES_PER_BEAT + 4
        if self.scene_ending or scene["beat"] >= len(beats) or too_long:
            scene["curtain"] = True
            last = turn.responder if turn else None
            head = min((h for h in self.heads.values() if h is not last),
                       key=lambda h: h.last_spoke, default=last)
            log.info("scene: curtain (%s)", "cut" if self.scene_ending else "the end")
            return head and Turn(self, responder=head, pending=[(None, CURTAIN_NOTE)])
        beat = beats[scene["beat"]]
        last = turn.responder if turn else None
        head = self._head_named(beat["lead"]) if scene["beat_lines"] == 0 else None
        if head is None or head is last:
            # Never the same head twice in a row, even across beats.
            head = self._next_speaker(last, said) if last else None
        head = head or next(iter(self.heads.values()), None)
        return head and self._scene_turn(head, f"Beat {scene['beat'] + 1} of {len(beats)}: {beat['what']}")

    def _end_scene(self):
        title = self.scene["title"]
        log.info("scene over: %r", title)
        self.scene, self.scene_ending = None, False
        for head in self.heads.values():
            head.brain.hear(None, f'[The scene "{title}" is over. You are yourselves again.]')

    def scene_status(self) -> dict | None:
        if self.planning:
            return {"planning": True}
        if not self.scene:
            return None
        sc = self.scene
        return {"title": sc["title"], "setting": sc["setting"], "roles": sc["roles"],
                "beat": min(sc["beat"] + 1, len(sc["beats"])), "beats": len(sc["beats"])}

    # --- Interview mode (interview.py) ---

    async def start_interview(self, demo: bool | None = None) -> str:
        """From the page: the host opens the show. Whatever the heads are saying
        is cut off. Returns why it can't start ("" when it has)."""
        heads = list(self.heads.values())
        if len(heads) < 2:
            return "an interview needs two heads in the room at least: a host and a guest"
        if self.paused:
            return "the heads are paused"
        if self.scene or self.planning or self.interview or self.script_show:
            return "a scene, interview or script is already on: end it first"
        settings = self.ai.settings
        try:
            config = interview.load(settings.base / "interview.json")
        except (ValueError, OSError) as e:
            return str(e)
        who = {h: settings.head(h.device_id) for h in heads}
        want = config["host"].get("character")
        host = next((h for h in heads if want and who[h]["character"] == want), None)
        if want and host is None:
            return f"the host ({want}) isn't in the room: put them on the stage or on a head"
        host = host or heads[0]
        voice = config["host"].get("voice") or ""
        if voice and not (settings.voices_dir / f"{voice}.wav").exists():
            return f"interview.json: there's no voice called {voice!r}"
        # Guests in the order of their cards (guest1, guest2...), then any others.
        order = [c.get("character") for c in config.get("guests") or []]
        guests = sorted((h for h in heads if h is not host),
                        key=lambda h: order.index(who[h]["character"]) if who[h]["character"] in order else len(order))
        demo = bool(config.get("demo") if demo is None else demo)
        await self._cut_off("the interview")
        self.interview = interview.Interview(config, self.name(host), [(self.name(h), who[h]["character"]) for h in guests],
                                             demo, settings.base / "interview-log.jsonl")
        self.interview_voice, self.interview_fails = voice, 0
        self.prepare_fillers()  # the host's listening reactions, if they aren't ready yet
        log.info("interview%s: %s hosts %s", " (demo)" if demo else "", self.name(host),
                 ", ".join(g["name"] for g in self.interview.guests))
        self.talking = self._task(self._converse(self._host_turn()))
        return ""

    async def end_interview(self) -> bool:
        """From the page: the host signs off next (now, if nobody's talking)."""
        if not self.interview:
            return False
        self.interview.skip_to_end()
        log.info("interview: ending; the host signs off next")
        if not self.busy():
            self.talking = self._task(self._converse(self._host_turn()))
        return True

    def interview_status(self) -> dict | None:
        return self.interview.status() if self.interview else None

    def direct_interview(self, to: str, text: str = "", keep: bool = False, call_next: bool = False) -> str:
        """From the page while the show runs: a note for the host, a guest or
        everyone (Interview.direct), or who the host calls on next. Taken at
        the next line it reaches, so it never cuts anyone off."""
        if not self.interview:
            raise ValueError("no interview is on")
        return self.interview.direct(to, text, keep, call_next)

    def _end_interview(self, why: str):
        log.info("interview over (%s)", why)
        self.interview = None
        for head in self.heads.values():
            head.brain.hear(None, "[The interview show is over. Back to normal.]")

    def _interview_host(self) -> Head | None:
        return self._head_named(self.interview.host_head) if self.interview else None

    def _host_turn(self, heard: str = "", silent: bool = False) -> Turn | None:
        host = self._interview_host()
        return host and Turn(self, responder=host, voice_name=self.interview_voice,
                             compose=lambda turn: self._compose_host(turn, heard, silent))

    def _compose_host(self, turn: Turn, heard: str = "", silent: bool = False) -> str:
        """On the worker thread: the host's JSON, put into the show; returns the
        line to say ("" if there's none)."""
        show = self.interview
        if not show or show.over:
            return ""
        note = show.host_note(heard, " ".join(turn.answer), silent)
        n = show.drafts() if hasattr(self.ai, "pick_funniest") else 1
        for attempt in range(2):
            replies = host_drafts(turn.responder.brain, note, n, self.ai.is_rate_limit)
            if replies:
                break
            log.warning("interview: the host's reply failed%s", "; trying again" if not attempt else "")
        else:
            return ""
        if self.interview is not show or turn.cancelled.is_set():
            return ""  # stopped meanwhile
        reply = replies[0]
        if len(replies) > 1:
            host = show.config["host"]
            lines = [interview.trim(str(r.get("line") or ""), host.get("max_sentences", 3), host.get("max_words", 35))
                     for r in replies]
            t = time.monotonic()
            best, why = self.ai.pick_funniest(show.host, show.judge_goal(), lines, list(self.recent),
                                              [g["name"] for g in show.guests])
            log.info("interview: picked draft %d of %d (%.1fs)%s", best + 1, len(lines), time.monotonic() - t,
                     f": {why}" if why else "")
            show.log_drafts(lines, best, why)
            reply = replies[best]
            if self.interview is not show or turn.cancelled.is_set():
                return ""
        out = show.apply_host(reply)
        turn.interview_next = out["next"]
        if out.get("reaction"):
            turn.loop.call_soon_threadsafe(self._react, turn.responder, out["reaction"])
        return out["line"]

    def interview_heard(self, turn: Turn, cut: bool):
        """On a person's turn's worker: the host answers them (a visitor's
        answer in demo mode, or anyone cutting in)."""
        show = self.interview
        if cut:
            log.info("heard %r: the host signs off", turn.heard)
            show.skip_to_end()
        show.heard_visitor()
        heard = "" if cut else turn.heard
        turn.responder = self._interview_host()
        turn.voice_name = self.interview_voice
        turn.compose = lambda t: self._compose_host(t, heard)

    def _listener_reactions(self, turn: Turn, said: str):
        """The heads not talking react to `said` as it plays (a laugh, an "mm"),
        as the small model picks for each (pipeline.pick_reactions), asked on a
        thread now that the line's text is final. In an interview the host
        picks its own with its next move (_compose_host), so it's left out of
        reactions to a guest."""
        settings = self.ai.settings
        if (not settings.values.get("reactions", True) or turn.unison or turn.relay or turn.deep or self.scene
                or self.script_show or not hasattr(self.ai, "pick_reactions")):
            return
        speaker = turn.responder
        listeners = [h for h in self.heads.values() if h is not speaker]
        show = ""
        if self.interview:
            if not self.interview.config.get("reactions", True):
                return
            host = self._interview_host()
            if speaker is not host:
                listeners = [h for h in listeners if h is not host]
            show = f"an interview show hosted by {self.interview.host}"
        if not listeners or not speaker:
            return
        who = [(self.name(h), self.ai.persona_bio(settings.prompt(settings.head(h.device_id)["persona"]), 120))
               for h in listeners]
        recent = list(self.recent)[:-1]  # the line itself is the last one
        loop = asyncio.get_running_loop()

        def ask():
            picks = self.ai.pick_reactions(self.name(speaker), said, who, recent, show)
            heard = []
            for h in listeners:
                kind = interview.reaction_kind(picks.get(self.name(h)))
                if not kind:
                    continue
                kept = random.random() < interview.REACTION_KEEP[kind]
                heard.append(f"{self.name(h)} {kind}" + ("" if kept else " (skipped)"))
                if kept:
                    loop.call_soon_threadsafe(self._react, h, kind, turn)
            log.info("listening to %s: %s", self.name(speaker), ", ".join(heard) or "no reactions")
        threading.Thread(target=ask, daemon=True, name="reactions").start()

    def _react(self, head: Head, kind: str, playing: Turn | None = None):
        """Passive listening: `head` makes a small sound (a laugh, an "mm",
        interview.REACTIONS) while the line `playing` (by default the one
        playing now) is still being said: at a sentence break in it, or over
        its end for a laugh. Two at most per line, never on top of each other."""
        playing = playing or self.current
        if not playing or playing.responder is head or playing.unison or not playing.started_at \
                or not playing.durations or playing.cancelled.is_set():
            return  # that line's over, or isn't one to react to
        if playing.reacts is not None and len(playing.reacts) >= MAX_REACTIONS:
            return
        settings = self.ai.settings
        own = self.interview_voice if self.interview and head is self._interview_host() else ""
        voice = settings.voice_kwargs(own or settings.head(head.device_id)["voice"])
        made = [(p, pcm) for p in interview.REACTIONS[kind] if (pcm := self.ready_line(voice, p))]
        if not made:
            log.info("%s would react (%s), but those lines aren't rendered yet", self.name(head), kind)
            return
        phrase, pcm = random.choice(made)
        at, now = reaction_time(kind, playing.durations, time.monotonic() - playing.started_at)
        if at is None:
            log.info("%s's reaction (%s) came too late", self.name(head), kind)
            return
        if playing.reacts is not None:
            # Not on top of another listener's.
            seconds = len(pcm) / 2 / self.ai.tts_rate
            while any(abs(at - t) < REACT_APART_S for t in playing.reacts):
                at += REACT_APART_S
            if at > sum(playing.durations) + REACT_GAP_S + seconds:
                return
            playing.reacts.append(at)
        if self.reactions is None:
            self.reactions = {}
        self.reactions[head] = self._task(self._play_reaction(head, phrase, pcm, at - now, playing))

    async def _play_reaction(self, head: Head, phrase: str, pcm: bytes, delay: float, playing: Turn):
        await asyncio.sleep(delay)
        if playing.cancelled.is_set() or self.paused:
            return
        seconds = len(pcm) / 2 / self.ai.tts_rate
        self.deaf_until = max(self.deaf_until, time.monotonic() + seconds + ECHO_TAIL_S)
        log.info("%s reacts: %s", self.name(head), phrase)
        try:
            reply = self.reply_stream(head)
            await reply.begin()
            await reply.write(pcm, self.cue(head, phrase))
            await reply.end()
            await asyncio.sleep(seconds)  # while it plays
        except ConnectionClosed:
            pass

    def _guest_turn(self, head: Head, guest: dict) -> Turn:
        return Turn(self, responder=head, pending=[(None, self.interview.guest_note(guest))],
                    sentences=self.interview.config.get("guest_max_sentences", 2))

    def _interview_next(self, turn: Turn, said: str) -> Turn | None:
        """After every guest line, the host; after the host, whoever they
        called on (or the visitor, by mic, in demo mode); None when it's over."""
        show = self.interview
        host = self._interview_host()
        if host is None:
            self._end_interview("the host left")
            return None
        if turn.compose or turn.responder is host:
            if not said:
                self.interview_fails += 1
                if show.over or self.interview_fails > 2:
                    self._end_interview("signed off" if show.over else "the host had nothing to say")
                    return None
                return self._host_turn()
            self.interview_fails = 0
            if show.over:
                self._end_interview("signed off")
                return None
            nxt = turn.interview_next
            if nxt == interview.VISITOR:
                self._wait_for_visitor(show)
                return None
            head = self._head_named(nxt["head"]) if isinstance(nxt, dict) else None
            if head is None or head is host:
                return self._host_turn()  # that guest has gone
            return self._guest_turn(head, nxt)
        guest = next((g for g in show.guests if g["head"] == self.name(turn.responder)), None)
        if guest and said:
            show.guest_said(guest, said)
        return self._host_turn()

    def _wait_for_visitor(self, show: "interview.Interview"):
        """Demo mode: the host asked the visitor something. Their answer comes
        in as an ordinary person's turn (interview_heard); if none comes, the
        host makes a joke of it and carries on."""
        log.info("interview: waiting for the visitor to answer")

        async def shy():
            # From when the question has been said, not when it was written.
            while self.busy() and self.interview is show:
                await asyncio.sleep(0.2)
            await asyncio.sleep(show.config.get("visitor_wait_s", 20))
            if self.interview is show and show.waiting_since and not self.busy() and not self.person:
                show.heard_visitor()
                log.info("interview: the visitor didn't answer; the host carries on")
                self.talking = self._task(self._converse(self._host_turn(silent=True)))
        self._task(shy())

    # --- Script mode (script.py) ---

    def _cast_heads(self) -> list[tuple[str, str]]:
        settings = self.ai.settings
        return [(self.name(h), settings.head(h.device_id)["character"]) for h in self.heads.values()]

    async def cast_script(self, text: str) -> dict:
        """From the page: the script's roles and who'd play each (script.auto_cast,
        with the chat model matching roles to the heads' characters).
        ValueError if it isn't a script."""
        lines = scripts.parse(text)
        return {"roles": [{"role": r.name, "lines": r.lines, "words": r.words} for r in scripts.roles(lines)],
                "cast": await self._auto_cast(lines), "heads": [self.name(h) for h in self.heads.values()]}

    async def _auto_cast(self, lines: list) -> dict:
        heads = self._cast_heads()
        picks = None
        ask = getattr(self.ai, "cast_script", None)
        all_roles = scripts.roles(lines)
        if ask and heads and set(scripts.named_cast([r.name for r in all_roles], heads)) != {r.name for r in all_roles}:
            settings = self.ai.settings
            bios = [(self.name(h), self.ai.persona_bio(settings.prompt(settings.head(h.device_id)["persona"]), 160))
                    for h in self.heads.values()]
            picks = await asyncio.to_thread(ask, [(r.name, r.sample) for r in all_roles], bios)
        return scripts.auto_cast(lines, heads, picks)

    async def start_script(self, text: str, cast: dict | None = None, title: str = "") -> str:
        """From the page: the heads act out `text` (script.parse). `cast`:
        {role: head name or "human"}; roles left out are cast automatically.
        Whatever the heads are saying is cut off. Returns why it can't start
        ("" when it has)."""
        if not self.heads:
            return "nobody's in the room: connect a head, or open a stage window with someone on stage"
        if self.paused:
            return "the heads are paused"
        if self.scene or self.planning or self.interview or self.script_show:
            return "a scene, interview or script is already on: end it first"
        try:
            lines = scripts.parse(text)
            given = scripts.check_cast(lines, cast or {}, [self.name(h) for h in self.heads.values()])
        except ValueError as e:
            return str(e)
        roles = {r.name for r in scripts.roles(lines)}
        full = given if set(given) >= roles else {**(await self._auto_cast(lines)), **given}
        if all(who == scripts.HUMAN for who in full.values()):
            return "every role is cast to a human: give the heads something to say"
        await self._cut_off("the script")
        self.script_show = scripts.Show(lines, full, title.strip()[:80],
                                        self.ai.settings.base / "script-log.jsonl")
        self.script_ready = None
        log.info("script%s: %d lines. %s", f" {title!r}" if title else "", len(lines),
                 "; ".join(f"{who} as {role}" for role, who in full.items()))
        first = self._script_line()
        if first:
            self.talking = self._task(self._converse(first))
        return ""

    async def end_script(self) -> bool:
        """From the page: stop acting it out, now."""
        if not self.script_show:
            return False
        self._end_script("ended")
        await self._cut_off("the end of the script")
        return True

    async def script_cue(self) -> bool:
        """From the page: the human's line is said (or skipped), or a stalled
        show carries on. False if there's nothing to move on from."""
        show = self.script_show
        if not show or self.busy():
            return False
        if show.is_human(show.current()):
            show.skip()
        turn = self._script_line()
        if turn:
            self.talking = self._task(self._converse(turn))
        return True

    def script_status(self) -> dict | None:
        if not self.script_show:
            return None
        playing = self.current if isinstance(self.current, Turn) and self.current.script_show else None
        return {**self.script_show.status(),
                "playing": playing and {"who": self.name(playing.responder), "line_no": playing.script_index + 1,
                                        "role": self.script_show.lines[playing.script_index].role}}

    def _end_script(self, why: str):
        show = self.script_show
        if not show:
            return
        log.info("script over (%s) at line %d of %d", why, min(show.pos + 1, len(show.lines)), len(show.lines))
        show.over = True
        if self.script_ready:
            self.script_ready.cancel()
        self.script_show = self.script_ready = None
        for head in self.heads.values():
            head.brain.hear(None, "[The script is over. You are yourselves again.]")

    def script_heard(self, turn: Turn, cut: bool):
        """On a person's turn's worker, during a script: "cut" ends it; else,
        if it's a human's line to say, note which (_script_next counts it, on
        the loop, once the turn's gone through). Anything else is ignored."""
        show = self.script_show
        if cut:
            log.info("heard %r: ending the script", turn.heard)
            turn.loop.call_soon_threadsafe(lambda: asyncio.ensure_future(self.end_script()))
            return
        if show and show.is_human(show.current()):
            turn.script_show, turn.script_for = show, show.pos
            log.info("heard %r for %s's line", turn.heard, show.current().role)
        else:
            log.info("ignoring %r (the heads are acting out a script)", turn.heard)

    def _script_next(self, turn: Turn, said: str) -> Turn | None:
        """After a line of the script: the next one (None at a human's line, or the end)."""
        show = self.script_show
        if turn.script_show is not show:
            return None  # not this show's
        if turn.script_index is not None:
            show.said(turn.script_index, said, self.name(turn.responder) if turn.responder else "")
        elif turn.script_for is not None and turn.script_for == show.pos and turn.heard:
            if not show.heard(turn.heard):
                log.info("script: that's part of %s's line; waiting for the rest", show.current().role)
                self._task(self._script_rest(show, show.partial_at))
                return None
        else:
            return None
        return self._script_line()

    async def _script_rest(self, show, since: float):
        """A person said part of their line and stopped: once it's quiet for a
        while (script.HUMAN_PAUSE_S), the heads carry on anyway."""
        while True:
            await asyncio.sleep(0.5)
            if self.script_show is not show or show.partial_at != since:
                return  # over, or they said more
            if self.busy() or self.person or self._someone_talking():
                continue
            if time.monotonic() - since >= scripts.HUMAN_PAUSE_S:
                break
        log.info("script: carrying on after %r", show.partial)
        show.said(show.pos, show.partial, scripts.HUMAN)
        turn = self._script_line()
        if turn:
            self.talking = self._task(self._converse(turn))

    def _script_line(self) -> Turn | None:
        """The script's line at its `pos`, being made; None if it's a human's
        (the line after it is made meanwhile) or the script is over."""
        show = self.script_show
        if not show:
            return None
        line = show.current()
        if line is None:
            self._end_script("the end")
            return None
        if show.is_human(line):
            log.info("script: line %d is the human's, as %s: %r", show.pos + 1, line.role, line.text[:80])
            after = show.pos + 1
            if (after < len(show.lines) and not show.is_human(show.lines[after])
                    and not (self.script_ready and self.script_ready.script_index == after)):
                self.script_ready = self._script_turn(after)
            return None
        return self._script_turn(show.pos)

    def _script_turn(self, index: int) -> Turn | None:
        show = self.script_show
        ready = self.script_ready
        if ready and ready.script_show is show and ready.script_index == index and not ready.cancelled.is_set():
            self.script_ready = None
            return ready
        line = show.lines[index]
        head = self._head_named(show.player(line))
        if head is None:
            # Its head has gone: whoever's been quiet longest reads it.
            head = min(self.heads.values(), key=lambda h: h.last_spoke, default=None)
            if head is None:
                self._end_script("nobody's left to say it")
                return None
            log.info("script: %s isn't here; %s reads %s's line", show.player(line), self.name(head), line.role)
        turn = Turn(self, responder=head, script=line.text)
        turn.scripted, turn.script_show, turn.script_index = True, show, index
        return turn

    def _listen_after(self):
        """Mics on again once the room's echo has died down (and any listening
        reaction has finished: a laugh in the gap isn't a person cutting in)."""
        self.deaf_until = max(self.deaf_until, time.monotonic() + ECHO_TAIL_S)
        for h in self.ears():
            h.endpointer.reset()
            h.ear.clear()

    # --- "Stop please" while a head is talking ---

    def _listen_for_stop(self, head: Head, pcm: bytes):
        """Called with mic audio from a head that isn't talking while another
        is. Every so often, transcribes the last couple of seconds (locally,
        so it's free) and stops everyone on "stop please"."""
        if not self.ai.local_stt:
            return  # every check would be a Cohere API call
        samples = array.array("h", pcm)
        mean = sum(samples) / len(samples) if samples else 0
        loud = math.sqrt(sum((x - mean) ** 2 for x in samples) / len(samples)) > EAR_LOUD if samples else False
        head.ear.append((pcm, loud))
        now = time.monotonic()
        if head.ear_busy or now < head.ear_next or not any(l for _, l in head.ear):
            return
        head.ear_next = now + EAR_EVERY_S
        head.ear_busy = True
        audio = b"".join(p for p, _ in head.ear)
        speaking = self.current
        line = " ".join(speaking.answer) if speaking else ""

        async def check():
            try:
                text = await asyncio.to_thread(self.ai.transcribe.raw, audio, head.mic_rate)
                if not self.ai.is_stop_command(text) or not self.speaking:
                    return
                if self.ai.is_stop_command(line):
                    log.info("ignoring %r: it's the head's own line", text)
                    return
                log.info("heard %r while a head was talking: stopping", text)
                await self.stop()
            except Exception as e:
                log.warning("stop listening failed: %s", e)
            finally:
                head.ear_busy = False
        asyncio.create_task(check())

    # --- Room calibration ---

    def _use_mic_level(self, head: Head):
        """The start threshold Calibrate room found for this head, if any."""
        level = self.ai.settings.values["heads"].get(head.device_id, {}).get("mic_level")
        head.endpointer.min_level = level or self.args.min_level

    async def listen_room(self) -> dict[str, int]:
        """Calibrate room: listens to the room as it is for ROOM_LISTEN_S and
        sets each head's start threshold above the loudest of it (but never
        below --min-level). Returns {head name: threshold}."""
        if self.busy() or self.measuring or not self.heads:
            return {}
        heads = list(self.heads.values())
        for head in heads:
            head.endpointer.heard = []
            head.endpointer.reset()
        self.measuring = True
        try:
            await asyncio.sleep(ROOM_LISTEN_S)
        finally:
            self.measuring = False
        found = {}
        for head in heads:
            levels, head.endpointer.heard = sorted(head.endpointer.heard or []), None
            head.endpointer.reset()
            if not head.device_id or len(levels) < 10:
                continue  # it sent next to nothing (gone, or its mic is gated)
            loud = levels[int(len(levels) * 0.95)]
            level = int(min(max(self.args.min_level, loud * ROOM_MARGIN), ROOM_MAX_LEVEL))
            self.ai.settings.set_mic_level(head.device_id, level)
            self._use_mic_level(head)
            found[self.name(head)] = level
            log.info("room calibration: %s hears up to %.0f (95th percentile of %d frames); speech starts above %d",
                     self.name(head), loud, len(levels), level)
        return found

    def _got_calibration(self, head: Head, calibration: dict | None):
        head.calibration = animation.parse_calibration(calibration)
        if head.calibration and head.calibration["saved"]:
            self.ai.settings.backup_calibration(head.device_id, animation.calibration_values(head.calibration))

    # --- Fillers ---

    @staticmethod
    def _voice_key(voice: dict) -> tuple:
        return tuple(sorted((k, str(v)) for k, v in voice.items()))

    def _line_path(self, voice: dict, phrase: str) -> Path:
        """Where `phrase` in `voice` is kept: a new name whenever anything that
        changes the sound does (the clip re-recorded, steps, loudness, the TTS)."""
        ref = voice.get("ref_audio")
        clip = os.path.getmtime(ref) if ref and os.path.exists(ref) else 0
        key = json.dumps([phrase, self._voice_key(voice), clip, type(self.ai.voice).__name__])
        return LINE_CACHE / (hashlib.sha1(key.encode()).hexdigest() + ".pcm")

    def _chorus_voices(self, heads: list[Head], voice: str | None = None) -> dict[tuple, dict]:
        """The voices of `heads` (or all in `voice`) for a chorus, in a set order:
        the first sets the timing (relay.takes), so the same heads make the same track."""
        settings = self.ai.settings
        kwargs = {}
        for head in heads:
            kw = settings.voice_kwargs(voice if voice is not None else settings.head(head.device_id)["voice"])
            kwargs[self._voice_key(kw)] = kw
        return dict(sorted(kwargs.items()))

    def _chorus_path(self, kwargs: dict[tuple, dict], text: str) -> Path:
        """Where `text` said together by `kwargs` (_chorus_voices) is kept."""
        key = json.dumps([text, [self._line_path(kw, "").name for kw in kwargs.values()]])
        return LINE_CACHE / ("chorus-" + hashlib.sha1(key.encode()).hexdigest() + ".pcm")

    def _chorus(self, text: str, kwargs: dict[tuple, dict]) -> bytes:
        """`text` said together by `kwargs` (relay.chorus): from the disk cache, or
        rendered and kept. Called in a worker thread."""
        path = self._chorus_path(kwargs, text)
        try:
            pcm = path.read_bytes()
            os.utime(path)
            return pcm
        except FileNotFoundError:
            pass
        render = lambda key, t, duration=None: self.ai.voice.speak(t, duration=duration, **kwargs[key])
        pcm = relay.chorus(text, list(kwargs), render, self.ai.tts_rate)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(pcm)
        tmp.replace(path)
        return pcm

    def _prune_line_cache(self):
        cutoff = time.time() - LINE_CACHE_DAYS * 86400
        for path in LINE_CACHE.glob("*.pcm") if LINE_CACHE.exists() else []:
            if path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)

    def _voices_to_prepare(self) -> list[dict]:
        """The voices fillers are wanted for: the connected heads' first, then
        the ones likely to connect (characters on the stage, and the physical
        heads' characters), so a stage window opening finds them ready."""
        settings = self.ai.settings
        devices = [h.device_id for h in list(self.heads.values())]
        devices += [c["device_id"] for c in settings.characters.on_stage()]
        devices += [d for d in settings.values["heads"] if not characters.stage_character(d)]
        names = [settings.head(device_id)["voice"] for device_id in devices]
        if self.interview_voice:
            names.insert(0, self.interview_voice)  # the interview host's, if it has its own
        voices = {}
        for name in names:
            voice = settings.voice_kwargs(name)
            voices.setdefault(self._voice_key(voice), voice)
        return list(voices.values())

    def prepare_fillers(self):
        """Makes the pre-rendered lines ready for every voice that may need them,
        in the background: from the disk cache, or rendered one at a time, the
        fillers before the rest (they start most replies), and only while no
        line is being made (a reply waiting for the GPU is a reply delayed)."""
        if self.filler_task and not self.filler_task.done():
            self.filler_task.add_done_callback(lambda _: self.prepare_fillers())
            return

        async def render():
            rendered = 0
            voices = self._voices_to_prepare()
            for group in (ALL_FILLERS, [ACK_LINE] + HELPER_ACKS + LOOKUP_LINES + COMPUTE_LINES + LOG_LINES + SHARE_LINES
                          + interview.ALL_REACTIONS):
                for voice in voices:
                    made = self.fillers.setdefault(self._voice_key(voice), {})
                    for phrase in group:
                        if phrase in made:
                            continue
                        path = self._line_path(voice, phrase)
                        try:
                            made[phrase] = path.read_bytes()
                            os.utime(path)
                            continue
                        except FileNotFoundError:
                            pass
                        while self.turns:
                            await asyncio.sleep(0.25)
                        pcm = await asyncio.to_thread(self.ai.voice.speak, phrase, **voice)
                        made[phrase] = pcm
                        rendered += 1
                        path.parent.mkdir(parents=True, exist_ok=True)
                        tmp = path.with_suffix(".tmp")
                        tmp.write_bytes(pcm)
                        tmp.replace(path)
            log.info("fillers ready for %d voice(s)%s", len(voices), f" ({rendered} lines rendered)" if rendered else "")
            # Then the soundboard, for whoever's in the room now (checked per
            # line: heads joining one by one shouldn't each get a full set).
            rendered = 0
            for phrase in BOARD_LINES:
                kwargs = self._chorus_voices(list(self.heads.values()))
                if len(self.heads) < 2 or self._chorus_path(kwargs, phrase).exists():
                    continue
                while self.turns:
                    await asyncio.sleep(0.25)
                await asyncio.to_thread(self._chorus, phrase, kwargs)
                rendered += 1
            if rendered:
                log.info("soundboard ready for %d heads (%d choruses rendered)", len(self.heads), rendered)
        self.filler_task = asyncio.create_task(render())

    def pick_filler(self, head: Head, voice: dict, kind: str = "question",
                    always: bool = False) -> tuple[str, bytes] | None:
        """A ready-made filler for `head` that fits `kind` (see FILLERS: as often
        as that says, or `always`), never the same one twice running. Called from
        a turn's worker thread."""
        made = self.fillers.get(self._voice_key(voice), {})
        chance, lines = FILLERS[kind]
        choices = [p for p in lines if p in made and p != head.last_filler]
        if not choices or (not always and random.random() > chance):
            return None
        phrase = random.choice(choices)
        head.last_filler = phrase
        return phrase, made[phrase]

    def ready_line(self, voice: dict, phrase: str) -> bytes | None:
        """`phrase` pre-rendered in `voice` (see prepare_fillers), if it's ready."""
        return self.fillers.get(self._voice_key(voice), {}).get(phrase)

    # --- Animation: the server moves the servos of heads that let it ---

    def _task_send(self, head: Head, msg: dict):
        async def send():
            try:
                await head.ws.send(json.dumps(msg))
            except ConnectionClosed:
                pass
        self._task(send())

    def _eye_noise_s(self, head: Head, pose: str, hold_ms: int = 0, there_and_back: bool = True) -> float:
        """How long the mics should ignore the room while `head`'s eyes go to
        `pose`: none for eyes that move silently."""
        if not head.noisy("eyes"):
            return 0.0
        cal = animation.calibration_values(head.calibration)
        travel = abs(cal.get(f"eyes_{pose}", 90) - cal.get("eyes_open", 0))
        return animation.move_noise_s(travel, hold_ms, there_and_back)

    @staticmethod
    def blinks_silently(head: Head | None) -> bool:
        """Can `head` blink as it talks without the mics hearing it?"""
        return bool(head and head.drive and head.can("blink") and not head.noisy("eyes"))

    def cue(self, head: Head, text: str) -> int:
        """The eye cue to send with `text` as `head` says it: surprised eyes on
        a surprising line, now and then."""
        now = time.monotonic()
        settings = self.ai.settings.values
        if not (head.drive and head.can("surprised") and settings.get("surprise") and animation.is_surprised(text)
                and now - head.last_surprise > animation.SURPRISE_COOLDOWN_S):
            return animation.CUE_NONE
        head.last_surprise = now
        # It plays a little later, once the audio ahead of it has; the other
        # heads' "stop please" ears ignore that stretch.
        noise = self._eye_noise_s(head, "surprised", 1500)
        if noise:
            self.motors_until = max(self.motors_until, now + 0.5 + noise)
        log.info("%s looks surprised: %r", self.name(head), text[:50])
        return animation.CUE_SURPRISED

    def _sync_blinks(self):
        """After a chorus: every driven head blinks together for a while
        (_animate), starting soon."""
        now = time.monotonic()
        self.sync_blinks_until = now + SYNC_BLINKS_S
        first = now + random.uniform(1, 2.5)
        for h in self.heads.values():
            h.next_blink = first

    async def _animate(self):
        """Blinks each driven head every blink_min_s..blink_max_s, one head at a
        time, never while a person is talking (the mics would hear it) and not
        at all while paused. Just after a chorus (_sync_blinks) they blink
        together instead; once that's over they're all due at once, and ripple
        apart."""
        while any(h.drive for h in self.heads.values()):
            await asyncio.sleep(0.1)
            now = time.monotonic()
            if self.speaking or self.turn or self._someone_talking():
                self.last_active = now
            # Wake when a head speaks (or a reply is on its way), not when a
            # person starts: the eyes moving would be in their recording.
            if self.asleep and (self.speaking or self.turn):
                self.asleep = False
                self._wake()
                log.info("eyes open")
            elif not self.asleep and not self.paused and now - self.last_active > SLEEP_AFTER_S \
                    and now >= self.motors_until and not self._someone_talking():
                self.asleep = True
                self._doze()
                log.info("nobody's said anything for %ds: eyes closed", SLEEP_AFTER_S)
            # Paused or asleep: the servos rest too.
            if self.paused or self.asleep:
                continue
            self._idle(now)
            # Eyes that move silently (LEDs, a face on a screen) blink whenever
            # they're due; noisy ones only when no mic needs the room quiet.
            quiet = not (now < self.motors_until or self.turn or self._someone_talking())
            driven = [h for h in self.heads.values() if h.drive and h.can("blink")]
            due = [h for h in driven if now >= h.next_blink and (quiet or not h.noisy("eyes"))]
            if not due:
                continue
            settings = self.ai.settings.values
            if now < self.sync_blinks_until:
                if not quiet:
                    continue  # together or not at all
                blinking = driven
                gaps = [random.uniform(*SYNC_BLINK_EVERY_S)] * len(blinking)
            else:
                # The silent ones each on their own timer; one noisy one at a time.
                noisy = [h for h in due if h.noisy("eyes")]
                blinking = [h for h in due if not h.noisy("eyes")]
                if noisy:
                    blinking.append(min(noisy, key=lambda h: h.next_blink))
                gaps = [random.uniform(settings["blink_min_s"], settings["blink_max_s"]) for _ in blinking]
            noise = max(self._eye_noise_s(h, "blink", animation.BLINK_MS) for h in blinking)
            if noise:
                self.motors_until = now + noise
            for head, gap in zip(blinking, gaps):
                head.next_blink = now + gap
                self._task_send(head, {"type": "eyes", "pose": "blink", "ms": animation.BLINK_MS})

    # --- Calibration (from the web page) ---

    def _head(self, device_id: str) -> Head:
        heads = self.find(device_id) if device_id else []
        if not heads:
            raise ValueError("that head isn't connected")
        if not (heads[0].calibration and heads[0].calibration["fields"]):
            raise ValueError("that head has nothing to calibrate (or its firmware is too old; flash it)")
        return heads[0]

    @staticmethod
    def _field(head: Head, key: str) -> dict:
        for f in head.calibration["fields"]:
            if f["key"] == key:
                return f
        raise ValueError(f"that head has no setting {key!r}")

    async def preview(self, device_id: str, key: str, value: int):
        """Shows one calibration setting on a head, live, while it's being set.
        Older firmware only knows "move this servo there"."""
        head = self._head(device_id)
        f = self._field(head, key)
        value = min(max(int(value), f["min"]), f["max"])
        if head.calibration["legacy"]:
            msg = {"type": "servo", "joint": f["part"], "angle": value}
        else:
            msg = {"type": "calibration_preview", "key": key, "value": value}
        await head.ws.send(json.dumps(msg))

    async def save_calibration(self, device_id: str, values: dict) -> dict:
        """Has the head store `values` (one for each of its settings, clamped to
        its ranges); returns what it confirms it stored."""
        head = self._head(device_id)
        fields = head.calibration["fields"]
        missing = [f["label"] for f in fields if f["key"] not in values]
        if missing:
            raise ValueError("missing: " + ", ".join(missing))
        values = {f["key"]: min(max(int(values[f["key"]]), f["min"]), f["max"]) for f in fields}
        head.calibration_saved = asyncio.get_running_loop().create_future()
        await head.ws.send(json.dumps({"type": "calibration_save", **values}))
        try:
            return await asyncio.wait_for(head.calibration_saved, timeout=5)
        except asyncio.TimeoutError:
            raise ValueError("the head didn't confirm; is it still connected?")

    async def end_calibration(self, device_id: str):
        head = self._head(device_id)
        await head.ws.send(json.dumps({"type": "calibrate_end"}))

    # --- From the web page (called on the event loop) ---

    async def set_volume(self, change: tuple[str, int], heads: list[Head]):
        """A volume voice command (pipeline.volume_command) for the heads named,
        or all of them; one of them says how it sounds now."""
        heads = heads or list(self.heads.values())
        if not heads:
            return
        settings = self.ai.settings
        kind, value = change
        was = [volume_level(settings.volume(h.device_id)) for h in heads]
        levels = [value if kind == "set" else max(1, min(10, now + value)) for now in was]
        for head, level in zip(heads, levels):
            settings.update_head(head.device_id, {"volume": volume_db(level)})
        if kind == "set":
            text = f"Volume {NUMBER_WORDS[levels[0]]}."
        elif levels == was:
            text = "That's as loud as I go." if value > 0 else "That's as quiet as I go."
        else:
            text = random.choice(VOLUME_LINES)
        await self.say(text, heads[0].device_id if len(heads) == 1 else None)

    def find(self, device_id: str | None) -> list[Head]:
        return [h for h in self.heads.values() if not device_id or h.device_id == device_id]

    async def recast(self, device_id: str, old: str, new: str):
        """A head has taken on another character: the old one's memory goes
        with it (kept for when it's back on a head), and the head picks up the
        new one's, from another head playing it, or from last time, or none."""
        settings = self.ai.settings
        for head in self.find(device_id):
            self.memories[old] = head.brain.history
            others = [h for h in self.heads.values() if h is not head and h.device_id
                      and settings.head(h.device_id)["persona"] == new]
            head.brain.history = list(others[0].brain.history if others else self.memories.get(new, []))
            log.info("%s now plays %s, %s", device_id, new,
                     f"remembering {len(head.brain.history)} lines" if head.brain.history else "starting afresh")
        self.prepare_fillers()  # its new voice

    async def say(self, text: str, device_id: str | None, voice: str | None = None,
                  together: bool = False) -> int:
        """Has a head (or every head, in turn or `together`) say `text`
        verbatim, in its own voice or `voice`."""
        heads = self.find(device_id)
        self._ready(heads, paused_too=False)
        await self._cut_off("a line from the page")
        if together and len(heads) > 1:
            self.talking = self._task(self._say_together(text, heads, voice))
            return len(heads)

        async def run():
            for head in heads:
                name = voice if voice is not None else self.ai.settings.head(head.device_id)["voice"]
                pcm = await asyncio.to_thread(self.ai.voice.speak, text, **self.ai.settings.voice_kwargs(name))
                self.speaking = True
                # What the head is saying, so "stop please" in it is recognised as its own.
                self.current = types.SimpleNamespace(answer=[text])
                try:
                    head.played.clear()
                    reply = self.reply_stream(head)
                    await reply.begin()
                    await reply.write(pcm, self.cue(head, text))
                    await reply.end()
                    self._remember(head, text)
                    await self._wait_played(head)
                except ConnectionClosed:
                    continue
                finally:
                    self.speaking = False
                    self.current = None
                    self._listen_after()

        self.talking = self._task(run())
        return len(heads)

    async def _say_together(self, text: str, heads: list[Head], voice: str | None):
        """Every head says `text` at once: every voice at the same length, mixed
        into one track (relay.chorus) that all of them play from the same tick."""
        pcm = await asyncio.to_thread(self._chorus, text, self._chorus_voices(heads, voice))
        lines = [(head, pcm) for head in heads]

        async def play(head: Head, pcm: bytes):
            try:
                head.played.clear()
                reply = self.reply_stream(head)
                await reply.begin()
                await reply.write(pcm, self.cue(head, text))
                await reply.end()
                head.brain.said(text)
                await self._wait_played(head)
            except ConnectionClosed:
                pass

        self.speaking = True
        self.current = types.SimpleNamespace(answer=[text])
        log.info("all %d heads together: %r", len(heads), text[:50])
        try:
            await asyncio.gather(*(play(head, pcm) for head, pcm in lines))
        finally:
            self.speaking = False
            self.current = None
            self._listen_after()

    async def start_scene(self, request: str) -> str:
        """From the page: a head calls places while the scene is planned.
        Whatever the heads are saying is cut off: with a call or a room to
        hear, someone nearly always is. Returns why it can't start ("" when
        it has)."""
        heads = list(self.heads.values())
        if not heads:
            return "nobody's in the room: connect a head, or open a stage window with someone on stage"
        if self.paused:
            return "the heads are paused"
        if self.scene or self.planning or self.script_show:
            return "a scene or script is already on: end it first"
        await self._cut_off("the scene")
        self.plan_scene(request)
        first = min(heads, key=lambda h: h.last_spoke)
        self.talking = self._task(self._converse(Turn(self, responder=first, script=random.choice(PLACES_LINES))))
        return ""

    async def end_scene(self) -> bool:
        """From the page: curtain now (or next, if a line is playing)."""
        if not self.scene:
            return False
        self.scene_ending = True
        if not self.busy():
            self.talking = self._task(self._converse(self._scene_next(None, "")))
        return True

    async def _cut_off(self, why: str):
        """A request from the page goes ahead now: whatever the heads are
        saying, or a person they're half-way through hearing, is dropped.
        With a call or a room to hear, someone nearly always is, so waiting
        for quiet meant "busy" every time."""
        if not (self.busy() or self.turn):
            return
        log.info("cutting the heads off for %s", why)
        talking = self.talking
        await self.stop()
        if talking:
            await asyncio.wait({talking}, timeout=2)  # its cleanup, before the new lines

    def _ready(self, heads: list[Head], paused_too: bool = True):
        """Why a request from the page can't go ahead (ValueError), if it can't."""
        if not self.heads:
            raise ValueError("nobody's in the room: connect a head, or raise the curtain on a stage window")
        if not heads:
            raise ValueError("that head isn't connected (is its stage window open?)")
        if paused_too and self.paused:
            raise ValueError("the heads are paused: resume them first")
        if self.scene or self.planning:
            raise ValueError("a scene is on: end it first")
        if self.script_show:
            raise ValueError("a script is on: end it first")

    async def wrap_up(self) -> bool:
        """From the stage: a scene gets its curtain; otherwise the line playing
        is the last, and nobody answers it. False if nothing's going on."""
        if self.script_show:
            return await self.end_script()
        if self.scene:
            return await self.end_scene()
        if self.planning:
            await self.stop()
            return True
        if not self.busy():
            return False
        log.info("wrapping up after this line")
        self.wrapping = True
        return True

    async def converse(self, topic: str) -> bool:
        """Starts the heads talking to each other about `topic`."""
        heads = list(self.heads.values())
        self._ready(heads)
        await self._cut_off("a new topic")
        first = min(heads, key=lambda h: h.last_spoke)
        others = [self.name(h) for h in heads if h is not first]
        cue = (f"Start a conversation with {' and '.join(others)} about: {topic}" if others
               else f"Say something about: {topic}")
        self.talking = self._task(self._converse(Turn(self, responder=first,
                                                               pending=[(None, cue)])))
        return True

    async def fresh_start(self) -> int:
        """Fresh start (Home): everyone stops, then forgets the conversation so
        far: each head's history, the room's recent lines, what characters
        remembered from heads they left, and any hand-over or nudge under way.
        Old context kept leaking into new occasions otherwise, until a restart.
        Returns how many heads forgot."""
        await self.stop()
        for head in list(self.heads.values()) + list(self.bridges.values()):
            if head.brain:
                head.brain.forget()
            head.last_asked = False
        self.memories.clear()
        self.recent.clear()
        self.recent_acks.clear()
        self.handed_over_at = 0.0
        self.wrapping = False
        self.instructions_changed()
        log.info("fresh start: the heads forgot the conversation so far")
        return len(self.heads)

    async def converse(self, topic: str) -> bool:
        """Starts the heads talking to each other about `topic`."""
        heads = list(self.heads.values())
        self._ready(heads)
        await self._cut_off("a new topic")
        first = min(heads, key=lambda h: h.last_spoke)
        others = [self.name(h) for h in heads if h is not first]
        cue = (f"Start a conversation with {' and '.join(others)} about: {topic}" if others
               else f"Say something about: {topic}")
        self.talking = self._task(self._converse(Turn(self, responder=first,
                                                               pending=[(None, cue)])))
        return True

    def instructions_changed(self):
        """New instructions from the page: the quiet clock starts over."""
        self.nudged_at = time.monotonic()
        self.nudges = 0

    def _nudge_turn(self, text: str, quiet_s: int) -> Turn:
        """The quietest head is reminded of the instructions and goes first."""
        heads = list(self.heads.values())
        first = min(heads, key=lambda h: h.last_spoke)
        others = [self.name(h) for h in heads if h is not first]
        note = (f"[Private note: nobody has spoken for {round(quiet_s / 60)} minutes. Go by your host's "
                f"instructions for every head: {text}"
                + (f" You go first; {' and '.join(others)} will answer you." if others else "") + "]")
        return Turn(self, responder=first, pending=[(None, note)])

    async def _nudge_loop(self):
        while True:
            await asyncio.sleep(5)
            values = self.ai.settings.values
            text, quiet_s = values.get("instructions", ""), int(values.get("nudge_quiet_s") or 0)
            if not (text and quiet_s and self.heads):
                continue
            now = time.monotonic()
            spoke = max([self.nudged_at, *(h.last_spoke for h in self.heads.values())])
            if (now - spoke < quiet_s or self.paused or self.scene or self.planning
                    or self.busy() or self.turn or self.turns or self._someone_talking()):
                continue
            self.nudged_at = now  # from now, should nobody be heard
            self.nudges += 1
            log.info("quiet for %ds: a nudge to follow the instructions (%r)", quiet_s, text[:60])
            self.talking = self._task(self._converse(self._nudge_turn(text, quiet_s)))

    async def share(self, shared) -> bool:
        """A person showed the heads something from the page (share.Shared):
        one says "ooh, let me see" while it's written up for them, then they
        talk about it."""
        heads = list(self.heads.values())
        self._ready(heads)
        await self._cut_off("something shared")
        self.talking = self._task(self._share(min(heads, key=lambda h: h.last_spoke), shared))
        return True

    async def _share(self, first: Head, shared):
        describing = asyncio.ensure_future(asyncio.to_thread(self.ai.describe_share, shared))
        try:
            await self._play(Turn(self, responder=first, script=random.choice(SHARE_LINES)))
            about = await describing
        except Exception as e:
            log.warning("couldn't make out what was shared (%s)", e)
            try:
                await self._play(Turn(self, responder=first, script=SHARE_FAILED))
            finally:
                self.speaking = False
                self._listen_after()
            return
        log.info("shared %s: %s", shared.label, about[:200])
        # In every head's history, so they all know what's being talked about.
        for h in self.heads.values():
            h.brain.hear(None, f"[A person in the room just showed everyone {shared.label}. "
                               f"Here's what it is: {about}]")
        self.recent.append(f"Human: (shows everyone {shared.label})")
        others = [self.name(h) for h in self.heads.values() if h is not first]
        note = SHARE_NOTE.format(other=random.choice(others)) if others else (
            "[Private note: say what you honestly think of it, in character.]")
        await self._converse(Turn(self, responder=first, pending=[(None, note)]))
