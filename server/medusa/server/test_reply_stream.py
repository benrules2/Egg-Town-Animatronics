import unittest
from unittest.mock import patch
import json

import server


class Clock:
    def __init__(self):
        self.now = 100.0

    def monotonic(self):
        return self.now

    async def sleep(self, seconds):
        self.now += seconds


class Socket:
    def __init__(self, clock, send_delay=0.0):
        self.clock = clock
        self.send_delay = send_delay
        self.frames = []
        self.controls = []

    async def send(self, message):
        if isinstance(message, bytes):
            self.clock.now += self.send_delay
            self.frames.append((self.clock.now, message))
        else:
            self.controls.append(json.loads(message))


class ReplyStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_resampling_preserves_duration_and_tracked_framing(self):
        import numpy as np

        clock = Clock()
        socket = Socket(clock)
        samples = np.rint(10000 * np.sin(2 * np.pi * 440 * np.arange(24000) / 24000)).astype("<i2")
        with patch.object(server.time, "monotonic", clock.monotonic), \
                patch.object(server.asyncio, "sleep", clock.sleep):
            reply = server.ReplyStream(socket, 16000, track=True,
                                       speaker_buffer_bytes=49152, input_rate=24000)
            await reply.begin()
            await reply.write(samples.tobytes())
            await reply.end()
        pcm = b"".join(frame[2 + frame[0]:] for _, frame in socket.frames)
        self.assertEqual(len(pcm), 32000)
        self.assertEqual(socket.controls[0]["sample_rate"], 16000)
        self.assertEqual(reply.sent, 32000)
        self.assertEqual(len(socket.frames), 25)
        for _, frame in socket.frames:
            self.assertEqual(frame[0], 2)
            self.assertEqual(len(frame), 1284)
        output = np.frombuffer(pcm, "<i2").astype(np.float64)
        self.assertGreater(np.sqrt(np.mean(output ** 2)), 6500)
        self.assertEqual(round(np.fft.rfftfreq(len(output), 1 / 16000)[
            np.argmax(np.abs(np.fft.rfft(output)))]), 440)

    def test_capacity_aware_lead(self):
        for capacity, expected in ((None, 0.6), (65536, 0.6),
                                   (32768, 32768 / 48000 - 0.19), (4096, 0.0)):
            with self.subTest(capacity=capacity):
                reply = server.ReplyStream(None, 24000, speaker_buffer_bytes=capacity)
                self.assertAlmostEqual(reply.lead, expected)

    async def test_frames_fit_buffer_and_preserve_pcm_across_replies(self):
        for track in (False, True):
            for capacity in (32768, 65536):
                with self.subTest(track=track, capacity=capacity):
                    clock = Clock()
                    socket = Socket(clock)
                    pcm = b"\x01\x00" * 24000 * 2
                    with patch.object(server.time, "monotonic", clock.monotonic), \
                            patch.object(server.asyncio, "sleep", clock.sleep):
                        for _ in range(2):
                            socket.frames.clear()
                            reply = server.ReplyStream(socket, 24000, track, capacity)
                            await reply.begin()
                            await reply.write(pcm)
                            await reply.end()
                            received = b""
                            for at, frame in socket.frames:
                                received += frame[2 + frame[0]:] if track else frame
                                consumed = max(0, at - reply.start - 0.15) * 48000
                                self.assertLessEqual(len(received) - consumed, capacity + 1)
                            self.assertEqual(received, pcm)
                            self.assertEqual(reply.sent, len(pcm))
                            self.assertEqual(reply.delayed_frames, 0)
                            self.assertLessEqual(reply.max_gap, 0.041)
                            clock.now += 2

    async def test_generation_gap_is_reported(self):
        clock = Clock()
        socket = Socket(clock)
        with patch.object(server.time, "monotonic", clock.monotonic), \
                patch.object(server.asyncio, "sleep", clock.sleep):
            reply = server.ReplyStream(socket, 24000)
            await reply.begin()
            await reply.write(b"\x00\x00" * 960)
            clock.now += 0.2
            with self.assertLogs("robo-stub", level="WARNING") as logs:
                await reply.write(b"\x00\x00" * 960)
            self.assertIn("frame gap 200 ms", logs.output[0])
            self.assertEqual(reply.delayed_frames, 1)

    async def test_blocked_send_is_reported(self):
        clock = Clock()
        socket = Socket(clock, send_delay=0.12)
        with patch.object(server.time, "monotonic", clock.monotonic):
            reply = server.ReplyStream(socket, 24000)
            await reply.begin()
            with self.assertLogs("robo-stub", level="WARNING") as logs:
                await reply.write(b"\x00\x00" * 960)
            self.assertIn("send blocked 120 ms", logs.output[0])
            self.assertEqual(reply.delayed_frames, 1)

    async def test_volume_scales_audio_but_not_the_jaw(self):
        import numpy as np

        samples = np.rint(16000 * np.sin(2 * np.pi * 220 * np.arange(4800) / 24000)).astype("<i2")
        sent = {}
        for gain_db in (0, -6):
            for track in (False, True):
                clock = Clock()
                socket = Socket(clock)
                with patch.object(server.time, "monotonic", clock.monotonic), \
                        patch.object(server.asyncio, "sleep", clock.sleep):
                    reply = server.ReplyStream(socket, 24000, track=track, gain_db=gain_db)
                    await reply.begin()
                    await reply.write(samples.tobytes())
                sent[gain_db, track] = [f for _, f in socket.frames]
        loud = np.frombuffer(b"".join(sent[0, False]), "<i2").astype(float)
        quiet = np.frombuffer(b"".join(sent[-6, False]), "<i2").astype(float)
        self.assertAlmostEqual(np.abs(quiet).max() / np.abs(loud).max(), 10 ** (-6 / 20), places=3)
        # Tracked frames: [n][cue][n jaw percents][PCM]; the jaw is the same either way.
        jaws = lambda frames: [f[2:2 + f[0]] for f in frames]
        self.assertEqual(jaws(sent[0, True]), jaws(sent[-6, True]))
        self.assertNotEqual(sent[0, True], sent[-6, True])


if __name__ == "__main__":
    unittest.main()
