import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import interview
import pipeline
import room
from interview import Interview, VISITOR

CARDS = [
    {"character": "dracula", "name": "Count Dracula", "premise": "A vampire on the night shift.",
     "promoting": "garlic-free sauces", "hidden_reveal": "He faints at the sight of blood."},
    {"character": "mr-pumpkin", "name": "Mr Pumpkin", "premise": "A pumpkin running for mayor.",
     "promoting": "his campaign", "hidden_reveal": "He's scared of Halloween."},
]


def config(**over) -> dict:
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "interview.json"
        path.write_text(json.dumps({"host": {"character": "robot", "name": "Scott"}, "guests": CARDS, **over}))
        return interview.load(path)


def show(demo=False, log_file=None, **over) -> Interview:
    # Heads come in a different order from the cards: cards match by character.
    return Interview(config(**over), "Robot", [("Mr Pumpkin", "mr-pumpkin"), ("Dracula", "dracula")],
                     demo=demo, log_file=log_file)


class ConfigTests(unittest.TestCase):
    def test_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            c = interview.load(Path(d) / "missing.json")
        self.assertEqual(c["rundown"], interview.DEFAULT_RUNDOWN)
        self.assertEqual(c["host"]["max_sentences"], 3)
        self.assertEqual(c["guest_max_sentences"], 2)

    def test_default_rundown_order(self):
        self.assertEqual([b["beat"] for b in interview.DEFAULT_RUNDOWN],
                         ["intro", "guest2_hello", "guest1_promo", "guest1_dig", "guest2_premise", "bit",
                          "plugs", "sign_off"])

    def test_bad_rundown(self):
        with self.assertRaises(ValueError):
            config(rundown=[{"beat": "intro"}])

    def test_example_loads(self):
        c = interview.load(Path(__file__).parent / "interview.example.json")
        self.assertTrue(any(b.get("visitor") for b in c["demo_rundown"]))


class ShowTests(unittest.TestCase):
    def test_cards_match_by_character(self):
        s = show()
        self.assertEqual([(g["head"], g["name"]) for g in s.guests],
                         [("Mr Pumpkin", "Mr Pumpkin"), ("Dracula", "Count Dracula")])
        self.assertEqual(s.host, "Scott")  # the config's name wins

    def test_host_note(self):
        s = show()
        note = s.host_note()
        self.assertIn('Beat 1 of 8 ("intro")', note)
        self.assertIn("Your turns left in this beat: 1 (this is the last", note)
        for move in interview.MOVES:
            self.assertIn(move, note)
        self.assertIn('"next_speaker"', note)
        # The host fishes for the secret; it isn't handed to them.
        self.assertNotIn("faints", note)
        self.assertIn("hiding something", note)

    def test_bad_move_and_speaker_fall_back(self):
        s = show()
        s.beat_index = 2  # guest1_promo: guest 1 is Mr Pumpkin (by head order)
        out = s.apply_host({"move": "monologue", "next_speaker": "Gandalf", "line": "So."})
        self.assertEqual(out["move"], "literal_followup")
        self.assertIs(out["next"], s.guests[0])

    def test_speaker_by_part_of_name(self):
        s = show()
        out = s.apply_host({"move": "callback", "next_speaker": "Dracula", "line": "Count!"})
        self.assertEqual(out["next"]["name"], "Count Dracula")

    def test_line_trimmed_and_unlabelled(self):
        s = show()
        out = s.apply_host({"move": "callback", "next_speaker": "Dracula",
                            "line": "Scott: One. Two! Three? Four. Five."})
        self.assertEqual(out["line"], "One. Two! Three?")

    def test_trim_to_words(self):
        long = "One two three four five six. Seven eight nine ten. Eleven twelve."
        self.assertEqual(interview.trim(long, 3, 10), "One two three four five six. Seven eight nine ten.")
        self.assertEqual(interview.trim(long, 3, 4), "One two three four five six.")  # never nothing
        self.assertEqual(interview.trim(long, 2), "One two three four five six. Seven eight nine ten.")

    def test_budget_then_next_beat(self):
        s = show()
        s.apply_host({"move": "callback", "next_speaker": "Dracula", "line": "Hi."})  # intro: 1 turn
        self.assertEqual(s.beat["beat"], "guest2_hello")
        s.apply_host({"move": "callback", "next_speaker": "Mr Pumpkin", "line": "Hi."})
        self.assertEqual(s.beat["beat"], "guest1_promo")
        s.apply_host({"move": "callback", "next_speaker": "Dracula", "line": "Hi."})
        self.assertEqual((s.beat["beat"], s.left()), ("guest1_promo", 1))
        s.apply_host({"move": "callback", "next_speaker": "Dracula", "line": "Hi."})
        self.assertEqual(s.beat["beat"], "guest1_dig")

    def test_steamroll_moves_on_now(self):
        s = show()
        s.beat_index = 3  # guest1_dig: 3 turns
        s.apply_host({"move": "steamroll", "next_speaker": "Dracula", "line": "Moving on."})
        self.assertEqual(s.beat["beat"], "guest2_premise")

    def test_sign_off_ends_it(self):
        s = show()
        s.skip_to_end()
        self.assertIn("sign off now", s.host_note())
        out = s.apply_host({"move": "callback", "next_speaker": "Dracula", "line": "Goodnight!"})
        self.assertIsNone(out["next"])
        self.assertTrue(s.over)

    def test_reveal_after_two_presses(self):
        s = show()
        drac = s.guests[1]
        s.apply_host({"move": "skeptical_repeat", "next_speaker": "Dracula", "line": "Night shift?"})
        self.assertIn("NOT ready", s.guest_note(drac))
        s.apply_host({"move": "word_correction", "next_speaker": "Dracula", "line": "That's not a word."})
        self.assertEqual(drac["presses"], 1)  # a correction isn't pressing
        s.apply_host({"move": "literal_followup", "next_speaker": "Dracula", "line": "Which shift?"})
        note = s.guest_note(drac)
        self.assertIn("MUST give up your secret", note)
        self.assertIn("faints", note)
        self.assertTrue(drac["revealed"])
        self.assertIn("already let out", s.guest_note(drac))
        self.assertIn("given up their secret", s.host_note())

    def test_guest_note(self):
        s = show()
        note = s.guest_note(s.guests[1])
        self.assertIn("one or 2 short sentences, 25 words at most", note)
        self.assertIn("Talk only to Scott, not to Mr Pumpkin", note)
        s.apply_host({"move": "callback", "next_speaker": "Dracula", "line": "Ask him.", "crosstalk": True})
        self.assertIn("invited you to talk to Mr Pumpkin", s.guest_note(s.guests[1]))

    def test_quietest_guest(self):
        s = show()
        s.beat_index = 5  # the bit: no guest of its own
        s.guest_said(s.guests[0], "Vote pumpkin.")
        out = s.apply_host({"move": "callback", "next_speaker": "", "line": "And you?"})
        self.assertIs(out["next"], s.guests[1])

    def test_demo_asks_the_visitor(self):
        s = show(demo=True)
        s.apply_host({"move": "callback", "next_speaker": "Dracula", "line": "Welcome!"})
        out = s.apply_host({"move": "literal_followup", "next_speaker": "Dracula", "line": "Who are you?"})
        self.assertEqual(out["next"], VISITOR)
        self.assertTrue(s.status()["waiting_for_visitor"])
        s.heard_visitor()
        note = s.host_note("I'm Pat, a dentist.")
        self.assertIn("I'm Pat, a dentist.", note)
        self.assertNotIn("must do this", note)  # asked already
        self.assertIn('"react"', note)
        self.assertIn("didn't answer", s.host_note(silent=True))

    def test_turn_log(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "interview-log.jsonl"
            s = show(log_file=path)
            s.apply_host({"move": "skeptical_repeat", "next_speaker": "Dracula", "line": "Really?"})
            s.guest_said(s.guests[1], "Really.")
            rows = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertEqual([(r["who"], r["beat"]) for r in rows], [("Scott", "intro"), ("Count Dracula", "intro")])
        self.assertEqual((rows[0]["move"], rows[0]["next"]), ("skeptical_repeat", "Count Dracula"))
        self.assertEqual(rows[1]["presses"], 1)


class ReactionTests(unittest.TestCase):
    def test_host_asked_only_after_a_guest_line(self):
        s = show()
        self.assertNotIn('"reaction"', s.host_note())
        out = s.apply_host({"move": "callback", "next_speaker": "Dracula", "line": "Hi.", "reaction": "laugh"})
        self.assertEqual(out["reaction"], "")  # nothing to react to yet
        s.guest_said(s.guests[1], "I work nights.")
        note = s.host_note()
        self.assertIn('"reaction": "none"', note)
        self.assertIn("Count Dracula is still finishing that line", note)
        out = s.apply_host({"move": "skeptical_repeat", "next_speaker": "Dracula", "line": "Nights?",
                            "reaction": "Laughter"})
        self.assertEqual(out["reaction"], "laugh")
        self.assertNotIn('"reaction"', s.host_note())  # used up

    def test_reaction_names(self):
        for said, kind in {"Laughter": "laugh", "mhm": "mm", "Okay!": "ok", "none": "", "applause": "",
                           None: "", "yeah": "yeah", "wow": "oh"}.items():
            self.assertEqual(interview.reaction_kind(said), kind, said)

    def test_unknown_or_off(self):
        s = show()
        s.guest_said(s.guests[1], "Hm.")
        self.assertEqual(s.apply_host({"move": "callback", "reaction": "applause", "line": "So."})["reaction"], "")
        s = show(reactions=False)
        s.guest_said(s.guests[1], "Hm.")
        self.assertNotIn('"reaction"', s.host_note())
        self.assertEqual(s.apply_host({"move": "callback", "reaction": "mm", "line": "So."})["reaction"], "")

    def test_every_kind_has_lines(self):
        for kind, phrases in interview.REACTIONS.items():
            self.assertTrue(phrases, kind)
            self.assertIn(kind, interview.REACTION_KEEP)
        self.assertLessEqual(interview.REACT_AT_END, set(interview.REACTIONS))

    def test_timing(self):
        # Three pieces: 2s, 3s, 2s (ends at 2, 5, 7).
        pieces = [2.0, 3.0, 2.0]
        at, _ = room.reaction_time("mm", pieces, 0.5)
        self.assertAlmostEqual(at, 2.15)  # just after the first sentence
        at, _ = room.reaction_time("mm", pieces, 3.0)
        self.assertAlmostEqual(at, 5.15)  # the next break still to come
        at, _ = room.reaction_time("mm", pieces, 5.5)
        self.assertAlmostEqual(at, 6.3)   # no break left: near the end
        self.assertIsNone(room.reaction_time("mm", pieces, 6.9)[0])  # too late for an "mm"
        at, _ = room.reaction_time("laugh", pieces, 1.0)
        self.assertAlmostEqual(at, 6.6)   # over the end
        at, _ = room.reaction_time("laugh", pieces, 7.2)
        self.assertAlmostEqual(at, 7.3)   # in the gap, right away
        self.assertIsNone(room.reaction_time("laugh", pieces, 7.6)[0])  # the gap's gone
        at, _ = room.reaction_time("yeah", [3.0], 0.5)
        self.assertAlmostEqual(at, 2.3)   # one sentence: near its end


class FakeHead(SimpleNamespace):
    __eq__ = object.__eq__  # as Head: each one its own, usable as a key
    __hash__ = object.__hash__


class FakeTurn(SimpleNamespace):
    def __init__(self, r, **kw):
        super().__init__(**{"room": r, "compose": None, "interview_next": None, "pending": [], "sentences": 0,
                            "voice_name": "", "answer": [], "cancelled": SimpleNamespace(is_set=lambda: False),
                            "loop": SimpleNamespace(call_soon_threadsafe=lambda f, *a: f(*a)), "reacts": [],
                            "unison": False, "relay": False, "deep": False,
                            **kw})


class RoomTests(unittest.IsolatedAsyncioTestCase):
    def make(self, demo=False):
        heads = {n: FakeHead(name=n, brain=SimpleNamespace(hear=lambda *a: None)) for n in
                 ("Robot", "Mr Pumpkin", "Dracula")}
        r = room.Room.__new__(room.Room)
        r.heads = {object(): h for h in heads.values()}
        r.name = lambda h: h.name
        r.tasks, r.talking, r.person = set(), None, None
        r.ai = SimpleNamespace(is_rate_limit=lambda e: False)
        r.interview, r.interview_voice, r.interview_fails = show(demo=demo), "", 0
        self.patch = mock.patch.object(room, "Turn", FakeTurn)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        return r, heads

    async def test_host_then_guest_then_host(self):
        r, heads = self.make()
        host = r._host_turn()
        self.assertIs(host.responder, heads["Robot"])
        host.interview_next = r.interview.guests[1]
        guest = r._interview_next(host, "Dracula, welcome.")
        self.assertIs(guest.responder, heads["Dracula"])
        self.assertIn("guest on Scott's interview show", guest.pending[0][1])
        self.assertEqual(guest.sentences, 2)
        back = r._interview_next(guest, "Good evening.")
        self.assertIs(back.responder, heads["Robot"])
        self.assertIsNotNone(back.compose)

    async def test_drafts_then_the_funniest(self):
        r, heads = self.make()
        r.recent = ["Dracula: I work nights."]
        asked = []
        r.ai = SimpleNamespace(is_rate_limit=lambda e: False,
                               pick_funniest=lambda host, goal, drafts, recent, guests:
                               asked.append((goal, drafts, recent, guests)) or (2, "most specific"))

        def reply(note, temperature=None):
            angle = "absurd" in note and "absurd" or "different move" in note and "different" or "plain"
            return {"move": "callback", "next_speaker": "Dracula", "line": f"The {angle} one."}
        heads["Robot"].brain.json_reply = reply
        turn = r._host_turn()
        self.assertEqual(r._compose_host(turn), "The different one.")
        goal, drafts, recent, guests = asked[0]
        self.assertEqual(sorted(drafts), ["The absurd one.", "The different one.", "The plain one."])
        self.assertEqual(recent, ["Dracula: I work nights."])
        self.assertIn("Count Dracula", guests)
        self.assertEqual(r.interview.turns, 1)  # only the picked draft goes into the show

    async def test_one_draft_skips_the_judge(self):
        r, heads = self.make()
        r.interview.config["host"]["drafts"] = 1
        r.ai = SimpleNamespace(is_rate_limit=lambda e: False,
                               pick_funniest=lambda *a: self.fail("asked the judge"))
        heads["Robot"].brain.json_reply = lambda note: {"move": "callback", "next_speaker": "Dracula", "line": "Hi."}
        self.assertEqual(r._compose_host(r._host_turn()), "Hi.")

    async def test_a_failed_draft_is_left_out(self):
        r, heads = self.make()
        r.recent = []
        seen = []
        r.ai = SimpleNamespace(is_rate_limit=lambda e: False,
                               pick_funniest=lambda host, goal, drafts, recent, guests: seen.append(drafts) or (0, ""))

        def reply(note, temperature=None):
            if "absurd" in note:
                raise ValueError("bad JSON")
            return {"move": "callback", "next_speaker": "Dracula", "line": "Fine."}
        heads["Robot"].brain.json_reply = reply
        self.assertEqual(r._compose_host(r._host_turn()), "Fine.")
        self.assertEqual(len(seen[0]), 2)

    async def test_compose_host(self):
        r, heads = self.make()
        notes = []
        heads["Robot"].brain.json_reply = lambda note: notes.append(note) or {
            "move": "skeptical_repeat", "next_speaker": "Dracula", "line": "A vampire. On the night shift."}
        turn = r._host_turn()
        self.assertEqual(r._compose_host(turn), "A vampire. On the night shift.")
        self.assertEqual(turn.interview_next["name"], "Count Dracula")
        self.assertIn("Pick exactly one move", notes[0])

    async def test_reaction_played_over_the_guest(self):
        r, heads = self.make()
        played = []
        r.ai = SimpleNamespace(is_rate_limit=lambda e: False, tts_rate=10, settings=SimpleNamespace(
            voice_kwargs=lambda v: {"v": v}, head=lambda d: {"voice": "scott"}))
        heads["Robot"].device_id = "dev-host"
        r.ready_line = lambda voice, phrase: b"\0\0" * 5 if phrase == "[laughter]" else None
        r.reply_stream = lambda head: SimpleNamespace(
            begin=mock.AsyncMock(), write=mock.AsyncMock(side_effect=lambda pcm, cue: played.append((head, pcm))),
            end=mock.AsyncMock())
        r.cue, r.deaf_until, r.paused = (lambda h, t: 0), 0.0, False
        guest = FakeTurn(r, responder=heads["Dracula"], unison=False, durations=[0.2, 0.2],
                         started_at=room.time.monotonic())
        r.current = guest
        r.interview.guest_said(r.interview.guests[1], "I faint at blood.")
        heads["Robot"].brain.json_reply = lambda note: {
            "move": "skeptical_repeat", "next_speaker": "Dracula", "line": "You faint?", "reaction": "laugh"}
        r._compose_host(r._host_turn())
        await r.reactions[heads["Robot"]]
        self.assertEqual(played, [(heads["Robot"], b"\0\0" * 5)])
        self.assertGreater(r.deaf_until, room.time.monotonic())  # the mics don't hear the laugh

    def listening_room(self, picks, reactions=True):
        """A room where reactions play for real (to `played`), with the small
        model answering `picks`."""
        r, heads = self.make()
        played, asked = [], []
        for n, h in heads.items():
            h.device_id = n
        r.ai = SimpleNamespace(
            is_rate_limit=lambda e: False, tts_rate=10, persona_bio=lambda text, limit=0: f"bio of {text}",
            pick_reactions=lambda speaker, line, who, recent, show="": asked.append((speaker, who, show)) or picks,
            settings=SimpleNamespace(values={"reactions": reactions}, voice_kwargs=lambda v: {"v": v},
                                     head=lambda d: {"voice": d, "persona": d}, prompt=lambda p: p))
        r.ready_line = lambda voice, phrase: b"\0\0" * 3 if phrase in interview.ALL_REACTIONS else None
        r.reply_stream = lambda head: SimpleNamespace(
            begin=mock.AsyncMock(), write=mock.AsyncMock(side_effect=lambda pcm, cue: played.append(head.name)),
            end=mock.AsyncMock())
        r.cue, r.deaf_until, r.paused, r.scene = (lambda h, t: 0), 0.0, False, None
        r.recent = ["Robot: Welcome.", "Dracula: Good evening."]
        return r, heads, played, asked

    async def run_reactions(self, r, turn):
        with mock.patch.object(room.random, "random", return_value=0.0):  # every pick kept
            r._listener_reactions(turn, "I faint at blood.")
            for _ in range(50):  # the picker's thread, then the reactions
                await asyncio.sleep(0.02)
                if r.reactions and all(t.done() for t in r.reactions.values()):
                    break

    async def test_guests_react_to_a_guest_not_the_host(self):
        r, heads, played, asked = self.listening_room({"Mr Pumpkin": "laugh", "Robot": "laugh"})
        turn = FakeTurn(r, responder=heads["Dracula"], durations=[0.2, 0.2], started_at=room.time.monotonic())
        await self.run_reactions(r, turn)
        self.assertEqual([n for n, _ in asked[0][1]], ["Mr Pumpkin"])  # the host picks its own
        self.assertIn("interview show hosted by Scott", asked[0][2])
        self.assertEqual(played, ["Mr Pumpkin"])

    async def test_guests_react_to_the_host(self):
        r, heads, played, asked = self.listening_room({"Mr Pumpkin": "mm", "Dracula": "none"})
        turn = FakeTurn(r, responder=heads["Robot"], durations=[0.3, 0.3], started_at=room.time.monotonic())
        await self.run_reactions(r, turn)
        self.assertEqual(sorted(n for n, _ in asked[0][1]), ["Dracula", "Mr Pumpkin"])
        self.assertEqual(played, ["Mr Pumpkin"])

    async def test_conversation_mode_at_most_two_apart(self):
        r, heads, played, asked = self.listening_room({"Mr Pumpkin": "laugh", "Dracula": "laugh"})
        r.interview = None
        r.reactions = {}
        turn = FakeTurn(r, responder=heads["Robot"], durations=[0.2, 0.2], started_at=room.time.monotonic())
        r._react(heads["Dracula"], "mm", turn)  # one already
        await self.run_reactions(r, turn)
        self.assertEqual(len(turn.reacts), room.MAX_REACTIONS)
        self.assertGreaterEqual(abs(turn.reacts[1] - turn.reacts[0]), room.REACT_APART_S - 1e-9)
        self.assertEqual(asked[0][2], "")  # not a show

    async def test_switched_off(self):
        r, heads, played, asked = self.listening_room({"Mr Pumpkin": "laugh"}, reactions=False)
        turn = FakeTurn(r, responder=heads["Robot"], durations=[0.2], started_at=room.time.monotonic())
        await self.run_reactions(r, turn)
        self.assertEqual((asked, played), ([], []))

    async def test_no_reaction_once_the_line_is_over(self):
        r, heads = self.make()
        r.current = None
        r.reactions = None
        r._react(heads["Robot"], "laugh")
        self.assertIsNone(r.reactions)

    async def test_host_failure_retries_then_ends(self):
        r, heads = self.make()
        calls = []
        heads["Robot"].brain.json_reply = lambda note: calls.append(1) or (_ for _ in ()).throw(ValueError("bad"))
        self.assertEqual(r._compose_host(r._host_turn()), "")
        self.assertEqual(len(calls), 2)  # tried twice
        turn = r._host_turn()
        for _ in range(2):
            turn = r._interview_next(turn, "")
            self.assertIsNotNone(turn)
        self.assertIsNone(r._interview_next(turn, ""))
        self.assertIsNone(r.interview)

    async def test_visitor_wait(self):
        r, heads = self.make(demo=True)
        turn = r._host_turn()
        turn.interview_next = VISITOR
        self.assertIsNone(r._interview_next(turn, "And who are you?"))
        self.assertEqual(len(r.tasks), 1)  # the "shy visitor" timer
        for t in r.tasks:
            t.cancel()
        # Their answer goes to the host.
        person = FakeTurn(r, heard="I'm Pat, a dentist.", responder=heads["Dracula"])
        r.interview_heard(person, cut=False)
        self.assertIs(person.responder, heads["Robot"])
        self.assertIsNotNone(person.compose)

    async def test_cut_signs_off(self):
        r, heads = self.make()
        person = FakeTurn(r, heard="Cut!", responder=None)
        r.interview_heard(person, cut=True)
        self.assertTrue(r.interview.last_beat())

    async def test_signed_off(self):
        r, heads = self.make()
        r.interview.over = True
        turn = r._host_turn()
        self.assertIsNone(r._interview_next(turn, "Goodnight!"))
        self.assertIsNone(r.interview)


class JsonReplyTests(unittest.TestCase):
    def test_messages_and_parse(self):
        sent = {}

        def chat(**kw):
            sent.update(kw)
            text = 'Sure! {"move": "callback", "next_speaker": "Dracula", "line": "Hi."}'
            return SimpleNamespace(message=SimpleNamespace(content=[SimpleNamespace(type="text", text=text)]))
        brain = pipeline.Brain(SimpleNamespace(chat=chat), prompt=lambda: "You are Scott.",
                               model=lambda: "z-ai/glm-5.3-flash")
        brain.hear("Dracula", "Good evening.")
        reply = brain.json_reply("[Private note: JSON please]")
        self.assertEqual(reply["move"], "callback")
        self.assertEqual(sent["messages"][0], {"role": "system", "content": "You are Scott."})
        self.assertIn('Dracula said: "Good evening."', sent["messages"][-1]["content"])
        self.assertTrue(sent["messages"][-1]["content"].endswith("JSON please]"))
        self.assertEqual(sent["response_format"], {"type": "json_object"})
        self.assertEqual(brain.history[-1]["content"], 'Dracula said: "Good evening."')  # not remembered



class EveryoneInEarlyTests(unittest.TestCase):
    def test_both_guests_speak_in_the_first_two_host_turns(self):
        s = show()
        self.assertIn("Mr Pumpkin and Count Dracula", s.host_note())
        first = s.apply_host({"move": "callback", "next_speaker": "", "line": "Welcome!"})
        second = s.apply_host({"move": "callback", "next_speaker": "", "line": "And you?"})
        self.assertEqual({first["next"]["name"], second["next"]["name"]}, {"Count Dracula", "Mr Pumpkin"})

    def test_a_third_guest_gets_a_hello_too(self):
        s = Interview(config(), "Robot", [("Mr Pumpkin", "mr-pumpkin"), ("Dracula", "dracula"), ("Theo", "theo")])
        beats = [b["beat"] for b in s.rundown]
        self.assertEqual(beats[:3], ["intro", "guest2_hello", "guest3_hello"])
        self.assertIn("Theo", s._fill(s.rundown[2]["goal"]))

    def test_one_guest_drops_the_second_guests_beats(self):
        s = Interview(config(), "Robot", [("Dracula", "dracula")])
        self.assertFalse(any(b.get("guest") == 2 for b in s.rundown))


class ProducerTests(unittest.TestCase):
    def test_host_note_once(self):
        s = show()
        self.assertEqual(s.direct("host", "Ask about the bats."), "host")
        self.assertIn("Ask about the bats.", s.host_note())
        self.assertNotIn("Ask about the bats.", s.host_note())

    def test_guest_note_kept_and_private(self):
        s = show()
        s.direct("Dracula", "You can't afford the castle.", keep=True)
        drac = s.guest("Dracula")
        self.assertIn("can't afford the castle", s.guest_note(drac))
        self.assertIn("can't afford the castle", s.guest_note(drac))
        self.assertNotIn("castle", s.host_note())
        self.assertNotIn("castle", s.guest_note(s.guest("Mr Pumpkin")))

    def test_everyone(self):
        s = show()
        s.direct("all", "Talk about snow.")
        self.assertIn("snow", s.host_note())
        self.assertIn("snow", s.guest_note(s.guest("Dracula")))

    def test_next_overrides_the_host(self):
        s = show()
        s.direct("Mr Pumpkin", call_next=True)
        self.assertIn("Turn to Mr Pumpkin now", s.host_note())
        out = s.apply_host({"move": "callback", "next_speaker": "Dracula", "line": "Hi."})
        self.assertEqual(out["next"]["name"], "Mr Pumpkin")
        out = s.apply_host({"move": "callback", "next_speaker": "Dracula", "line": "Hi."})
        self.assertEqual(out["next"]["name"], "Count Dracula")

    def test_unknown_guest_and_empty_note(self):
        s = show()
        with self.assertRaises(ValueError):
            s.direct("Frankenstein", "hi")
        with self.assertRaises(ValueError):
            s.direct("host", "  ")

    def test_backstage_rule(self):
        self.assertIn("never be first to say their problem", show().host_note())



class FunniestTests(unittest.TestCase):
    def client(self, text):
        self.prompts = []
        def chat(**kw):
            self.prompts.append(kw)
            return SimpleNamespace(message=SimpleNamespace(content=[SimpleNamespace(type="text", text=text)]))
        return SimpleNamespace(chat=chat)

    def test_picks_by_number(self):
        best, why = pipeline.pick_funniest(self.client('{"best": 2, "why": "specific"}'), "Scott", "dig in",
                                           ["A.", "B.", "C."], ["Dracula: hi"], ["Dracula"])
        self.assertEqual((best, why), (1, "specific"))
        prompt = self.prompts[0]["messages"][0]["content"]
        self.assertIn("2. B.", prompt)
        self.assertIn("Dracula: hi", prompt)
        self.assertEqual(self.prompts[0]["temperature"], 0)

    def test_junk_or_out_of_range_is_the_first(self):
        for text in ['{"best": 9}', "no idea", '{"best": "two"}']:
            self.assertEqual(pipeline.pick_funniest(self.client(text), "Scott", "x", ["A.", "B."])[0], 0, text)

    def test_one_draft_asks_nobody(self):
        self.assertEqual(pipeline.pick_funniest(self.client("{}"), "Scott", "x", ["A."]), (0, ""))
        self.assertEqual(self.prompts, [])

    def test_drafts_setting(self):
        self.assertEqual(show().drafts(), 3)
        self.assertEqual(show(host={"character": "robot", "drafts": 1}).drafts(), 1)
        self.assertEqual(show(host={"character": "robot", "drafts": "lots"}).drafts(), 1)


if __name__ == "__main__":
    unittest.main()
