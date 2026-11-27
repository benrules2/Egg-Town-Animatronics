"""One connected head: its utterances in, your replies out.

    async def serve(head: Head):
        async for utterance in head.utterances():   # 16 kHz s16le PCM
            await head.say(pcm, rate)                # paced, with the jaw following

`Head` handles the protocol's bookkeeping (hello, listening, half duplex,
pacing so the head's small buffer never overflows, the jaw track) so your code
only deals in audio and text.
"""

import asyncio
import json
import logging
import time
from typing import AsyncIterator

from websockets.asyncio.server import ServerConnection
from websockets.exceptions import ConnectionClosed

import protocol
from audio import JAW_MS, Endpointer, jaw_frames
from protocol import CUE_NONE, Hello

log = logging.getLogger("starter")

CHUNK_MS = 40            # audio per binary frame sent to the head
LEAD_MS = 500            # how far ahead of the speaker to send (§4.4)
STARTUP_MS = 150         # the head buffers this much before it starts playing


class Head:
    def __init__(self, ws: ServerConnection, endpointer: Endpointer | None = None):
        self.ws = ws
        self.endpointer = endpointer or Endpointer()
        self.hello = Hello()
        self.listening = False
        # Set by take_over(): the server moves these parts instead of the head.
        self.driving_jaw = False
        self.driving_eyes = False

    @property
    def name(self) -> str:
        return self.hello.device_id

    async def utterances(self) -> AsyncIterator[bytes]:
        """Each thing someone said to this head, as mic-rate PCM. Ends when the
        head disconnects. Mic audio is ignored from the end of an utterance
        until the head is listening again after your reply."""
        try:
            async for message in self.ws:
                if isinstance(message, str):
                    await self._control(json.loads(message))
                    continue
                if not self.listening:
                    continue
                utterance = self.endpointer.feed(message)
                if utterance:
                    self.listening = False
                    yield utterance
        except ConnectionClosed:
            pass

    async def _control(self, msg: dict):
        kind = msg.get("type")
        if kind == "hello":
            self.hello = Hello.parse(msg)
            log.info("%s: hello (features %s, parts %s)", self.name, self.hello.features,
                     ", ".join(self.hello.parts) or "none")
        elif kind == "listening":
            self.listening = True
            self.endpointer.reset()
        elif kind == "playback_done":
            log.debug("%s: finished playing", self.name)
        # Anything else (calibration, new types) is ignored, as the spec asks.

    async def say(self, pcm: bytes, rate: int, cue: int = CUE_NONE):
        """Play `pcm` (s16le mono at `rate`) on the head. With the jaw taken
        over, the mouth follows the audio; `cue` adds a blink or surprised look
        at the start (protocol.CUE_BLINK / CUE_SURPRISED)."""
        reply = ReplyStream(self, rate)
        await reply.begin()
        await reply.write(pcm, cue)
        await reply.end()

    def stream(self, rate: int) -> "ReplyStream":
        """For audio you generate in pieces (streaming TTS): begin(), then
        write() each piece as it comes, then end()."""
        return ReplyStream(self, rate)

    async def take_over(self, jaw: bool = True, eyes: bool = True) -> bool:
        """Drive the jaw and/or eyes from the server, if this head allows it
        and has those parts. Returns whether anything was taken over."""
        if not self.hello.can_drive:
            return False
        self.driving_jaw = jaw and "jaw" in self.hello.parts and self.hello.jaw_track
        self.driving_eyes = eyes and "eyes" in self.hello.parts
        await self.ws.send(protocol.drive(self.driving_jaw, self.driving_eyes))
        return self.driving_jaw or self.driving_eyes

    async def eyes(self, pose: str, ms: int = 0):
        """Show an eye pose now ("open", "blink", "surprised"; back to open
        after `ms`, 0 = stay). Only once you've taken over the eyes."""
        poses = self.hello.parts.get("eyes", {}).get("poses", protocol.EYE_POSES)
        if self.driving_eyes and pose in poses:
            await self.ws.send(protocol.eyes(pose, ms))

    async def cancel(self):
        """Stop whatever the head is playing."""
        await self.ws.send(protocol.message("audio_cancel"))


class ReplyStream:
    """One reply, sent at real time plus a bounded lead so the head's buffer
    (hello.speaker_buffer_bytes) never overflows."""

    def __init__(self, head: Head, rate: int):
        self.head = head
        self.rate = rate
        self.track = head.driving_jaw
        buffer_ms = head.hello.speaker_buffer_bytes * 1000 // (rate * 2)
        self.lead_s = max(100, min(LEAD_MS, buffer_ms - STARTUP_MS - CHUNK_MS)) / 1000
        self.sent = 0       # bytes of audio
        self.start = 0.0

    async def begin(self):
        await self.head.ws.send(protocol.audio_start(self.rate, JAW_MS if self.track else None))
        self.start = time.monotonic()

    async def write(self, pcm: bytes, cue: int = CUE_NONE):
        pcm = pcm[:len(pcm) // 2 * 2]
        chunk = self.rate * 2 * CHUNK_MS // 1000
        frames = (jaw_frames(pcm, self.rate, CHUNK_MS, cue) if self.track
                  else (pcm[i:i + chunk] for i in range(0, len(pcm), chunk)))
        for frame in frames:
            queued = self.sent / (self.rate * 2) - (time.monotonic() - self.start)
            if queued < 0:          # generation fell behind: pace from now
                self.start -= queued
                queued = 0
            if queued > self.lead_s:
                await asyncio.sleep(queued - self.lead_s)
            await self.head.ws.send(frame)
            self.sent += len(frame) - (2 + frame[0] if self.track else 0)

    async def end(self):
        await self.head.ws.send(protocol.message("audio_end"))
        log.info("%s: reply sent (%.1f s)", self.head.name, self.sent / (self.rate * 2))
