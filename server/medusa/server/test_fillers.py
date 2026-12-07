import asyncio
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import room
from room import ALL_FILLERS, FILLERS, Room, Turn, filler_kind


class FillerKindTests(unittest.TestCase):
    def test_kinds(self):
        names = ["Max", "Browser Theo"]
        cases = {
            "Hi!": "greeting", "Hey Max": "greeting", "Good morning everyone": "greeting",
            "Thanks so much": "thanks", "Max, thank you!": "thanks",
            "What do you think, Theo?": "me", "Max, your turn": "me",
            "Can you sing us a song": "request", "Tell me a joke": "request", "Please explain gravity": "request",
            "What's the best pizza in Toronto": "question", "Is it raining?": "question",
            "Do you like pizza": "question", "Can you believe it?": "question", "Max, how are you?": "question",
            "I went to the beach yesterday.": "statement", "My dog is called Biscuit": "statement",
            # A greeting with more to it is about the rest.
            "Hey Max, what's the weather like in Toronto today?": "question",
        }
        for text, kind in cases.items():
            with self.subTest(text=text):
                self.assertEqual(filler_kind(text, names), kind)

    def test_every_kind_has_lines(self):
        for kind, (chance, lines) in FILLERS.items():
            self.assertTrue(lines and 0 < chance <= 1, kind)
        self.assertEqual(len(ALL_FILLERS), len(set(ALL_FILLERS)))


def fake_room(speak, folder: Path, heads=("dev1",)):
    voices = {"dev1": "max", "dev2": "max", "dev3": "alex"}
    settings = SimpleNamespace(
        voice_kwargs=lambda v: {"steps": 26, "ref_audio": None, "ref_text": None, "gain_db": 0.0, "v": v},
        head=lambda d: {"voice": voices.get(d, "")},
        characters=SimpleNamespace(on_stage=lambda: []),
        values={"heads": {d: {} for d in heads}})
    ai = SimpleNamespace(settings=settings, voice=SimpleNamespace(speak=speak))
    r = Room.__new__(Room)
    r.ai, r.fillers, r.filler_task, r.turns = ai, {}, None, set()
    r.heads = {object(): SimpleNamespace(device_id=d) for d in heads}
    return r


class LineCacheTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.patch = mock.patch.object(room, "LINE_CACHE", Path(self.dir.name))
        self.patch.start()
        self.board = mock.patch.object(room, "BOARD_LINES", [])  # see SoundboardTests
        self.board.start()

    async def asyncTearDown(self):
        self.patch.stop()
        self.board.stop()
        self.dir.cleanup()

    async def test_rendered_once_then_read_from_disk(self):
        said = []
        r = fake_room(lambda text, **kw: said.append(text) or text.encode(), Path(self.dir.name))
        r.prepare_fillers()
        await r.filler_task
        self.assertTrue(said)
        # The fillers come first: they start most replies.
        self.assertEqual(said[:len(ALL_FILLERS)], ALL_FILLERS)
        first = len(said)
        # A restart: nothing in memory, everything on disk.
        again = fake_room(lambda text, **kw: said.append(text) or text.encode(), Path(self.dir.name))
        again.prepare_fillers()
        await again.filler_task
        self.assertEqual(len(said), first)
        self.assertEqual(again.ready_line(again.ai.settings.voice_kwargs("max"), "Oh, hey!"), b"Oh, hey!")

    async def test_one_render_per_voice(self):
        said = []
        r = fake_room(lambda text, **kw: said.append((kw["v"], text)) or b"x", Path(self.dir.name),
                      heads=("dev1", "dev2", "dev3"))
        r.prepare_fillers()
        await r.filler_task
        per_voice = {v: sum(1 for w, _ in said if w == v) for v, _ in said}
        self.assertEqual(set(per_voice), {"max", "alex"})
        self.assertEqual(per_voice["max"], per_voice["alex"])

    async def test_waits_while_a_line_is_being_made(self):
        said = []
        r = fake_room(lambda text, **kw: said.append(text) or b"x", Path(self.dir.name))
        r.turns.add("a turn")
        r.prepare_fillers()
        await asyncio.sleep(0.6)
        self.assertEqual(said, [])
        r.turns.clear()
        await r.filler_task
        self.assertTrue(said)


class SoundboardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.patch = mock.patch.object(room, "LINE_CACHE", Path(self.dir.name))
        self.patch.start()

    async def asyncTearDown(self):
        self.patch.stop()
        self.dir.cleanup()

    async def prepare(self, heads):
        mixed = []
        r = fake_room(lambda text, **kw: b"x", Path(self.dir.name), heads=heads)
        r.ai.tts_rate = 24000
        with mock.patch.object(room, "BOARD_LINES", ["Boo!", "Trick or treat!"]), \
                mock.patch.object(room.relay, "chorus", lambda text, voices, *a: mixed.append(text) or b"mix"):
            r.prepare_fillers()
            await r.filler_task
        return r, mixed

    async def test_made_ahead_once_for_the_heads_in_the_room(self):
        r, mixed = await self.prepare(("dev1", "dev2"))
        self.assertEqual(mixed, ["Boo!", "Trick or treat!"])
        # Pressed, or after a restart: from the disk, no rendering.
        r, mixed = await self.prepare(("dev1", "dev2"))
        self.assertEqual(mixed, [])
        self.assertEqual(r._chorus("Boo!", r._chorus_voices(list(r.heads.values()))), b"mix")

    async def test_not_for_one_head(self):
        _, mixed = await self.prepare(("dev1",))
        self.assertEqual(mixed, [])


class QuickFirstWordsTests(unittest.TestCase):
    def run_turn(self, first_steps, filler):
        steps = []
        voice = {"steps": 26, "ref_audio": None, "ref_text": None, "gain_db": 0.0}
        head = SimpleNamespace(device_id="dev1", brain=SimpleNamespace(
            chunks=lambda *a, **k: iter(["Well,", "that's a fun one.", "Here's why."])))
        ai = SimpleNamespace(
            settings=SimpleNamespace(voice_kwargs=lambda v: dict(voice), head=lambda d: {"voice": "max"},
                                     values={"first_steps": first_steps}),
            voice=SimpleNamespace(speak=lambda text, **kw: steps.append((text, kw["steps"])) or b"pcm"),
            web_search_tool=lambda: {}, python_tool=lambda: {}, log_tool=lambda: {})
        turn = Turn.__new__(Turn)
        turn.room = SimpleNamespace(ai=ai, heads={1: head}, name=lambda h: "Max", scene=None, interview=None,
                                    ready_line=lambda v, p: None)
        turn.responder, turn.source, turn.judge = head, None, None
        turn.pending, turn.answer, turn.times, turn.t0 = [], [], {}, time.monotonic()
        turn.script, turn.unison, turn.relay, turn.recital, turn.deep, turn.ack = "", False, False, [], False, False
        turn.song, turn.melody, turn.sheet = False, None, None
        turn.heard, turn.looked_up = "", False
        turn.hand_over, turn.asking_floor = False, None
        turn.cancelled, turn.transcribed = threading.Event(), threading.Event()
        turn.loop = SimpleNamespace(call_soon_threadsafe=lambda f, *a: f(*a))
        turn.audio = SimpleNamespace(put_nowait=lambda item: None)
        if filler:
            turn._mark("first audio")
        turn._run(b"")
        return steps

    def test_first_clause_is_quick(self):
        self.assertEqual([s for _, s in self.run_turn(12, False)], [12, 26, 26])

    def test_off(self):
        self.assertEqual([s for _, s in self.run_turn(0, False)], [26, 26, 26])

    def test_not_after_a_filler(self):
        self.assertEqual([s for _, s in self.run_turn(12, True)], [26, 26, 26])


class HandOverTests(unittest.TestCase):
    """A person asking the heads to carry on between themselves (Turn.hand_over)."""

    def conversation(self, hand_over):
        head = type("Head", (), {"__init__": lambda self, name: setattr(self, "name", name), "last_spoke": 0})
        theo, pumpkin = head("Theo"), head("Mr Pumpkin")
        r = Room.__new__(Room)
        r.scene, r.recent = None, []
        r.heads = {1: theo, 2: pumpkin}
        r.ai = SimpleNamespace(settings=SimpleNamespace(values={
            "conversation": True, "max_lines": 5, "chattiness": 55}))
        r.name = lambda h: h.name
        r.named = lambda text: [h for h in (theo, pumpkin) if h.name.lower() in text.lower()]
        r._next_speaker = lambda last, said: pumpkin if last is theo else theo
        ctx = {"lines": 0, "bonus": False, "answers": 0}
        asked = SimpleNamespace(heard="Theo, interview Mr Pumpkin about Halloween.", hand_over=hand_over,
                                responder=theo, unison=False, deep=False)
        with mock.patch.object(room, "Turn", lambda _, **kw: SimpleNamespace(**kw)), \
                mock.patch.object(room.random, "random", lambda: 1.0):
            first = r._decide_next(asked, "Welcome! Mr Pumpkin, does it hurt being carved?", ctx)
            answered = SimpleNamespace(heard="", hand_over=False, responder=first.responder, unison=False, deep=False)
            return first, r._decide_next(answered, "Only a little. The candle helps.", ctx)

    def test_without_it_the_floor_goes_back_after_one_answer(self):
        first, after = self.conversation(False)
        self.assertEqual(first.responder.name, "Mr Pumpkin")
        self.assertIsNone(after)

    def test_with_it_they_keep_going(self):
        first, after = self.conversation(True)
        self.assertEqual(first.responder.name, "Mr Pumpkin")
        self.assertEqual(after.responder.name, "Theo")
        self.assertIsNone(after.judge)  # no judge: they were asked to keep going
        self.assertIn("Carry on with what the person asked", after.pending[0][1])

    def test_a_question_at_the_line_limit_gets_its_answer(self):
        # Theo's fifth line asked Mr Pumpkin something without naming him.
        head =type("Head", (), {"__init__": lambda self, name: setattr(self, "name", name), "last_spoke": 0})
        theo, pumpkin = head("Theo"), head("Mr Pumpkin")
        r = Room.__new__(Room)
        r.scene, r.recent = None, []
        r.heads = {1: theo, 2: pumpkin}
        r.ai = SimpleNamespace(settings=SimpleNamespace(values={
            "conversation": True, "max_lines": 5, "chattiness": 55}))
        r.name = lambda h: h.name
        r.named = lambda text: [h for h in (theo, pumpkin) if h.name.lower() in text.lower()]
        r._next_speaker = lambda last, said: pumpkin if last is theo else theo
        ctx = {"lines": 4, "bonus": False, "answers": 0, "handed_over": True}
        line = SimpleNamespace(heard="", hand_over=False, responder=theo, unison=False, deep=False)
        with mock.patch.object(room, "Turn", lambda _, **kw: SimpleNamespace(**kw)):
            nxt = r._decide_next(line, "First question: what went through your head when you fell off the vine?", ctx)
        self.assertEqual(nxt.responder.name, "Mr Pumpkin")
        self.assertIn("Answer the question", nxt.pending[0][1])


class NudgeTests(unittest.TestCase):
    def test_a_few_words_soon_after_puts_them_back_to_it(self):
        r = Room.__new__(Room)
        r.handed_over_at = 0.0
        self.assertFalse(r.nudging("Mr. Pumpkin."))
        r.handed_over_at = time.monotonic()
        self.assertTrue(r.nudging("Mr. Pumpkin."))
        self.assertTrue(r.nudging("Go on."))
        self.assertFalse(r.nudging("What's your favourite candy, Mr Pumpkin?"))
        r.handed_over_at = time.monotonic() - room.NUDGE_WINDOW_S - 1
        self.assertFalse(r.nudging("Go on."))


if __name__ == "__main__":
    unittest.main()
