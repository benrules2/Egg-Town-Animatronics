import collections
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from pipeline import GLANCE_EVERY, Brain
from room import Room


class FreshStartTests(unittest.IsolatedAsyncioTestCase):
    def make_room(self):
        room = Room.__new__(Room)
        brain = Brain(client=None)
        brain.hear("Human", "It's Halloween and Theo is here.")
        brain.said("Boo!")
        brain.lines = 0
        head = SimpleNamespace(brain=brain, last_asked=True)
        room.heads = {"ws": head}
        room.bridges = {}
        room.stop = AsyncMock(return_value=1)
        room.memories = {"mario": [{"role": "user", "content": "old"}]}
        room.recent = collections.deque(["Human: hi", "Mario: Boo!"], maxlen=6)
        room.recent_acks = collections.deque(["On it."], maxlen=5)
        room.handed_over_at = 123.0
        room.wrapping = True
        room.nudged_at = 0.0
        room.nudges = 3
        return room, head

    async def test_everyone_forgets(self):
        room, head = self.make_room()
        self.assertEqual(await room.fresh_start(), 1)
        room.stop.assert_awaited_once()
        self.assertEqual(head.brain.history, [])
        self.assertEqual(head.brain.lines, GLANCE_EVERY)
        self.assertFalse(head.last_asked)
        self.assertEqual(room.memories, {})
        self.assertEqual(list(room.recent), [])
        self.assertEqual(list(room.recent_acks), [])
        self.assertEqual(room.handed_over_at, 0.0)
        self.assertFalse(room.wrapping)
        self.assertEqual(room.nudges, 0)


if __name__ == "__main__":
    unittest.main()
