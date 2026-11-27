"""Pretends to be the robo head, to test a backend without hardware: sends
silence, a fake 'utterance' (a noisy tone), more silence, then plays the role
of the speaker and reports playback_done.

    python fake_device.py [ws://localhost:8765/ws]

Through the Cloudflare tunnel, with a Cloudflare Access service token in
CF_ACCESS_CLIENT_ID and CF_ACCESS_CLIENT_SECRET (sent the way a head will):

    python fake_device.py wss://head.example.com/ws
"""

import array
import asyncio
import json
import math
import os
import random
import sys
import time

from websockets.asyncio.client import connect

RATE = 16000
FRAME = 640  # samples, 40ms


def frame(level: float, t0: int) -> bytes:
    return array.array("h", (
        int(level * math.sin(2 * math.pi * 220 * (t0 + i) / RATE) + random.gauss(0, 60))
        for i in range(FRAME))).tobytes()


async def main(url: str):
    headers = {}
    if os.getenv("CF_ACCESS_CLIENT_ID"):
        headers = {"CF-Access-Client-Id": os.environ["CF_ACCESS_CLIENT_ID"],
                   "CF-Access-Client-Secret": os.getenv("CF_ACCESS_CLIENT_SECRET", "")}
    async with connect(url, additional_headers=headers) as ws:
        await ws.send(json.dumps({"type": "hello", "protocol": 1, "device_id": "fake",
                                  "mic": {"sample_rate": RATE, "format": "s16le", "channels": 1,
                                          "frame_samples": FRAME},
                                  "speaker_buffer_bytes": 32768, "full_duplex": False}))
        await ws.send(json.dumps({"type": "listening"}))

        async def talk():
            n = 0
            for level, seconds in [(0, 1.0), (4000, 1.2), (0, 2.0)]:
                for _ in range(int(seconds * 1000 / 40)):
                    await ws.send(frame(level, n * FRAME))
                    n += 1
                    await asyncio.sleep(0.04)
            print("mic: done talking")

        talker = asyncio.create_task(talk())
        received, started = 0, None
        async for msg in ws:
            if isinstance(msg, bytes):
                received += len(msg)
                continue
            msg = json.loads(msg)
            print("server:", msg)
            if msg["type"] == "audio_start":
                talker.cancel()  # half duplex: mic off while speaking
                started = time.monotonic()
            elif msg["type"] == "audio_end":
                print(f"got {received} bytes ({received / 2 / RATE:.2f}s audio) "
                      f"in {time.monotonic() - started:.2f}s")
                await ws.send(json.dumps({"type": "playback_done"}))
                await ws.send(json.dumps({"type": "listening"}))
                return


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "ws://localhost:8765/ws"))
