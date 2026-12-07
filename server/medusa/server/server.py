"""Stub backend for the robo head: decides when an utterance ended, then streams
a reply back. Stands in for the real server specced in ../docs/server-spec.md.

Endpointing is a simple energy gate with an adaptive noise floor. The reply is
a WAV file (--reply), the utterance itself (--echo), a short beep melody, or
with --ai a real answer: speech-to-text (Parakeet or Whisper locally, or Cohere
Transcribe) -> a chat model (Cohere or OpenRouter) -> OmniVoice (MLX on Apple
silicon, PyTorch/CUDA elsewhere).

    python server.py                  # beeps after each utterance
    python server.py --echo           # plays back what it heard
    python server.py --reply hi.wav   # 16-bit mono WAV, any sample rate
    python server.py --ai             # talks back (needs requirements-mlx.txt or
                                      # requirements-cuda.txt, and COHERE_API_KEY or
                                      # OPENROUTER_API_KEY)

In --ai mode a config page for persona and voice is served on --web-port
(default http://localhost:8080, on this computer only; see --web-host).

The server announces itself over mDNS (_robohead._tcp) so heads on the same
network find it without being told its address.
"""

import argparse
import array
import asyncio
import collections
import json
import logging
import math
import os
import platform
import re
import socket
import sys
import threading
import time
import wave
from pathlib import Path

import animation

from zeroconf import IPVersion
from zeroconf.asyncio import AsyncServiceInfo, AsyncZeroconf
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

log = logging.getLogger("robo-stub")
STARTED = time.time()


class LogBuffer(logging.Handler):
    """The latest log lines, numbered, for the config page's Server tab."""

    def __init__(self, size: int = 2000):
        super().__init__()
        self.lines: collections.deque = collections.deque(maxlen=size)
        self.count = 0
        # Lines up to here are hidden from the heads (Fresh start), not from the Server tab.
        self.forgotten = 0
        self.mutex = threading.Lock()

    def emit(self, record: logging.LogRecord):
        try:
            msg = record.getMessage()
            if record.exc_info:
                msg += "\n" + logging.Formatter().formatException(record.exc_info)
        except Exception:
            msg = str(record.msg)
        with self.mutex:
            self.count += 1
            self.lines.append((self.count, record.created, record.levelname, msg))

    def forget(self):
        with self.mutex:
            self.forgotten = self.count

    def since(self, after: int) -> tuple[list, int]:
        """Lines numbered after `after`, and the latest number."""
        with self.mutex:
            return [line for line in self.lines if line[0] > after], self.count


LOG_BUFFER = LogBuffer()
LOG_CHATTER = re.compile(r"(reply sent|speech start|speech end|saved utt-|fillers ready|pruned |connection open|"
                         r"device connected|they kept talking|ignoring |read_server_log\()")
IP_ADDRESS = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b|\b(?:[0-9a-f]{1,4}:){3,7}[0-9a-f]{1,4}\b", re.IGNORECASE)


def read_log(contains: str = "", lines: int = 60) -> dict:
    """The heads' read_server_log tool: the latest log lines (since the server
    started, or the last Fresh start), optionally only those containing
    `contains`. IP addresses are left out: this goes to the LLM."""
    found, _ = LOG_BUFFER.since(LOG_BUFFER.forgotten)
    if contains:
        found = [line for line in found if contains.lower() in line[3].lower()]
    else:
        # Bookkeeping that crowded out what happened: 50 lines were mostly "reply sent".
        found = [line for line in found if not LOG_CHATTER.match(line[3])]
    found = found[-max(1, min(lines, 150)):]
    text = "\n".join(f"{time.strftime('%H:%M:%S', time.localtime(created))} "
                     f"{'' if level == 'INFO' else level + ' '}{IP_ADDRESS.sub('<ip>', msg)[:300]}"
                     for _, created, level, msg in found)
    return {"now": time.strftime("%H:%M:%S"), "lines": text or "(nothing matches)"}


def close_detail(ws: ServerConnection) -> str:
    """Who closed a connection and why, for the disconnect log line."""
    rcvd, sent = ws.protocol.close_rcvd, ws.protocol.close_sent
    if sent and (not rcvd or not ws.protocol.close_rcvd_then_sent):
        return f"server closed it: {sent.code} {sent.reason}".strip()
    if rcvd:
        return f"device closed it: {rcvd.code} {rcvd.reason}".strip()
    return "dropped without a close frame"


def peer_label(ws: ServerConnection) -> str:
    """Where a device connects from: its LAN address, or for the Cloudflare
    tunnel (which arrives from localhost) the address Cloudflare saw."""
    real = ws.request.headers.get("Cf-Connecting-Ip") if ws.request else None
    return f"tunnel {real}" if real else f"lan {ws.remote_address[0]}"

FRAME_MS = 40          # matches MIC_FRAME_SAMPLES on the device (640 @ 16kHz)
REPLY_CHUNK_MS = 40    # size of each binary reply frame
REPLY_LEAD_MS = 600    # target sending lead, bounded by the reported speaker buffer
REPLY_STARTUP_MS = 150  # the device prebuffers this much before playback starts
REPLY_DELAY_MS = 80    # report delays large enough to threaten continuous playback
HEAD_REPLY_RATE = 16000
# The device gates its mic, so we mostly hear speech and its trailing silence;
# a noise floor learned from that drifts up into speech level. Cap it.
MAX_NOISE = 60.0
# Speech has to start above the endpointer's "loud" level, but carries on while
# frames are above this x the noise floor and this fraction of the minimum level
# (~55 RMS: a person's quieter syllables, well above room hiss).
VOICED_RATIO = 2.0
VOICED_FRACTION = 0.45
RECORDINGS_DIR = Path(__file__).parent / "recordings"
# Set to a folder to keep the "too short" utterances, for tuning.
DEBUG_SHORT_DIR: Path | None = None


def rms(pcm: bytes) -> float:
    """RMS with the frame's DC offset removed (the Atom Echo mic sits ~+1700)."""
    samples = array.array("h", pcm)
    if not samples:
        return 0.0
    mean = sum(samples) / len(samples)
    return math.sqrt(sum((s - mean) ** 2 for s in samples) / len(samples))


class StreamVad:
    """Silero VAD run frame by frame (16 kHz), for whether a voice is in each
    frame. In a noisy room (kids, a TV) the energy gate alone heard "speech"
    for the full 15s cap; Silero hears that there's no voice in it. Its own
    model, as it keeps state between chunks. Off without the silero-vad
    package (or --no-vad-end)."""
    CHUNK = 512        # samples Silero takes at 16 kHz
    THRESHOLD = 0.5

    def __init__(self):
        from silero_vad import load_silero_vad
        import numpy as np
        import torch
        self.np, self.torch = np, torch
        self.model = load_silero_vad()
        self.reset()

    @classmethod
    def load(cls, args) -> "StreamVad | None":
        if not getattr(args, "vad_end", True):
            return None
        try:
            return cls()
        except ImportError:
            return None

    def reset(self):
        self.model.reset_states()
        self.buf = self.np.zeros(0, dtype=self.np.float32)
        self.last = False

    def feed(self, pcm: bytes) -> bool:
        """Whether there's a voice in this frame (in any whole chunk it completes)."""
        audio = self.np.frombuffer(pcm, "<i2").astype(self.np.float32) / 32768
        self.buf = self.np.concatenate([self.buf, audio - audio.mean()])  # the mic sits at a DC offset
        heard = None
        with self.torch.no_grad():
            while len(self.buf) >= self.CHUNK:
                p = float(self.model(self.torch.from_numpy(self.buf[:self.CHUNK].copy()), 16000))
                self.buf = self.buf[self.CHUNK:]
                heard = bool(heard) or p > self.THRESHOLD
        if heard is not None:
            self.last = heard
        return self.last


class Endpointer:
    """Energy VAD: speech starts when a frame is well above the noise floor, and
    the utterance ends after enough trailing silence. A shorter silence first
    reports a pause, so a reply can get a head start. With Silero (StreamVad),
    "silence" is any frame without a voice in it, however loud the room is."""

    def __init__(self, args):
        self.ratio = args.speech_ratio
        self.min_level = args.min_level
        self.min_speech_frames = args.min_speech_ms // FRAME_MS
        self.end_silence_frames = args.end_silence_ms // FRAME_MS
        self.pause_frames = args.pause_ms // FRAME_MS
        self.max_frames = args.max_utterance_ms // FRAME_MS
        self.start_frames = max(1, args.start_ms // FRAME_MS)
        self.preroll_frames = 8
        # The mic pops when it switches on; skip that many frames after reset.
        self.settle_frames = 2
        self.noise = 50.0
        # Room calibration: frame levels collect here while it listens.
        self.heard: list[float] | None = None
        self.last_clarity = 0.0  # clarity() of the utterance that just ended
        self.started = 0.0       # when the current (or last) speech started
        self.vad = StreamVad.load(args)
        self.reset()

    def clarity(self) -> float:
        """How well this mic hears the speech so far: its average level while
        voiced over what it takes to start speech, so mics with more gain or a
        noisier spot (or a higher Calibrate room level) don't win just for that."""
        if not self.in_speech or not self.speech_frames:
            return 0.0
        return self.voiced_sum / self.speech_frames / max(self.noise * self.ratio, self.min_level)

    def measure(self, pcm: bytes):
        """Room calibration: note this frame's level instead of listening to it."""
        if self.heard is not None:
            self.heard.append(rms(pcm))

    def reset(self):
        self.settling = self.settle_frames
        self.frames: list[bytes] = []
        self.preroll: list[bytes] = []
        self.speech_frames = 0
        self.silence_frames = 0
        self.in_speech = False
        self.paused = False
        self.loud_run = 0
        self.voiced_sum = 0.0
        self.vad_heard = False  # Silero has heard a voice in this utterance

    def feed(self, pcm: bytes, motors: bool = False) -> tuple[str, bytes] | None:
        """("pause", speech so far) after a short silence, when it may be over;
        ("resume", b"") if they then carry on; ("end", utterance) once it's over.
        `motors`: a head's servos are moving, so a sound now can't start speech
        (it's the servo); the frame is still kept as pre-roll, so someone who
        starts talking right then doesn't lose their first word."""
        if self.settling:
            self.settling -= 1
            return None
        if motors and not self.in_speech:
            self.preroll = (self.preroll + [pcm])[-self.preroll_frames:]
            return None
        level = rms(pcm)
        loud = level > max(self.noise * self.ratio, self.min_level)
        # Once someone is talking, softer frames still count as speech: with
        # only the "loud" threshold, quieter syllables counted as silence and
        # sentences were cut off halfway.
        voiced = level > max(self.noise * VOICED_RATIO, self.min_level * VOICED_FRACTION)
        if not voiced:
            # Track the noise floor only from quiet frames.
            self.noise = min(0.95 * self.noise + 0.05 * level, MAX_NOISE)

        if not self.in_speech:
            self.preroll = (self.preroll + [pcm])[-self.preroll_frames:]
            # A click or a knock is one loud frame; speech stays loud a while.
            self.loud_run = self.loud_run + 1 if loud else 0
            if self.loud_run >= self.start_frames:
                self.in_speech = True
                self.frames = list(self.preroll)
                self.speech_frames = self.loud_run
                self.voiced_sum = level * self.loud_run
                self.started = time.monotonic()
                self.silence_frames = 0
                if self.vad:
                    self.vad.reset()
                    for frame in self.preroll:
                        self.vad.feed(frame)
                log.info("speech start (level %.0f, noise %.0f)", level, self.noise)
            return None

        self.frames.append(pcm)
        # Once Silero has heard their voice, loud but voiceless frames (chatter
        # across the room, a TV) are silence. Not before: it misses some quiet
        # openers ("hey Theo"), and ending on those cut the name off the request.
        if self.vad:
            if self.vad.feed(pcm):
                self.vad_heard = True
            elif self.vad_heard:
                voiced = False
        if voiced:
            self.speech_frames += 1
            self.voiced_sum += level
            self.silence_frames = 0
            if self.paused:
                self.paused = False
                return ("resume", b"")
        else:
            self.silence_frames += 1

        if self.silence_frames >= self.end_silence_frames or len(self.frames) >= self.max_frames:
            real = self.speech_frames >= self.min_speech_frames
            utterance = b"".join(self.frames)
            self.last_clarity = self.clarity()
            log.info("speech end: %s (%d ms, %d ms loud)", "utterance" if real else "too short, ignored",
                     len(self.frames) * FRAME_MS, self.speech_frames * FRAME_MS)
            if not real and DEBUG_SHORT_DIR:
                save_wav(DEBUG_SHORT_DIR / time.strftime("short-%H%M%S.wav"), utterance, 16000)
            self.reset()
            return ("end", utterance) if real else None
        if self.silence_frames == self.pause_frames and self.speech_frames >= self.min_speech_frames:
            self.paused = True
            return ("pause", b"".join(self.frames))
        return None


def load_wav(path: Path) -> tuple[bytes, int]:
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise SystemExit(f"{path}: need 16-bit PCM")
        pcm = w.readframes(w.getnframes())
        if w.getnchannels() > 1:
            # Keep the first channel.
            samples = array.array("h", pcm)
            pcm = samples[:: w.getnchannels()].tobytes()
        return pcm, w.getframerate()


def save_wav(path: Path, pcm: bytes, rate: int):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)


def save_recording(pcm: bytes, rate: int, args):
    name = RECORDINGS_DIR / time.strftime("utt-%Y%m%d-%H%M%S.wav")
    save_wav(name, pcm, rate)
    log.info("saved %s (rms %.0f)", name.name, rms(pcm))
    prune_recordings(args)


def prune_recordings(args):
    """Delete saved WAVs (recordings/ and its subfolders) older than
    --keep-recordings-min, then the oldest beyond --max-recordings."""
    if not RECORDINGS_DIR.is_dir():
        return
    files = sorted(RECORDINGS_DIR.rglob("*.wav"), key=lambda f: f.stat().st_mtime, reverse=True)
    cutoff = time.time() - args.keep_recordings_min * 60
    doomed = [f for i, f in enumerate(files)
              if i >= args.max_recordings or f.stat().st_mtime < cutoff]
    for f in doomed:
        f.unlink(missing_ok=True)
    if doomed:
        log.info("pruned %d old recording(s)", len(doomed))


def beeps(rate: int) -> bytes:
    """A little rising three-note 'boop boop beep'."""
    out = array.array("h")
    for freq, ms in [(523, 140), (0, 60), (659, 140), (0, 60), (784, 260)]:
        n = rate * ms // 1000
        for i in range(n):
            fade = min(1.0, i / 80, (n - i) / 80)  # avoid clicks
            out.append(int(9000 * fade * math.sin(2 * math.pi * freq * i / rate)) if freq else 0)
    return out.tobytes()


class ReplyStream:
    """One reply to the device, paced to real time and staying REPLY_LEAD_MS
    ahead of the speaker. Audio can be written in pieces as it's generated.
    With `track`, each frame also carries the jaw moves for its audio (and
    any eye cue), for heads the server drives (see animation.py)."""

    def __init__(self, ws: ServerConnection, rate: int, track: bool = False,
                 speaker_buffer_bytes: int | None = None, device_id: str = "device",
                 input_rate: int | None = None, quiet_jaw: bool = False, gain_db: float = 0.0):
        self.ws = ws
        self.gain = 10 ** (gain_db / 20)  # the head's own volume (Settings.volume)
        self.rate = rate
        self.input_rate = input_rate if input_rate is not None else rate
        self.track = track
        self.quiet_jaw = quiet_jaw  # skip the jaw's small moves (a servo's gears: animation.jaw_deadband)
        self.jaw = 0  # percent open, as last sent: pieces of a reply share the deadband
        self.sent = 0  # bytes of audio
        self.start = 0.0
        self.device_id = device_id
        self.speaker_buffer_bytes = speaker_buffer_bytes
        # Reserve startup buffering and one frame: pacing checks happen before
        # a frame is sent, and the device's playback clock starts after ours.
        self.lead = REPLY_LEAD_MS / 1000
        if speaker_buffer_bytes is not None:
            self.lead = max(0.0, min(REPLY_LEAD_MS / 1000,
                speaker_buffer_bytes / (rate * 2) - (REPLY_STARTUP_MS + REPLY_CHUNK_MS) / 1000))
        self.last_frame_at: float | None = None
        self.max_gap = 0.0
        self.max_send = 0.0
        self.delayed_frames = 0

    async def begin(self):
        msg = {"type": "audio_start", "sample_rate": self.rate, "format": "s16le", "channels": 1}
        if self.track:
            msg["jaw_ms"] = animation.JAW_MS
        await self.ws.send(json.dumps(msg))
        self.start = time.monotonic()
        log.info("audio pacing %s: lead %.0f ms, buffer %s bytes",
                 self.device_id, self.lead * 1000,
                 self.speaker_buffer_bytes if self.speaker_buffer_bytes is not None else "unknown")

    async def write(self, pcm: bytes, cue: int = animation.CUE_NONE, blinks: list[float] = ()):
        if pcm and self.input_rate != self.rate:
            import numpy as np
            from scipy.signal import resample_poly

            divisor = math.gcd(self.input_rate, self.rate)
            samples = resample_poly(np.frombuffer(pcm, "<i2").astype(np.float64),
                                    self.rate // divisor, self.input_rate // divisor)
            pcm = np.clip(np.rint(samples), -32768, 32767).astype("<i2").tobytes()
        chunk = self.rate * 2 * REPLY_CHUNK_MS // 1000
        if self.track:
            # From the audio before the volume: a quieter head mouths as wide.
            jaw = animation.jaw_track(pcm, self.rate)
            if self.quiet_jaw:
                jaw = animation.jaw_deadband(jaw, self.jaw)
                self.jaw = jaw[-1] if jaw else self.jaw
            frames = animation.jaw_frames(self._volume(pcm), self.rate, REPLY_CHUNK_MS, cue, blinks, jaw)
        else:
            pcm = self._volume(pcm)
            frames = (pcm[offset:offset + chunk] for offset in range(0, len(pcm), chunk))
        for frame in frames:
            now = time.monotonic()
            queued = self.sent / (self.rate * 2) - (now - self.start)
            if queued < 0:
                # We fell behind (slow TTS) and the speaker ran dry; pace from now.
                self.start -= queued
                queued = 0
            if queued > self.lead:
                await asyncio.sleep(queued - self.lead)
            sending_at = time.monotonic()
            gap = sending_at - self.last_frame_at if self.last_frame_at is not None else 0.0
            await self.ws.send(frame)
            sent_at = time.monotonic()
            send_time = sent_at - sending_at
            self.max_gap = max(self.max_gap, gap)
            self.max_send = max(self.max_send, send_time)
            if gap > REPLY_DELAY_MS / 1000 or send_time > REPLY_DELAY_MS / 1000:
                self.delayed_frames += 1
                log.warning("audio delay %s: frame gap %.0f ms, send blocked %.0f ms, "
                            "audio sent %.2f s", self.device_id, gap * 1000, send_time * 1000,
                            self.sent / (self.rate * 2))
            self.last_frame_at = sent_at
            self.sent += len(frame) - (2 + frame[0] if self.track else 0)

    def _volume(self, pcm: bytes) -> bytes:
        if self.gain == 1 or not pcm:
            return pcm
        import numpy as np

        samples = np.frombuffer(pcm, "<i2").astype(np.float64) * self.gain
        return np.clip(np.rint(samples), -32768, 32767).astype("<i2").tobytes()

    async def end(self):
        await self.ws.send(json.dumps({"type": "audio_end"}))
        log.info("reply sent (%.1f s)", self.sent / (self.rate * 2))
        log.info("audio timing %s: max frame gap %.0f ms, max send blocked %.0f ms, "
                 "delayed frames %d", self.device_id, self.max_gap * 1000,
                 self.max_send * 1000, self.delayed_frames)


async def stream_reply(ws: ServerConnection, pcm: bytes, rate: int):
    reply = ReplyStream(ws, rate)
    await reply.begin()
    await reply.write(pcm)
    await reply.end()


async def handle(ws: ServerConnection, args, room):
    peer = peer_label(ws)
    log.info("device connected (%s)", peer)
    if room:
        await room.serve(ws, Endpointer(args), peer)
        log.info("device %s disconnected (%s)", peer, close_detail(ws))
        return

    # Test modes: beep, echo or a canned WAV after each utterance.
    mic_rate = 16000
    state = "listening"
    endpointer = Endpointer(args)
    try:
        async for message in ws:
            if isinstance(message, str):
                msg = json.loads(message)
                kind = msg.get("type")
                if kind == "hello":
                    mic_rate = msg.get("mic", {}).get("sample_rate", mic_rate)
                    log.info("hello: %s", msg)
                elif kind == "listening":
                    state = "listening"
                    endpointer.reset()
                elif kind == "playback_done":
                    log.info("device finished playing reply")
                continue

            if state != "listening":
                continue  # half duplex: shouldn't happen, but ignore stragglers
            event = endpointer.feed(message)
            if event is None or event[0] != "end":
                continue
            utterance = event[1]
            state = "replying"
            if args.save:
                save_recording(utterance, mic_rate, args)
            if args.echo:
                await stream_reply(ws, utterance, mic_rate)
            elif args.reply:
                await stream_reply(ws, *args.reply_audio)
            else:
                await stream_reply(ws, beeps(16000), 16000)
    except ConnectionClosed:
        pass
    log.info("device %s disconnected", peer)


def lan_ip() -> str:
    """The address other machines on the LAN reach us at (no packet is sent)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]


async def advertise(port: int) -> AsyncZeroconf:
    ip = lan_ip()
    info = AsyncServiceInfo(
        "_robohead._tcp.local.",
        f"Robo Head Server ({socket.gethostname()})._robohead._tcp.local.",
        addresses=[socket.inet_aton(ip)],
        port=port,
        properties={"path": "/ws", "protocol": "1"},
    )
    zc = AsyncZeroconf(ip_version=IPVersion.V4Only)
    await zc.async_register_service(info)
    log.info("advertising _robohead._tcp at %s:%d", ip, port)
    return zc


def load_ai(args):
    """The --ai pipeline, imported only when asked for so the plain stub needs no
    heavy dependencies."""
    from types import SimpleNamespace

    import pipeline
    import web

    try:
        settings = web.Settings(Path(__file__).parent, {
            "persona": args.persona, "voice": args.voice,
            "voice_steps": args.voice_steps, "voice_gain": args.voice_gain})
    except ValueError as e:
        raise SystemExit(str(e))
    client = pipeline.make_client()
    args.stt = args.stt or pipeline.default_stt(pipeline.APPLE_SILICON, pipeline.has_cohere(client))
    if args.stt == "cohere" and not pipeline.has_cohere(client):
        raise SystemExit("--stt cohere needs COHERE_API_KEY; without it use --stt whisper "
                         "(or --stt local on Apple silicon)")
    if args.stt == "local" and not pipeline.APPLE_SILICON:
        raise SystemExit("--stt local runs Parakeet on MLX, which needs Apple silicon; use --stt whisper or cohere")
    log.info("speech-to-text: %s", {"local": "Parakeet (local)", "cohere": "Cohere Transcribe",
                                    "whisper": "Whisper (local)"}[args.stt])
    transcribe = {"local": pipeline.LocalTranscriber, "whisper": pipeline.WhisperTranscriber,
                  "cohere": lambda: pipeline.Transcriber(client)}[args.stt]()
    pipeline.load_vad()  # now, not on the first thing anyone says
    log.info("default persona %r, voice %r", settings.values["persona"],
             settings.values["voice"] or "(invented)")
    import threading
    import relay
    threading.Thread(target=relay.warmup, daemon=True, name="chorus-warmup").start()
    import sandbox
    threading.Thread(target=sandbox.prepare, daemon=True, name="sandbox-prepare").start()
    import share
    camera = share.Camera()
    return SimpleNamespace(
        is_rate_limit=pipeline.is_rate_limit,
        memory=pipeline.memory,
        settings=settings,
        transcribe=transcribe,
        new_brain=lambda prompt, model: pipeline.Brain(client, prompt, model=model, view=camera.now),
        group_prompt=pipeline.group_prompt,
        persona_bio=pipeline.persona_bio,
        is_filler=pipeline.is_filler,
        plan_scene=lambda request, cast: pipeline.plan_scene(client, request, cast),
        generate_character=lambda idea, taken, name: pipeline.generate_character(client, idea, taken, name),
        voice_tags=lambda description: pipeline.voice_tags(client, description),
        scene_prompt=pipeline.scene_prompt,
        is_scene_request=pipeline.is_scene_request,
        is_scene_stop=pipeline.is_scene_stop,
        is_stop_command=pipeline.is_stop_command,
        wake_word=pipeline.wake_word,
        volume_command=pipeline.volume_command,
        is_unison_call=pipeline.is_unison_call,
        is_sing_call=pipeline.is_sing_call,
        is_group_sing=pipeline.is_group_sing,
        write_song=lambda request, name, bio: pipeline.write_song(client, request, name, bio),
        song_sheet=lambda request: pipeline.song_sheet(client, request),
        is_story_call=pipeline.is_story_call,
        is_deep_call=pipeline.is_deep_call,
        is_code_request=pipeline.is_code_request,
        deep_handoff=lambda request, lead, bio, helpers: pipeline.deep_handoff(client, request, lead, bio, helpers),
        deep_musings=lambda request, lead, helpers, tasks, thinking: pipeline.deep_musings(
            client, request, lead, helpers, tasks, thinking),
        mutter_style=lambda persona: pipeline.mutter_style(client, persona),
        # Python once the sandbox is ready (it may still be building at first);
        # web search if there's a Tavily key.
        deep_stream=lambda: dict(model=pipeline.DEEP_MODEL, budget=pipeline.DEEP_THINKING_BUDGET,
                                 max_tokens=pipeline.DEEP_THINKING_BUDGET + 600,
                                 tools={**(pipeline.python_tool(sandbox.run_python) if sandbox.ready() else {}),
                                        **pipeline.web_search_tool()} or None),
        wants_scene=lambda text, names: pipeline.wants_scene(client, text, names),
        hands_over=lambda text, names: pipeline.hands_over(client, text, names),
        addressed=lambda text, names, recent: pipeline.addressed(client, text, names, recent),
        should_continue=lambda names, history: pipeline.should_continue(client, names, history),
        pick_funniest=lambda host, goal, drafts, recent=(), guests=(): pipeline.pick_funniest(
            client, host, goal, drafts, recent, guests),
        cast_script=lambda roles, heads: pipeline.cast_script(client, roles, heads),
        pick_reactions=lambda speaker, line, listeners, recent, show="": pipeline.pick_reactions(
            client, speaker, line, listeners, recent, show),
        find_poem=lambda request: pipeline.find_poem(client, request),
        hive_text=lambda request, names, recent: pipeline.hive_text(
            client, request, names, recent,
            "\n".join(filter(None, (settings.scenarios.prompt(), settings.knowledge())))),
        knowledge_prompt=lambda: pipeline.knowledge_prompt(settings.knowledge(), settings.scenarios.prompt()),
        describe_share=lambda shared: pipeline.describe_share(client, shared),
        camera=camera,
        # Everyday replies may search too, when it's switched on, and run
        # Python once the sandbox is ready.
        web_search_tool=lambda: pipeline.web_search_tool() if settings.values.get("web_search") else {},
        python_tool=lambda: pipeline.python_tool(sandbox.run_python) if sandbox.ready() else {},
        log_tool=lambda: pipeline.log_tool(read_log),
        local_stt=args.stt in ("local", "whisper"),
        voice=pipeline.load_voice(args.tts),
        tts_rate=pipeline.TTS_RATE,
    )


def start_web(args, ai, room, loop: asyncio.AbstractEventLoop):
    """The config page runs on its own thread; these hop onto the event loop."""
    from types import SimpleNamespace

    import web

    def on_loop(coro):
        return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=10)

    async def status():
        return room.status()

    async def scene_status():
        return room.scene_status()

    async def fresh_start():
        forgot = await room.fresh_start()
        LOG_BUFFER.forget()
        return forgot

    async def interview_status():
        return room.interview_status()

    async def direct_interview(to, text, keep, call_next):
        return room.direct_interview(to, text, keep, call_next)

    async def script_status():
        return room.script_status()

    api = SimpleNamespace(
        status=lambda: on_loop(status()),
        say=lambda text, device_id, voice=None, together=False:
            on_loop(room.say(text, device_id, voice, together)),
        converse=lambda topic: on_loop(room.converse(topic)),
        instructions_changed=lambda: loop.call_soon_threadsafe(room.instructions_changed),
        nudges=lambda: room.nudges,
        recast=lambda device_id, old, new: on_loop(room.recast(device_id, old, new)),
        share=lambda shared: on_loop(room.share(shared)),
        scene_status=lambda: on_loop(scene_status()),
        start_scene=lambda request: on_loop(room.start_scene(request)),
        end_scene=lambda: on_loop(room.end_scene()),
        interview_status=lambda: on_loop(interview_status()),
        start_interview=lambda demo=None: on_loop(room.start_interview(demo)),
        end_interview=lambda: on_loop(room.end_interview()),
        direct_interview=lambda to, text="", keep=False, call_next=False:
            on_loop(direct_interview(to, text, keep, call_next)),
        script_status=lambda: on_loop(script_status()),
        cast_script=lambda text: on_loop(room.cast_script(text)),
        start_script=lambda text, cast=None, title="": on_loop(room.start_script(text, cast, title)),
        end_script=lambda: on_loop(room.end_script()),
        script_cue=lambda: on_loop(room.script_cue()),
        wrap_up=lambda: on_loop(room.wrap_up()),
        stop=lambda pause=None: on_loop(room.stop(pause)),
        fresh_start=lambda: on_loop(fresh_start()),
        paused=lambda: room.paused,
        preview=lambda device_id, key, value: on_loop(room.preview(device_id, key, value)),
        save_calibration=lambda device_id, values: on_loop(room.save_calibration(device_id, values)),
        end_calibration=lambda device_id: on_loop(room.end_calibration(device_id)),
        listen_room=lambda: on_loop(room.listen_room()),
        log_since=LOG_BUFFER.since,
        started=STARTED,
    )
    # The page has no login of its own (only Cloudflare Access, through a
    # tunnel), so by default it's only open on this computer. A tunnel reaches
    # it there too; --web-host 0.0.0.0 opens it (as an admin) to the whole LAN.
    lan_page = args.web_host not in ("127.0.0.1", "localhost", "::1")
    https_port = args.web_https_port if lan_page else 0
    web.start(web.WebApp(ai.settings, ai, api, args.port), args.web_host, args.web_port, https_port, lan_ip())
    if lan_page:
        log.info("config page at http://localhost:%d (or http://%s:%d from other devices)",
                 args.web_port, lan_ip(), args.web_port)
    else:
        log.info("config page at http://localhost:%d (this computer only; --web-host 0.0.0.0 "
                 "opens it to the LAN)", args.web_port)
    log.info("  virtual heads on the stage at http://localhost:%d/stage", args.web_port)
    if https_port:
        log.info("  and https://%s:%d, where phones can record voices (accept the certificate "
                 "warning once)", lan_ip(), args.web_https_port)


async def watch_loop(every: float = 0.25, warn: float = 1.0):
    """Logs when the event loop stalls: while it's stuck, pings go unanswered
    and audio stops flowing, and heads give up and reconnect."""
    loop = asyncio.get_running_loop()
    while True:
        t = loop.time()
        await asyncio.sleep(every)
        late = loop.time() - t - every
        if late > warn:
            log.warning("event loop stalled for %.1f s", late)


async def main():
    from keysetup import load_env
    load_env(Path(__file__).parent / ".env")
    # Same test as pipeline.APPLE_SILICON, without importing the --ai dependencies.
    apple_silicon = sys.platform == "darwin" and platform.machine() == "arm64"
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-mdns", action="store_true", help="don't advertise on the LAN")
    p.add_argument("--echo", action="store_true", help="reply with the utterance itself")
    p.add_argument("--reply", type=Path, help="reply with this 16-bit WAV file")
    p.add_argument("--save", action="store_true", help="save utterances to recordings/")
    p.add_argument("--keep-recordings-min", type=float, default=30,
                   help="delete saved recordings older than this many minutes (checked at startup and on each save)")
    p.add_argument("--max-recordings", type=int, default=500,
                   help="keep at most this many saved recordings, newest first")
    p.add_argument("--ai", action="store_true",
                   help="answer for real: speech-to-text -> chat model (Cohere or OpenRouter) -> OmniVoice; several "
                        "heads share one room and can talk to each other")
    p.add_argument("--stt", choices=["local", "whisper", "cohere"], default=None,
                   help="speech-to-text: local = Parakeet on this Mac (free, ~0.1s; Apple silicon only); "
                        "whisper = Whisper locally via faster-whisper (free; NVIDIA GPU, else CPU); "
                        "cohere = Cohere Transcribe (API, needs COHERE_API_KEY). Default: local on "
                        "Apple silicon, else cohere with a Cohere key, else whisper")
    p.add_argument("--tts", choices=["mlx", "torch"], default="mlx" if apple_silicon else "torch",
                   help="OmniVoice backend: mlx (Apple silicon) or torch (PyTorch, for an NVIDIA "
                        "GPU). Default: mlx on Apple silicon, else torch")
    p.add_argument("--web-port", type=int, default=8080, help="config page port (0 = off)")
    p.add_argument("--web-host", default="127.0.0.1",
                   help="config page address: 127.0.0.1 (the default) keeps it on this computer; "
                        "0.0.0.0 lets other devices on the LAN in, as admins, and turns on the "
                        "HTTPS port so phones can record voices")
    p.add_argument("--web-https-port", type=int, default=8443,
                   help="HTTPS config page port, so phones can record voices (0 = off; only with --web-host 0.0.0.0)")
    # These four override settings.json, which the config page writes.
    p.add_argument("--persona", help="system prompt from personas/<name>.txt, e.g. ivy")
    p.add_argument("--voice", help="voice to clone from voices/<name>.wav, e.g. ivy")
    p.add_argument("--voice-steps", type=int, help="OmniVoice quality steps (32 = better, ~2x slower)")
    p.add_argument("--voice-gain", type=float,
                   help="dB of extra loudness for the reply voice (soft-limited, so it won't clip)")
    p.add_argument("--speech-ratio", type=float, default=3.0, help="speech = this x noise floor")
    p.add_argument("--min-level", type=float, default=120, help="speech RMS never below this")
    # Servo moves (blinks, jaws), heard by the other heads' mics, count as up to
    # ~900ms of sound once softer "voiced" frames extend them, so this was 900.
    # Now the server drives the servos and ignores the mics while they move, and
    # any minimum dropped real speech ("ok good stuff", "hello who are you"), so
    # it's off. Set it (e.g. 600) if heads on old firmware get their servos
    # transcribed.
    p.add_argument("--min-speech-ms", type=int, default=0,
                   help="speech shorter than this is noise (servo blinks, clicks)")
    p.add_argument("--start-ms", type=int, default=120,
                   help="speech starts after this long loud, so a click or knock doesn't count")
    p.add_argument("--end-silence-ms", type=int, default=900)
    p.add_argument("--pause-ms", type=int, default=360,
                   help="silence after which --ai starts on a reply early, in case they've finished")
    p.add_argument("--max-utterance-ms", type=int, default=15000)
    p.add_argument("--no-vad-end", dest="vad_end", action="store_false",
                   help="end utterances on loudness alone, not on Silero hearing no voice")
    args = p.parse_args()
    if args.reply:
        args.reply_audio = load_wav(args.reply)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger().addHandler(LOG_BUFFER)
    prune_recordings(args)
    watchdog = asyncio.create_task(watch_loop())  # noqa: F841 (kept so it isn't collected)
    room = None
    if args.ai:
        from room import Room

        import keysetup
        if keysetup.missing() and args.web_port:
            # No key yet: ask for one on the config page's port, then carry on.
            await asyncio.to_thread(keysetup.ask_in_browser, Path(__file__).parent / ".env",
                                    args.web_host, args.web_port)
        ai = load_ai(args)
        room = Room(ai, args, lambda head: ReplyStream(
                        head.ws, HEAD_REPLY_RATE, track=head.drive,
                        speaker_buffer_bytes=head.speaker_buffer_bytes, device_id=head.device_id,
                        input_rate=ai.tts_rate, quiet_jaw=head.noisy("jaw"),
                        gain_db=ai.settings.volume(head.device_id)),
                    lambda pcm, rate: save_recording(pcm, rate, args))
        loop = asyncio.get_running_loop()
        ai.settings.on_change = lambda: loop.call_soon_threadsafe(room.prepare_fillers)
        # The voices likely to be needed, before any head connects (from the
        # disk cache after the first time).
        room.prepare_fillers()
    async with serve(lambda ws: handle(ws, args, room), args.host, args.port, max_size=2**20):
        log.info("listening on ws://%s:%d/ws", args.host, args.port)
        if room and args.web_port:
            start_web(args, ai, room, asyncio.get_running_loop())
        zc = None if args.no_mdns else await advertise(args.port)
        if room and args.web_port:
            # Last, below the startup log, so it's what's left on the screen.
            print(f"\n  Medusa is ready: http://localhost:{args.web_port}\n", flush=True)
        try:
            await asyncio.Future()
        finally:
            if zc:
                await zc.async_close()


if __name__ == "__main__":
    asyncio.run(main())
