import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import room
from pipeline import volume_command
from room import Room


class VolumeCommandTests(unittest.TestCase):
    def test_commands(self):
        for text, want in [("Louder!", ("step", 1)), ("Quieter please.", ("step", -1)),
                           ("Volume 5.", ("set", 5)), ("Volume five", ("set", 5)),
                           ("Set the volume to 10", ("set", 10)), ("Volume 0", ("set", 1)),
                           ("Robots, turn it down", ("step", -1)), ("I can't hear you", ("step", 1))]:
            self.assertEqual(volume_command(text), want, text)

    def test_not_in_chatter(self):
        self.assertIsNone(volume_command("Sam, speak up, tell Grandma what you got for Halloween"))
        self.assertIsNone(volume_command("Okay, what else do you need?"))
        # A long line naming a head still counts.
        self.assertEqual(volume_command("Marco, be a bit quieter please, we're trying to talk", named=True),
                         ("step", -1))

    def test_levels(self):
        self.assertEqual(room.volume_db(room.VOLUME_AS_IS), 0)
        for level in range(1, 11):
            self.assertEqual(room.volume_level(room.volume_db(level)), level)
        self.assertEqual(room.volume_db(10), 6)


class SetVolumeTests(unittest.TestCase):
    def make_room(self, db):
        r = Room.__new__(Room)
        volumes = {"a": db, "b": db}
        r.heads = {d: SimpleNamespace(device_id=d) for d in volumes}
        r.ai = SimpleNamespace(settings=SimpleNamespace(
            volume=lambda d: volumes[d], update_head=lambda d, c: volumes.__setitem__(d, c["volume"])))
        r.say = AsyncMock()
        return r, volumes

    def test_step_every_head(self):
        r, volumes = self.make_room(0)
        asyncio.run(r.set_volume(("step", -1), []))
        self.assertEqual(volumes, {"a": -3, "b": -3})
        r.say.assert_awaited_once()

    def test_set_named_head(self):
        r, volumes = self.make_room(0)
        asyncio.run(r.set_volume(("set", 10), [r.heads["b"]]))
        self.assertEqual(volumes, {"a": 0, "b": 6})
        r.say.assert_awaited_once_with("Volume ten.", "b")

    def test_at_the_top(self):
        r, volumes = self.make_room(6)
        asyncio.run(r.set_volume(("step", 1), []))
        r.say.assert_awaited_once_with("That's as loud as I go.", None)


if __name__ == "__main__":
    unittest.main()
