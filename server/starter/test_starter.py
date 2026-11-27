"""End-to-end checks with a pretend head, no hardware or network services.

    python -m unittest test_starter
"""

import array
import asyncio
import json
import math
import unittest

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

import protocol
from audio import Endpointer, jaw_frames
from brain import Echo, ParrotBrain, Pipeline
from head import Head
from server import converse

RATE = 16000
FRAME = 640


def tone(level: float, frames: int) -> list[bytes]:
    return [array.array("h", (int(level * math.sin(2 * math.pi * 220 * (k * FRAME + i) / RATE))
                              for i in range(FRAME))).tobytes() for k in range(frames)]


async def talk_to(port: int, features: list[str] | None = None) -> tuple[list[dict], bytes]:
    """Act as a head: say something, then collect the reply."""
    async with connect(f"ws://localhost:{port}/ws") as ws:
        hello = {"type": "hello", "protocol": 1, "device_id": "test-head",
                 "mic": {"sample_rate": RATE, "format": "s16le", "channels": 1, "frame_samples": FRAME},
                 "speaker_buffer_bytes": 32768, "full_duplex": False}
        if features:
            hello["features"] = features
        await ws.send(json.dumps(hello))
        await ws.send(json.dumps({"type": "listening"}))
        for f in tone(0, 10) + tone(4000, 25) + tone(0, 25):   # quiet, 1 s of "speech", quiet
            await ws.send(f)
        messages, audio = [], b""
        async for msg in ws:
            if isinstance(msg, bytes):
                audio += msg
                continue
            msg = json.loads(msg)
            messages.append(msg)
            if msg["type"] == "audio_end":
                return messages, audio


class FakeSTT:
    def transcribe(self, pcm, rate):
        return "hello there"


class FakeTTS:
    def __init__(self):
        self.said = []

    def speak(self, text):
        self.said.append(text)
        return tone(3000, 5)[0] * 5, RATE


class StarterTest(unittest.TestCase):
    def run_server(self, responder, features=None, drive=False):
        async def go():
            async def handler(ws):
                await converse(Head(ws), responder, None, drive)
            async with serve(handler, "localhost", 0) as server:
                port = server.sockets[0].getsockname()[1]
                return await asyncio.wait_for(talk_to(port, features), 10)
        return asyncio.run(go())

    def test_echo_plays_back_the_utterance(self):
        messages, audio = self.run_server(Echo())
        self.assertEqual(messages[0]["type"], "audio_start")
        self.assertEqual(messages[0]["sample_rate"], RATE)
        # The utterance: about 1 s of speech plus pre-roll and trailing silence.
        self.assertGreater(len(audio) / 2 / RATE, 1.0)

    def test_pipeline_runs_stt_brain_tts(self):
        tts = FakeTTS()
        messages, audio = self.run_server(Pipeline(FakeSTT(), ParrotBrain(), tts))
        self.assertEqual(tts.said, ["You said: hello there"])
        self.assertEqual(len(audio), FRAME * 2 * 5)

    def test_driven_jaw_rides_in_the_audio(self):
        messages, audio = self.run_server(Echo(), features=["drive", "jaw_track"], drive=True)
        kinds = [m["type"] for m in messages]
        self.assertEqual(kinds[:2], ["drive", "audio_start"])
        self.assertTrue(messages[0]["jaw"])
        self.assertEqual(messages[1]["jaw_ms"], 20)

    def test_endpointer_ignores_a_short_noise(self):
        e = Endpointer()
        e.reset()
        heard = [e.feed(f) for f in tone(0, 10) + tone(4000, 3) + tone(0, 30)]
        self.assertEqual([h for h in heard if h], [])

    def test_jaw_frames_header(self):
        pcm = tone(4000, 1)[0]
        frame = next(jaw_frames(pcm, RATE, 40, protocol.CUE_BLINK))
        n, cue = frame[0], frame[1]
        self.assertEqual((n, cue), (2, protocol.CUE_BLINK))
        self.assertEqual(len(frame), 2 + n + len(pcm))


if __name__ == "__main__":
    unittest.main()
