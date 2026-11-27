import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import animation
from room import Head, Room

PUMPKIN = {
    "body": {"kind": "pumpkin", "parts": {
        "jaw": {"type": "led", "noisy": False},
        "eyes": {"type": "led", "noisy": False, "poses": ["open", "blink"]}}},
    "calibration": {"saved": True, "fields": [
        {"key": "brightness", "label": "Brightness", "part": "eyes", "unit": "%", "min": 0, "max": 100,
         "value": 50}]},
}
LEGACY_CAL = {"jaw_closed": 20, "jaw_open": 60, "eyes_open": 90, "eyes_blink": 40, "eyes_surprised": 150,
              "saved": True}


def head(body=None, calibration=None) -> Head:
    h = Head(Mock(send=AsyncMock()), None, None)
    h.body = animation.parse_body(body)
    h.calibration = animation.parse_calibration(calibration)
    h.device_id = "test"
    return h


def room(*heads: Head) -> Room:
    r = Room.__new__(Room)
    r.heads = {h.ws: h for h in heads}
    r.motors_until = 0.0
    r.name = lambda h: "test head"
    r.ai = SimpleNamespace(settings=SimpleNamespace(values={"surprise": True}))
    return r


class BodyTests(unittest.TestCase):
    def test_no_body_is_the_classic_servo_head(self):
        h = head(None, LEGACY_CAL)
        self.assertTrue(h.body["legacy"])
        self.assertTrue(h.noisy("eyes"))
        self.assertTrue(h.can("surprised"))
        self.assertTrue(h.calibration["legacy"])
        self.assertEqual(animation.calibration_values(h.calibration)["eyes_blink"], 40)

    def test_servo_parts_are_noisy_unless_they_say_otherwise(self):
        body = animation.parse_body({"parts": {"eyes": {"type": "servo"}, "jaw": {"type": "servo", "noisy": False}}})
        self.assertTrue(body["parts"]["eyes"]["noisy"])
        self.assertFalse(body["parts"]["jaw"]["noisy"])

    def test_pumpkin(self):
        h = head(**PUMPKIN)
        self.assertFalse(h.noisy("eyes"))
        self.assertTrue(h.can("blink"))
        self.assertFalse(h.can("surprised"))
        self.assertFalse(h.calibration["legacy"])
        self.assertEqual([f["key"] for f in h.calibration["fields"]], ["brightness"])

    def test_field_values_are_clamped_to_their_range(self):
        cal = animation.parse_calibration({"fields": [{"key": "x", "min": 0, "max": 10, "value": 99}]})
        self.assertEqual(cal["fields"][0]["value"], 10)

    def test_settings_that_arent_numbers_are_skipped(self):
        cal = animation.parse_calibration({"fields": [{"key": "x", "value": "lots"},
                                                      {"key": "y", "min": "?", "value": 1},
                                                      {"key": "z", "value": 5}]})
        self.assertEqual([f["key"] for f in cal["fields"]], ["z"])


class NoiseTests(unittest.TestCase):
    def test_silent_eyes_make_no_noise(self):
        r = room(pumpkin := head(**PUMPKIN))
        self.assertEqual(r._eye_noise_s(pumpkin, "blink", animation.BLINK_MS), 0.0)

    def test_servo_eyes_make_noise_by_travel(self):
        r = room(servo := head(None, LEGACY_CAL))
        self.assertEqual(r._eye_noise_s(servo, "blink", animation.BLINK_MS),
                         animation.move_noise_s(50, animation.BLINK_MS))

    def test_no_surprise_on_eyes_that_cant_show_it(self):
        r = room(pumpkin := head(**PUMPKIN))
        pumpkin.drive = True
        self.assertEqual(r.cue(pumpkin, "Wow, no way!"), animation.CUE_NONE)

    def test_only_silent_eyes_blink_mid_line(self):
        pumpkin, servo = head(**PUMPKIN), head()
        pumpkin.drive = servo.drive = True
        self.assertTrue(Room.blinks_silently(pumpkin))
        self.assertFalse(Room.blinks_silently(servo))  # the mics would hear it
        pumpkin.drive = False
        self.assertFalse(Room.blinks_silently(pumpkin))

    def test_talk_blinks_at_pauses_no_more_often_than_asked(self):
        rate = 24000
        loud = b"\x00\x40" * (rate // 2)  # half a second of sound
        pause = b"\x00\x00" * (rate // 2)
        pcm = (loud + pause) * 8  # 8 s, a pause every second
        every = animation.TALK_BLINK_EVERY_S
        blinks, _ = animation.chorus_blinks(pcm, rate, 0.0, every)
        self.assertTrue(blinks)
        self.assertTrue(all(b - a >= every for a, b in zip(blinks, blinks[1:])))

    def test_silent_surprise_leaves_the_mics_on(self):
        face = head({"parts": {"eyes": {"type": "virtual", "poses": ["open", "surprised"]}}})
        face.drive = True
        r = room(face)
        self.assertEqual(r.cue(face, "Wow, no way!"), animation.CUE_SURPRISED)
        self.assertEqual(r.motors_until, 0.0)


class CalibrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_preview_on_new_firmware(self):
        r = room(h := head(**PUMPKIN))
        r.find = lambda device_id: [h]
        await r.preview("test", "brightness", 70)
        self.assertEqual(json.loads(h.ws.send.await_args.args[0]),
                         {"type": "calibration_preview", "key": "brightness", "value": 70})

    async def test_preview_on_old_firmware_moves_the_servo(self):
        r = room(h := head(None, LEGACY_CAL))
        r.find = lambda device_id: [h]
        await r.preview("test", "eyes_blink", 200)
        self.assertEqual(json.loads(h.ws.send.await_args.args[0]), {"type": "servo", "joint": "eyes", "angle": 180})

    async def test_save_needs_every_field(self):
        r = room(h := head(None, LEGACY_CAL))
        r.find = lambda device_id: [h]
        with self.assertRaisesRegex(ValueError, "missing"):
            await r.save_calibration("test", {"jaw_open": 50})

    async def test_nothing_to_calibrate(self):
        r = room(h := head({"parts": {"eyes": {"type": "virtual"}}}))
        r.find = lambda device_id: [h]
        with self.assertRaisesRegex(ValueError, "nothing to calibrate"):
            await r.preview("test", "x", 1)


if __name__ == "__main__":
    unittest.main()
