import asyncio
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import room
from room import Room


def make_room(**values):
    r = Room.__new__(Room)
    r.heads = {d: SimpleNamespace(device_id=d, last_spoke=0.0, endpointer=SimpleNamespace(in_speech=False))
               for d in ("a", "b")}
    r.bridges = {}
    r.name = lambda h: h.device_id.upper()
    r.ai = SimpleNamespace(settings=SimpleNamespace(values=values))
    r.paused, r.scene, r.planning, r.turn, r.turns, r.tasks = False, None, False, None, set(), set()
    r.talking = None
    r.nudged_at, r.nudges = time.monotonic(), 0
    r._converse = AsyncMock()
    return r


class InstructionsTests(unittest.IsolatedAsyncioTestCase):
    def test_in_the_prompt(self):
        self.assertIn("costumes", room.instructions_prompt("Talk about the costumes you see"))
        self.assertEqual(room.instructions_prompt(""), "")

    async def run_loop(self, r, ticks=5):
        real_sleep = asyncio.sleep

        async def fast(_):
            await real_sleep(0)

        with patch.object(room, "Turn", lambda room, responder, pending: (responder, pending)), \
                patch.object(asyncio, "sleep", fast):
            task = asyncio.ensure_future(r._nudge_loop())
            for _ in range(ticks):
                await real_sleep(0)
            task.cancel()

    async def test_no_nudge_starts_nothing(self):
        r = make_room(instructions="Talk about the costumes you see", nudge_quiet_s=0)
        r.nudged_at -= 600
        await self.run_loop(r)
        r._converse.assert_not_awaited()

    async def test_nudged_when_quiet(self):
        r = make_room(instructions="Talk about the costumes you see", nudge_quiet_s=120)
        r.heads["a"].last_spoke = time.monotonic()
        await self.run_loop(r)
        r._converse.assert_not_awaited()  # a head spoke just now
        r.heads["a"].last_spoke = r.nudged_at = time.monotonic() - 121
        await self.run_loop(r)
        (responder, pending), = r._converse.await_args.args
        self.assertIs(responder, r.heads["b"])  # the quieter one
        self.assertIn("costumes you see", pending[0][1])
        self.assertEqual(r.nudges, 1)


if __name__ == "__main__":
    unittest.main()
