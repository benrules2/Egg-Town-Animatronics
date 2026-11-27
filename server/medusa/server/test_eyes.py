import asyncio
import json
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import animation
from room import THINKING, Head, Room, Turn

POSES = ["open", "blink", "surprised", "wink", "glare", "spin", "lightning", "yawn",
         "squint", "cat", "computing", "scanner", "heartbeat", "crazy", "asleep"]
PUMPKIN = {"kind": "pumpkin", "parts": {
    "jaw": {"type": "led", "noisy": False},
    "eyes": {"type": "led", "noisy": False, "poses": POSES}}}
NEW = POSES[3:]


def head(body=None) -> Head:
    h = Head(Mock(send=AsyncMock()), None, None)
    h.body = animation.parse_body(body)
    h.device_id = "test"
    h.drive = True
    return h


def room(*heads: Head) -> Room:
    r = Room.__new__(Room)
    r.heads = {h.ws: h for h in heads}
    r.motors_until = 0.0
    r.tasks = set()
    r.asleep = False
    r.speaking = False
    r.turn = None
    r.calibration = None
    r._someone_talking = lambda: False
    r.name = lambda h: "test head"
    r.ai = SimpleNamespace(settings=SimpleNamespace(values={"surprise": True}), memory=lambda: "test",
                           tts_rate=24000)
    return r


def sent(h: Head) -> list[tuple[str, int]]:
    return [(m["pose"], m["ms"]) for m in (json.loads(c.args[0]) for c in h.ws.send.await_args_list)
            if m["type"] == "eyes"]


async def settle():
    for _ in range(5):
        await asyncio.sleep(0)


class PoseTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_head_with_the_poses_gets_them(self):
        r = room(pumpkin := head(PUMPKIN))
        for pose in NEW:
            self.assertTrue(r._pose(pumpkin, pose, force=True), pose)
        await settle()
        self.assertEqual([p for p, _ in sent(pumpkin)], NEW)
        self.assertEqual(r.motors_until, 0.0)

    async def test_servo_and_legacy_heads_never_do(self):
        servo = head({"parts": {"eyes": {"type": "servo", "poses": POSES}}})  # noisy, whatever it lists
        legacy = head()
        r = room(servo, legacy)
        for pose in NEW:
            self.assertFalse(r._pose(servo, pose, force=True))
            self.assertFalse(r._pose(legacy, pose, force=True))
        r._thinking()
        r._idle(time.monotonic() + 999)
        await settle()
        self.assertEqual(sent(servo), [])
        self.assertEqual(sent(legacy), [])

    async def test_no_more_than_one_every_two_seconds(self):
        r = room(pumpkin := head(PUMPKIN))
        self.assertTrue(r._pose(pumpkin, "squint"))
        self.assertFalse(r._pose(pumpkin, "wink"))
        r._unpose([pumpkin], "squint")  # ending one always goes
        await settle()
        self.assertEqual(sent(pumpkin), [("squint", 0), ("open", 0)])

    async def test_thinking(self):
        r = room(pumpkin := head(PUMPKIN), servo := head())
        r._thinking()
        await settle()
        self.assertEqual(sent(pumpkin), [("computing", animation.COMPUTING_MS)])
        self.assertEqual(sent(servo), [])
        self.assertEqual(r.motors_until, 0.0)

    async def test_going_to_sleep_yawns_on_heads_that_can(self):
        r = room(pumpkin := head(PUMPKIN), servo := head())
        r.asleep = True
        with patch.object(animation, "YAWN_S", 0):
            r._doze()
            await settle()
        self.assertEqual(sent(pumpkin), [("yawn", 0), ("asleep", 0)])
        self.assertEqual(sent(servo), [("blink", 0)])

    async def test_sleep_and_wake_leave_the_mics_alone_without_servos(self):
        r = room(pumpkin := head(PUMPKIN))
        r.asleep = True
        r._doze()
        r.asleep = False
        r._wake()
        await settle()
        self.assertEqual(r.motors_until, 0.0)
        self.assertEqual(sent(pumpkin)[-1], ("scanner", animation.SCANNER_MS))

    async def test_waking_opens_servo_eyes(self):
        r = room(servo := head())
        r._wake()
        await settle()
        self.assertEqual(sent(servo), [("open", 0)])

    async def test_idle_only_when_nobody_talks(self):
        r = room(pumpkin := head(PUMPKIN))
        r.speaking = True
        r._idle(time.monotonic())
        await settle()
        self.assertEqual(sent(pumpkin), [])
        r.speaking = False
        r._idle(pumpkin.next_idle)
        await settle()
        self.assertIn(sent(pumpkin)[0], animation.IDLE_POSES)
        self.assertGreaterEqual(pumpkin.next_idle - time.monotonic(), animation.IDLE_EVERY_S[0] - 1)
        self.assertEqual(r.motors_until, 0.0)


class MoodTests(unittest.TestCase):
    def test_moods(self):
        cases = {
            "Muahaha! Beware the dark and stormy night.": "lightning",
            "Excuse me? How dare you.": "glare",
            "Oh, I love you, darling.": "heartbeat",
            "Hmm. Really? I don't buy it.": "squint",
            "Just kidding, heh.": "wink",
            "Woohoo, let's go!!": "crazy",
        }
        for text, pose in cases.items():
            self.assertEqual((animation.mood(text) or ("",))[0], pose, text)

    def test_most_lines_have_none(self):
        for text in ("I'd love to help with that.", "The capital of France is Paris.", "Bookshelf."):
            self.assertIsNone(animation.mood(text), text)


class PlayTests(unittest.IsolatedAsyncioTestCase):
    def make_turn(self, r: Room, responder: Head) -> Turn:
        turn = Turn.__new__(Turn)
        r.cue = lambda h, text: animation.CUE_NONE
        turn.room = r
        turn.responder = responder
        turn.audio = asyncio.Queue()
        turn.cancelled = threading.Event()
        turn.relay = turn.deep = turn.unison = turn.song = False
        turn.checking = None
        turn.recital = []
        turn.answer = []
        turn.heard = ""
        turn.times = {}
        turn.t0 = time.monotonic()
        return turn

    async def test_thinking_ends_as_the_reply_starts_and_a_mood_holds_for_the_line(self):
        r = room(pumpkin := head(PUMPKIN), other := head(PUMPKIN))
        r._thinking()
        turn = self.make_turn(r, pumpkin)
        reply = SimpleNamespace(begin=AsyncMock(), write=AsyncMock(), end=AsyncMock())
        for item in [(b"a", "Hmm, really?"), THINKING, (b"b", "Found it."), None]:
            turn.audio.put_nowait(item)
        await turn.play(lambda h: reply)
        await settle()
        cm = animation.COMPUTING_MS
        self.assertEqual(sent(pumpkin), [("computing", cm), ("open", 0), ("squint", 0),
                                         ("computing", cm), ("open", 0)])
        self.assertEqual(sent(other), [("computing", cm), ("open", 0)])
        self.assertEqual(r.motors_until, 0.0)

    async def test_a_song_starts_with_a_spin(self):
        r = room(pumpkin := head(PUMPKIN))
        turn = self.make_turn(r, pumpkin)
        turn.song, turn.recital = True, ["Twinkle twinkle", "little star"]
        reply = SimpleNamespace(begin=AsyncMock(), write=AsyncMock(), end=AsyncMock())
        for item in [(b"f", "Oh, sure."), (b"a", "Twinkle twinkle"), None]:
            turn.audio.put_nowait(item)
        await turn.play(lambda h: reply)
        await settle()
        self.assertEqual(sent(pumpkin), [("spin", 0)])


if __name__ == "__main__":
    unittest.main()
