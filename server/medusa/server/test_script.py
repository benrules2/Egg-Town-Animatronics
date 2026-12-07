import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import room
import script
from script import HUMAN, Line

BALCONY = """# The balcony
(A garden. Night.)
ROMEO: But soft, what light through yonder window breaks?
JULIET (calling): Romeo? (laughs) Is that you?
And why are you here?
NURSE. Juliet! Come in!
YOU: Hold on, who's down there?
ROMEO: Only a man in love.
"""

SCREENPLAY = """INT. KITCHEN - DAY

MOM
Who left the milk out?

DAD (V.O.)
Not me.
"""


class ParseTests(unittest.TestCase):
    def test_labelled(self):
        lines = script.parse(BALCONY)
        self.assertEqual([(ln.role, ln.text) for ln in lines], [
            ("Romeo", "But soft, what light through yonder window breaks?"),
            ("Juliet", "Romeo? [laughter] Is that you? And why are you here?"),  # carried on; (laughs) said
            ("Nurse", "Juliet! Come in!"),
            ("You", "Hold on, who's down there?"),
            ("Romeo", "Only a man in love."),
        ])

    def test_screenplay(self):
        lines = script.parse(SCREENPLAY)
        self.assertEqual([(ln.role, ln.text) for ln in lines], [("Mom", "Who left the milk out?"),
                                                               ("Dad", "Not me.")])

    def test_a_colon_in_a_line_isnt_a_role(self):
        lines = script.parse("ROMEO: Listen.\nBut soft: what light?\nLady Capulet: Hush.")
        self.assertEqual([(ln.role, ln.text) for ln in lines],
                         [("Romeo", "Listen. But soft: what light?"), ("Lady Capulet", "Hush.")])

    def test_directions_dropped(self):
        lines = script.parse("ANNA: Well (beat) fine. *sighs* [exits]")
        self.assertEqual(lines[0].text, "Well fine.")

    def test_not_a_script(self):
        with self.assertRaises(ValueError):
            script.parse("(Nothing but directions.)\n\n")

    def test_roles(self):
        rs = script.roles(script.parse(BALCONY))
        self.assertEqual([(r.name, r.lines) for r in rs], [("Romeo", 2), ("Juliet", 1), ("Nurse", 1), ("You", 1)])


class CastTests(unittest.TestCase):
    heads = [("Ivy", "juliet"), ("Theo", ""), ("Max", "")]

    def test_named_and_human_roles(self):
        cast = script.auto_cast(script.parse(BALCONY), self.heads)
        self.assertEqual(cast["Juliet"], "Ivy")  # her character
        self.assertEqual(cast["You"], HUMAN)
        self.assertIn(cast["Romeo"], ("Theo", "Max"))
        self.assertEqual(set(cast), {"Romeo", "Juliet", "Nurse", "You"})

    def test_model_picks_used_when_real(self):
        cast = script.auto_cast(script.parse(BALCONY), self.heads,
                                {"romeo": "Max", "Nurse": "Gandalf", "Juliet": "Theo"})
        self.assertEqual(cast["Romeo"], "Max")
        self.assertEqual(cast["Juliet"], "Ivy")  # her name settles it, whatever the model says
        self.assertIn(cast["Nurse"], ("Ivy", "Theo", "Max"))  # not a made-up head

    def test_doubling_avoids_an_exchange(self):
        lines = [Line("A", "one two three"), Line("B", "one two"), Line("A", "one two three"),
                 Line("C", "one"), Line("D", "one")]
        cast = script.auto_cast(lines, [("H1", ""), ("H2", "")])
        self.assertNotEqual(cast["A"], cast["B"])  # A and B trade lines
        self.assertEqual(len(set(cast.values())), 2)

    def test_no_heads(self):
        self.assertEqual(set(script.auto_cast(script.parse(BALCONY), []).values()), {HUMAN})

    def test_check_cast(self):
        lines = script.parse(BALCONY)
        self.assertEqual(script.check_cast(lines, {"Romeo": "Human", "Juliet": "Ivy", "Ghost": "Ivy"}, ["Ivy"]),
                         {"Romeo": HUMAN, "Juliet": "Ivy"})
        with self.assertRaises(ValueError):
            script.check_cast(lines, {"Romeo": "Gandalf"}, ["Ivy"])


class HumanLineTests(unittest.TestCase):
    def test_covers(self):
        line = "Hold on there, who is that down there in the garden?"
        self.assertFalse(script.covers(line, "hold on there"))
        self.assertTrue(script.covers(line, "hold on there who is that down"))
        self.assertTrue(script.covers(line, "uh who's that in the garden"))  # its last words
        self.assertTrue(script.covers("Yes.", "yes"))
        self.assertFalse(script.covers("Not me.", "cook"))

    def test_said_in_bits(self):
        show = script.Show([Line("You", "Hold on there, who is that down there in the garden?")], {"You": HUMAN})
        self.assertFalse(show.heard("Hold on there,"))
        self.assertEqual(show.pos, 0)
        self.assertTrue(show.heard("who is that down there?"))
        self.assertEqual(show.pos, 1)

    def test_log(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "script-log.jsonl"
            show = script.Show([Line("A", "Hi."), Line("You", "Hello.")], {"A": "Ivy", "You": HUMAN}, log_file=path)
            show.said(0, "Hi.", "Ivy")
            show.said(0, "Hi.", "Ivy")  # stale: ignored
            self.assertTrue(show.heard("hello"))
            rows = path.read_text().splitlines()
        self.assertEqual(len(rows), 2)
        self.assertIn('"heard": "hello"', rows[1])


class FakeHead(SimpleNamespace):
    __eq__ = object.__eq__
    __hash__ = object.__hash__


class FakeTurn(SimpleNamespace):
    def __init__(self, r, **kw):
        cancelled = []
        super().__init__(**{"room": r, "script": "", "scripted": False, "script_show": None, "script_index": None,
                            "script_for": None, "heard": "", "responder": None,
                            "cancelled": SimpleNamespace(is_set=lambda: bool(cancelled)),
                            "cancel": lambda: cancelled.append(1),
                            "loop": SimpleNamespace(call_soon_threadsafe=lambda f, *a: f(*a)), **kw})


class RoomTests(unittest.IsolatedAsyncioTestCase):
    def make(self, cast):
        heads = {n: FakeHead(name=n, last_spoke=0.0, brain=SimpleNamespace(hear=lambda *a: None))
                 for n in ("Ivy", "Theo")}
        r = room.Room.__new__(room.Room)
        r.heads = {object(): h for h in heads.values()}
        r.name = lambda h: h.name
        r.tasks, r.talking, r.person = set(), None, None
        r.script_show = script.Show(script.parse(BALCONY), cast)
        r.script_ready = None
        self.patch = mock.patch.object(room, "Turn", FakeTurn)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        return r, heads

    async def test_lines_in_order_with_a_human_cue(self):
        r, heads = self.make({"Romeo": "Theo", "Juliet": "Ivy", "Nurse": "Ivy", "You": HUMAN})
        first = r._script_line()
        self.assertIs(first.responder, heads["Theo"])
        self.assertEqual(first.script, "But soft, what light through yonder window breaks?")
        juliet = r._script_next(first, first.script)
        self.assertIs(juliet.responder, heads["Ivy"])
        nurse = r._script_next(juliet, juliet.script)
        self.assertEqual(nurse.script, "Juliet! Come in!")
        # Then the human's line: the heads wait, with the line after it made meanwhile.
        self.assertIsNone(r._script_next(nurse, nurse.script))
        self.assertEqual(r.script_show.status()["cue"]["role"], "You")
        ready = r.script_ready
        self.assertEqual(ready.script, "Only a man in love.")
        # Chatter that isn't for the cue is ignored...
        self.assertIsNone(r._script_next(FakeTurn(r, heard="pass the salt"), ""))
        # ...the person's line moves it on, to the turn already made.
        person = FakeTurn(r, heard="hold on who's down there")
        r.script_heard(person, cut=False)
        self.assertEqual(person.script_for, 3)
        self.assertIs(r._script_next(person, ""), ready)
        self.assertIsNone(r._script_next(ready, ready.script))  # the end
        self.assertIsNone(r.script_show)

    async def test_stale_person_turn(self):
        r, heads = self.make({"Romeo": "Theo", "Juliet": "Ivy", "Nurse": "Ivy", "You": HUMAN})
        person = FakeTurn(r, heard="hello")
        r.script_heard(person, cut=False)  # Romeo's line is up: not a cue
        self.assertIsNone(person.script_for)

    async def test_missing_head_reads_anyway(self):
        r, heads = self.make({"Romeo": "Gone", "Juliet": "Ivy", "Nurse": "Ivy", "You": HUMAN})
        heads["Ivy"].last_spoke = 5.0
        self.assertIs(r._script_line().responder, heads["Theo"])

    async def test_cue_from_the_page(self):
        r, heads = self.make({"Romeo": HUMAN, "Juliet": "Ivy", "Nurse": "Ivy", "You": HUMAN})
        self.assertIsNone(r._script_line())  # Romeo's a person's
        started = []
        r._converse = lambda turn: started.append(turn) or asyncio.sleep(0)
        self.assertTrue(await r.script_cue())
        await asyncio.sleep(0)
        self.assertEqual(started[0].script, "Romeo? [laughter] Is that you? And why are you here?")

    async def test_cut_ends_it(self):
        r, heads = self.make({"Romeo": "Theo", "Juliet": "Ivy", "Nurse": "Ivy", "You": HUMAN})
        r._cut_off = mock.AsyncMock()
        person = FakeTurn(r, heard="cut")
        r.script_heard(person, cut=True)
        await asyncio.sleep(0)
        self.assertIsNone(r.script_show)


if __name__ == "__main__":
    unittest.main()
