"""Config page for --ai: pick the persona and voice, add voices, try lines out
in the browser or on the head. Served by a small stdlib HTTP server on its own
thread and port (--web-port). Changes apply live and are saved to
settings.json, so they survive a restart.

Personas are personas/<name>.txt (a system prompt). Voices are
voices/<name>.wav plus voices/<name>.txt (what is said in the clip).
"""

import base64
import io
import json
import logging
import os
import re
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np
from scipy.signal import resample_poly

import characters
import headprint
import meet
import people
import pipeline
import room
import scenarios
import share

log = logging.getLogger("robo-stub")

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
DEFAULT_PERSONA = "robot"
# Log lines that mean the model provider (Cohere or OpenRouter) turned us away,
# and how far back they count.
MODEL_TROUBLE = re.compile(r"\b429\b|rate.?limit|per-month|TooManyRequests", re.IGNORECASE)
MODEL_TROUBLE_S = 15 * 60
# Personas, voice transcripts and settings are read and written as UTF-8
# explicitly: Windows would otherwise use its ANSI code page and garble them.
# Saved voice clips are stored at the TTS rate.
CLIP_RATE = pipeline.TTS_RATE


class Settings:
    """The live settings, shared by the server and the web page: the default
    character ("persona") and voice, which character each head plays (keyed by
    device ID), voice quality and conversation mode."""

    def __init__(self, base: Path, overrides: dict):
        self.base = base
        self.personas_dir = base / "personas"
        self.voices_dir = base / "voices"
        self.file = base / "settings.json"
        self.lock = threading.Lock()
        self.personas_dir.mkdir(exist_ok=True)
        self.voices_dir.mkdir(exist_ok=True)
        default = self.personas_dir / f"{DEFAULT_PERSONA}.txt"
        if not default.exists():
            default.write_text(pipeline.SYSTEM_PROMPT + "\n", encoding="utf-8")

        self.values = {"persona": DEFAULT_PERSONA, "voice": "", "voice_steps": 16, "voice_gain": 0.0,
                       # A reply's first clause, when nothing pre-rendered goes
                       # first, at this many steps instead (0: the same): half the
                       # wait for first words at the usual 24-26 (room.Turn).
                       "first_steps": 12,
                       # Heads answer each other, up to max_lines lines before
                       # they wait for a person again.
                       "conversation": True, "max_lines": 6,
                       # 0..100: how readily another head chimes in (see
                       # Room._decide_next); low means they mostly stop after one.
                       "chattiness": 30,
                       # Heads whose firmware lets the server drive the servos:
                       # seconds between blinks, and surprised eyes on
                       # surprising lines.
                       "blink_min_s": 3.0, "blink_max_s": 8.0, "surprise": True,
                       # Listening heads laugh, "mm" or "yeah" while another
                       # talks (Room._listener_reactions).
                       "reactions": True,
                       # Heads may look things up on the web mid-reply
                       # (announcing it first); needs TAVILY_API_KEY.
                       "web_search": False,
                       # The Home page's instructions for every head, in each
                       # prompt; nudged to follow them after this long quiet (0: never).
                       "instructions": "", "nudge_quiet_s": 0,
                       # Another voice assistant in the room: its wake words,
                       # comma-separated. The heads keep quiet when one starts a
                       # sentence, and while it answers (Room.yielding). "": none.
                       "yield_to": "Alexa",
                       # device ID -> {"character", "calibration", "volume"}; no character
                       # means the default one.
                       "heads": {}}
        if self.file.exists():
            self.values.update(json.loads(self.file.read_text(encoding="utf-8")))
        # Command-line flags win over what was saved.
        self.values.update({k: v for k, v in overrides.items() if v is not None})
        self._check(self.values)
        self.characters = characters.Characters(base)
        # Heads used to pick a persona, voice and name each; now they pick a
        # character (the persona), which brings its own name and voice.
        for own in self.values["heads"].values():
            if "persona" in own and "character" not in own:
                own["character"] = own.pop("persona")
                own.pop("voice", None)
                own.pop("name", None)
        self._save()
        # Called after any change (the room re-renders fillers for new voices).
        self.on_change = lambda: None
        self.access = people.Access(base)
        self.scenarios = scenarios.Scenarios(self)

    def may_play(self, email: str | None, device_id: str) -> bool:
        """Whether a stage window logged in as `email` may join the room as
        `device_id`: a guest only as a character of their own, or a shared
        one, that isn't backstage."""
        role = self.access.role(email)
        if role == "admin":
            return True
        name = characters.stage_character(device_id)
        if role != "guest" or not name or not self.characters.exists(name):
            return False
        info = self.characters.info(name)
        return (info.get("owner") == email or info.get("shared", False)) and not info.get("backstage")

    def _save(self):
        self.file.write_text(json.dumps(self.values, indent=2) + "\n", encoding="utf-8")

    def _check_persona(self, name: str):
        if not (self.personas_dir / f"{name}.txt").exists():
            raise ValueError(f"no persona {name!r} in personas/")

    def _check_voice(self, name: str):
        if name and not (self.voices_dir / f"{name}.wav").exists():
            raise ValueError(f"no voice {name!r} in voices/")

    def _check(self, values: dict):
        self._check_persona(values["persona"])
        self._check_voice(values["voice"])
        if not 4 <= int(values["voice_steps"]) <= 64:
            raise ValueError("voice_steps must be 4..64")
        if not (int(values["first_steps"]) == 0 or 4 <= int(values["first_steps"]) <= 64):
            raise ValueError("first_steps must be 0 (off) or 4..64")
        if not -12 <= float(values["voice_gain"]) <= 18:
            raise ValueError("voice_gain must be -12..18 dB")
        if not 0 <= int(values["chattiness"]) <= 100:
            raise ValueError("chattiness must be 0..100")
        if not 0 <= int(values["nudge_quiet_s"]) <= 3600:
            raise ValueError("nudge_quiet_s must be 0..3600")
        if not 0 <= int(values["max_lines"]) <= 30:
            raise ValueError("max_lines must be 0..30")
        if not 1 <= float(values["blink_min_s"]) <= float(values["blink_max_s"]) <= 60:
            raise ValueError("blinks must be 1..60 s apart, min no more than max")

    def update(self, changes: dict):
        with self.lock:
            values = {**self.values, **{k: v for k, v in changes.items()
                                        if k in self.values and k != "heads"}}
            values["voice_steps"] = int(values["voice_steps"])
            values["first_steps"] = int(values["first_steps"])
            values["voice_gain"] = float(values["voice_gain"])
            values["max_lines"] = int(values["max_lines"])
            values["chattiness"] = int(values["chattiness"])
            values["conversation"] = bool(values["conversation"])
            values["blink_min_s"] = float(values["blink_min_s"])
            values["blink_max_s"] = float(values["blink_max_s"])
            values["surprise"] = bool(values["surprise"])
            values["reactions"] = bool(values["reactions"])
            values["web_search"] = bool(values["web_search"])
            values["instructions"] = str(values["instructions"]).strip()[:1000]
            values["nudge_quiet_s"] = int(values["nudge_quiet_s"] or 0)
            values["yield_to"] = str(values["yield_to"]).strip()[:100]
            self._check(values)
            self.values = values
            self._save()
        log.info("settings: %s", {k: v for k, v in values.items() if k != "heads"})
        self.on_change()

    # --- Per head ---

    def saw_head(self, device_id: str):
        with self.lock:
            if device_id and device_id not in self.values["heads"]:
                self.values["heads"][device_id] = {}
                self._save()

    def head(self, device_id: str) -> dict:
        """The head's character and the name, persona and voice that come
        with it. A stage head always plays its own character; others play the
        one picked for them, or the default."""
        own = self.values["heads"].get(device_id, {})
        persona = characters.stage_character(device_id) or own.get("character") or self.values["persona"]
        if not self.characters.exists(persona):
            persona = self.values["persona"]
        info = self.characters.info(persona)
        voice = info["voice"] or self.values["voice"]
        if voice and not (self.voices_dir / f"{voice}.wav").exists():
            voice = self.values["voice"]
        return {"name": info["title"], "persona": persona, "character": persona, "voice": voice,
                "model": info.get("model", "")}

    def volume(self, device_id: str) -> float:
        """The head's own volume, in dB: some speakers are louder than others."""
        return float(self.values["heads"].get(device_id, {}).get("volume", 0))

    def forget_head(self, device_id: str):
        with self.lock:
            if self.values["heads"].pop(device_id, None) is not None:
                self._save()
        self.on_change()

    def backup_calibration(self, device_id: str, values: dict[str, int]):
        """The server's copy of what a head has stored ({setting: value}), for
        if its flash is wiped."""
        keep = {k: int(v) for k, v in values.items()}
        with self.lock:
            own = self.values["heads"].setdefault(device_id, {})
            if own.get("calibration") != keep:
                own["calibration"] = keep
                self._save()

    def set_mic_level(self, device_id: str, level: int):
        """Calibrate room's start threshold for this head's mic."""
        with self.lock:
            self.values["heads"].setdefault(device_id, {})["mic_level"] = int(level)
            self._save()

    def update_head(self, device_id: str, changes: dict):
        """`changes` may set "character" (None: back to the default) and
        "volume" (dB, on top of the voices' loudness; 0: as is)."""
        with self.lock:
            own = dict(self.values["heads"].get(device_id, {}))
            if "character" in changes:
                if changes["character"] is None:
                    own.pop("character", None)
                else:
                    self._check_persona(str(changes["character"]))
                    own["character"] = str(changes["character"])
            if "volume" in changes:
                volume = float(changes["volume"] or 0)
                if not -24 <= volume <= 6:
                    raise ValueError("volume must be -24..6 dB")
                if volume:
                    own["volume"] = volume
                else:
                    own.pop("volume", None)
            self.values["heads"][device_id] = own
            self._save()
        log.info("head %s: %s", device_id, self.head(device_id))
        self.on_change()

    # --- Lookups ---

    def prompt(self, persona: str) -> str:
        return (self.personas_dir / f"{persona}.txt").read_text(encoding="utf-8").strip()

    def knowledge(self) -> str:
        """What every head knows, whatever its persona (knowledge.txt)."""
        path = self.base / "knowledge.txt"
        return path.read_text(encoding="utf-8").strip() if path.exists() else ""

    def save_knowledge(self, text: str):
        (self.base / "knowledge.txt").write_text(text.strip() + "\n", encoding="utf-8")
        log.info("shared knowledge saved (%d chars)", len(text.strip()))

    def voice_kwargs(self, voice: str) -> dict:
        ref = self.voices_dir / f"{voice}.wav" if voice else None
        return dict(
            steps=self.values["voice_steps"],
            ref_audio=str(ref) if ref else None,
            ref_text=ref.with_suffix(".txt").read_text(encoding="utf-8").strip() if ref else None,
            gain_db=self.values["voice_gain"],
        )

    def in_use(self, kind: str, name: str) -> str:
        """Who uses this persona (character) or voice, for a page message; "" if nobody."""
        if self.values[kind] == name:
            return "it's the default"
        if kind == "voice":
            users = [c["title"] for c in self.characters.all() if c["voice"] == name]
        else:
            users = [self.head(h)["name"] for h in self.values["heads"]
                     if not characters.stage_character(h) and self.head(h)["persona"] == name]
        return f"{', '.join(users)} use{'s' if len(users) == 1 else ''} it" if users else ""

    def personas(self) -> list[dict]:
        return [{"name": p.stem, "text": p.read_text(encoding="utf-8").strip()}
                for p in sorted(self.personas_dir.glob("*.txt"))]

    def voices(self) -> list[dict]:
        out = []
        for p in sorted(self.voices_dir.glob("*.wav")):
            with wave.open(str(p)) as w:
                seconds = w.getnframes() / w.getframerate()
            txt = p.with_suffix(".txt")
            text = txt.read_text(encoding="utf-8").strip() if txt.exists() else ""
            out.append({"name": p.stem, "text": text, "seconds": round(seconds, 1)})
        return out


# Voice clips are normalised so the loudest moment sits here, however quiet the
# mic was (phone recordings came in ~30dB below Ivy's clip).
CLIP_PEAK = 0.9
MAX_CLIP_GAIN_DB = 45
# 50ms frames at the ends count as silence when they're this far below the
# loudest frame, or within NOISE_MARGIN_DB of the recording's own background
# hiss. (A fixed -45dB threshold cut the quiet ends of words off quiet phone
# recordings, and left turned-up hiss in.)
SILENCE_BELOW_PEAK_DB = 40
NOISE_MARGIN_DB = 8
TRIM_PADDING_S = 0.15
FADE_MS = 10


def to_clip(data: bytes) -> bytes:
    """Any audio file -> 24kHz mono 16-bit WAV: level normalised, then silence
    trimmed off both ends."""
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "in"
        src.write_bytes(data)
        result = subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-i", str(src), "-ac", "1", "-ar", str(CLIP_RATE),
             "-f", "f32le", "-"], capture_output=True)
        if result.returncode != 0 or not result.stdout:
            raise ValueError(f"couldn't read that audio: {result.stderr.decode(errors='ignore').strip()[:200]}")
    audio = np.frombuffer(result.stdout, "<f4").astype(np.float64)
    audio -= audio.mean()

    peak = float(np.abs(audio).max()) if len(audio) else 0.0
    if peak < 1e-5:
        raise ValueError("that recording is silent; check the microphone")
    audio *= min(CLIP_PEAK / peak, 10 ** (MAX_CLIP_GAIN_DB / 20))

    frame = CLIP_RATE // 20
    levels = np.array([np.sqrt(np.mean(audio[i:i + frame] ** 2))
                       for i in range(0, max(len(audio) - frame, 1), frame)])
    noise = np.percentile(levels, 10)
    threshold = max(levels.max() * 10 ** (-SILENCE_BELOW_PEAK_DB / 20), noise * 10 ** (NOISE_MARGIN_DB / 20))
    loud = np.nonzero(levels > threshold)[0]
    pad = int(TRIM_PADDING_S * CLIP_RATE)
    start = max(0, loud[0] * frame - pad)
    end = min(len(audio), (loud[-1] + 1) * frame + pad)
    audio = audio[start:end]
    # Fade the ends in and out: a clip starting or stopping on a click gets
    # cloned as a blip at the start of every line.
    n = min(CLIP_RATE * FADE_MS // 1000, len(audio) // 2)
    if n:
        audio[:n] *= np.linspace(0, 1, n)
        audio[-n:] *= np.linspace(1, 0, n)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(CLIP_RATE)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
    return buf.getvalue()


def wav_pcm(clip: bytes) -> tuple[bytes, int]:
    with wave.open(io.BytesIO(clip)) as w:
        return w.readframes(w.getnframes()), w.getframerate()


class WebApp:
    def __init__(self, settings: Settings, ai, room, ws_port: int = 8765):
        self.settings = settings
        self.ai = ai
        # Thread-safe wrappers around the Room: status(), say(text, device_id),
        # converse(topic).
        self.room = room
        web = Path(__file__).parent / "web"
        self.page = (web / "index.html").read_bytes()
        self.stage = (web / "stage.html").read_bytes()
        self.face_js = (web / "face.js").read_bytes()
        self.favicon = (web / "favicon.svg").read_bytes()
        self.characters = settings.characters
        # The stage joins the room as heads, on the heads' WebSocket.
        self.ws_port = ws_port
        # Heads in Google Meet calls, each as a member of its own (meet.py).
        self.meet = meet.Meet(self.characters, ws_port)
        # Browsers only allow the mic on secure pages; set by start() when HTTPS is on.
        self.https_url = ""

    def state(self, email: str | None = "", role: str = "admin") -> dict:
        if role == "guest":
            return self.guest_state(email)
        access, admin = self.settings.access, self.admin_state()
        return {**admin, "role": "admin", "me": email,
                "people": access.listing(), "people_ready": admin["health"]["access"]["ok"], "meet": self.meet.status(),
                "people_synced": bool(access.cloudflare)}

    def guest_state(self, email: str) -> dict:
        """What a guest's page needs: their own characters, the voices and
        voice settings, and nothing about the room, the heads or the others."""
        keep = ("voice", "voice_steps", "voice_gain", "first_steps")
        mine = self.guest_voices(email)
        return {**{k: self.settings.values[k] for k in keep}, "role": "guest", "me": email,
                "heads": [], "characters": self.characters.for_guest(email),
                "voices": [v for v in self.settings.voices() if v["name"] in mine],
                "knowledge": "", "search_key": False, "https_url": "", "scene": None, "interview": None, "script": None,
                "paused": False,
                "guest_limit": people.GUEST_CHARACTERS}

    def guest_voices(self, email: str) -> set[str]:
        """The voices a guest may use: their own characters' and the shared ones'.
        The rest are other people's clones."""
        return {c["voice"] for c in self.characters.for_guest(email) if c["voice"]}

    def admin_state(self) -> dict:
        connected = {h["id"]: h for h in self.room.status()}
        heads = []
        for device_id, own in self.settings.values["heads"].items():
            live = connected.get(device_id)
            heads.append({"id": device_id, **self.settings.head(device_id), "own": own,
                          "connected": bool(live), "idle": bool(live and live["idle"]),
                          "driven": bool(live and live.get("drive")),
                          "body": live["body"] if live else None,
                          # What the head reports (None: offline or old firmware),
                          # and the server's backup copy.
                          "calibration": live["calibration"] if live else None,
                          "calibration_backup": own.get("calibration")})
        heads.sort(key=lambda h: (not h["connected"], h["name"]))
        return {**{k: v for k, v in self.settings.values.items() if k != "heads"},
                "heads": heads, "characters": self.characters.all(), "voices": self.settings.voices(),
                "knowledge": self.settings.knowledge(), "search_key": bool(os.getenv("TAVILY_API_KEY")),
                "https_url": self.https_url, "scene": self.room.scene_status(),
                "interview": self.room.interview_status(), "script": self.room.script_status(),
                "paused": self.room.paused(), "nudges": self.room.nudges(), "health": self.health(),
                "models": pipeline.model_choices(), "board": room.BOARD_LINES,
                "scenarios": self.settings.scenarios.listing()}

    def health(self) -> dict:
        """What's working, for the Home checklist and the Server tab: {name: {"ok", "note"}}.
        The page polls state, so nothing here waits on the network (access.enabled()
        looks up its AUD tag at most once a minute, as state always has)."""
        log_since = getattr(self.room, "log_since", None)
        lines, _ = log_since(0) if log_since else ([], 0)
        since = time.time() - MODEL_TROUBLE_S
        model_ok = not any(created >= since and MODEL_TROUBLE.search(msg) for _, created, _, msg in lines)
        search = bool(os.getenv("TAVILY_API_KEY"))
        access = self.settings.access.enabled()
        return {
            "model": {"ok": model_ok, "note": "No trouble in the last 15 minutes" if model_ok
                      else "Rate-limited or out of quota recently"},
            "search": {"ok": search, "note": "Web search key set" if search else "No TAVILY_API_KEY in server/.env"},
            "access": {"ok": access, "note": "Logins through Cloudflare Access" if access
                       else "People isn't set up (see people.py)"},
        }

    def server_log(self, after: int) -> dict:
        """For the Server tab: log lines numbered after `after`, and who's connected."""
        log_since = getattr(self.room, "log_since", None)
        lines, latest = log_since(after) if log_since else ([], 0)
        if after > latest:
            # The server restarted (numbering began again): send everything.
            lines, latest = log_since(0) if log_since else ([], 0)
        return {"lines": lines, "next": latest, "connections": self.room.status(), "now": time.time(),
                "uptime": time.time() - getattr(self.room, "started", time.time())}

    def save_voice(self, body: dict) -> dict:
        name = body.get("name", "")
        if not NAME_RE.match(name):
            raise ValueError("name: lowercase letters, digits, - and _ only")
        clip = to_clip(base64.b64decode(body.get("audio", "")))
        pcm, rate = wav_pcm(clip)
        seconds = len(pcm) / 2 / rate
        if seconds < 1.5:
            raise ValueError(f"only {seconds:.1f}s of speech; use at least 3 seconds")
        text = body.get("text", "").strip()
        if not text:
            # Cohere Transcribe wants 16kHz.
            samples = np.frombuffer(pcm, "<i2").astype(np.float64)
            pcm16 = np.clip(resample_poly(samples, 2, 3), -32768, 32767).astype("<i2").tobytes()
            text = self.ai.transcribe.raw(pcm16, 16000)
            if not text:
                raise ValueError("couldn't make out any words; type what's said instead")
        (self.settings.voices_dir / f"{name}.wav").write_bytes(clip)
        (self.settings.voices_dir / f"{name}.txt").write_text(text + "\n", encoding="utf-8")
        log.info("added voice %r (%.1fs): %r", name, seconds, text)
        return self.state()

    def delete_voice(self, name: str) -> dict:
        if not NAME_RE.match(name):
            raise ValueError("bad name")
        if users := self.settings.in_use("voice", name):
            raise ValueError(f"that voice is in use ({users}); pick another first")
        for suffix in (".wav", ".txt"):
            (self.settings.voices_dir / f"{name}{suffix}").unlink(missing_ok=True)
        return self.state()

    def preview(self, body: dict, email: str | None = "", role: str = "admin") -> bytes:
        text = body.get("text", "").strip()
        if not text:
            raise ValueError("type something to say")
        voice = body.get("voice")
        if role == "guest":
            # Not a head's voice either: that's whoever's character it plays.
            voice = voice or ""
            if voice and voice != self.settings.values["voice"] and voice not in self.guest_voices(email):
                raise ValueError("pick one of your own voices, or record one")
        if voice is None:
            voice = self.settings.head(body.get("head", ""))["voice"]
        return self.ai.voice.speak(text[:300], **self.settings.voice_kwargs(voice))

    # What a designed voice says in its sample, which is then cloned like a
    # recording: long enough (~6s) for a clone to hold on to.
    DESIGN_LINE = "Hello there! This is the voice I was given. I can whisper, I can shout, and I can tell you a story."

    def design_voice(self, body: dict) -> dict:
        """A sample of a voice made up from a description: {"audio" (base64
        WAV), "tags" (what OmniVoice was asked for), "text"}. "seed" picks
        another of the voices that fit."""
        description = str(body.get("description", "")).strip()
        if not description:
            raise ValueError("describe the voice first")
        tags = self.ai.voice_tags(description)
        pcm = self.ai.voice.speak(self.DESIGN_LINE, steps=32, instruct=tags, seed=int(body.get("seed") or 0),
                                  gain_db=self.settings.values["voice_gain"])
        log.info("designed a voice: %r -> %r", description, tags)
        return {"audio": base64.b64encode(pipeline.wav_bytes(pcm, pipeline.TTS_RATE)).decode(),
                "tags": tags, "text": self.DESIGN_LINE}

    def say(self, body: dict) -> dict:
        text = body.get("text", "").strip()[:300]
        if not text:
            raise ValueError("type something to say")
        voice = body.get("voice")
        if voice is not None:
            self.settings._check_voice(voice)
        sent = self.room.say(text, body.get("head") or None, voice, bool(body.get("together")))
        return {"heads": sent}

    def stop(self, body: dict, email: str | None = "", role: str = "admin") -> dict:
        """Stop (everyone quiet now) or, with "paused", pause/resume. A guest may
        stop a head that won't stop, but not leave the whole room paused."""
        pause = body.get("paused")
        if role == "guest":
            if pause is not None:
                raise PermissionError("only admins can pause")
            log.info("stop pressed by %s", email)
        stopped = self.room.stop(None if pause is None else bool(pause))
        return {"ok": True, "stopped": stopped, "paused": self.room.paused()}

    def fresh_start(self, body: dict) -> dict:
        """Everyone stops and forgets the conversation so far (Room.fresh_start).
        The instructions for every head stay: their own Clear button takes them."""
        forgot = self.room.fresh_start()
        return {**self.state(), "forgot": forgot}

    def scene(self, action: str, body: dict) -> dict:
        if action == "end":
            if not self.room.end_scene():
                raise ValueError("no scene is on")
            return {"ok": True}
        request = body.get("request", "").strip()[:300]
        if not request:
            raise ValueError("say what they should act out")
        if why := self.room.start_scene(request):
            raise ValueError(why)
        return {"ok": True}

    def interview(self, action: str, body: dict) -> dict:
        """Interview mode (interview.py): start the show (demo: one exchange
        with the visitor by mic), have the host sign off, or a note from the
        page while it runs ({"to", "text", "keep", "next"})."""
        if action == "end":
            if not self.room.end_interview():
                raise ValueError("no interview is on")
            return {"ok": True}
        if action == "note":
            to = self.room.direct_interview(str(body.get("to") or "host"), str(body.get("text") or ""),
                                            bool(body.get("keep")), bool(body.get("next")))
            return {"ok": True, "to": to, "interview": self.room.interview_status()}
        demo = body.get("demo")
        if why := self.room.start_interview(None if demo is None else bool(demo)):
            raise ValueError(why)
        return {"ok": True}

    def script(self, action: str, body: dict) -> dict:
        """Script mode (script.py): "cast" a script (who'd play each role),
        "start" acting it out ({"text", "cast": {role: head or "human"}, "title"}),
        "cue" (the human's line is said, or skip it) or "end"."""
        if action == "end":
            if not self.room.end_script():
                raise ValueError("no script is on")
            return {"ok": True}
        if action == "cue":
            if not self.room.script_cue():
                raise ValueError("no script is waiting on a line")
            return {"ok": True}
        text = str(body.get("text") or "")[:60000]
        if not text.strip():
            raise ValueError("paste a script first")
        if action == "cast":
            return self.room.cast_script(text)
        cast = body.get("cast") if isinstance(body.get("cast"), dict) else None
        if why := self.room.start_script(text, cast, str(body.get("title") or "")):
            raise ValueError(why)
        return {"ok": True}

    def share(self, body: dict) -> dict:
        """Something to show the heads: {"name", "data" (base64)} for a file,
        or {"url"}."""
        if body.get("url"):
            shared = share.from_url(body["url"])
        elif body.get("data"):
            shared = share.from_upload(body.get("name", "upload")[:120], base64.b64decode(body["data"]))
        else:
            raise ValueError("choose a photo or document, or paste a link")
        self.room.share(shared)
        return {"ok": True, "label": shared.label}

    def camera(self, body: dict) -> dict:
        """A frame from the stage window's webcam: {"data" (base64 JPEG)}, or
        {"still": true} when it's barely changed since the last one sent."""
        if not getattr(self.ai, "camera", None):
            raise ValueError("the camera needs the server started with --ai")
        if body.get("still"):
            self.ai.camera.still()
            return {"ok": True}
        if not body.get("data"):
            raise ValueError("no frame")
        self.ai.camera.frame(base64.b64decode(body["data"]))
        return {"ok": True}

    def converse(self, body: dict) -> dict:
        topic = body.get("topic", "").strip()[:200]
        if not topic:
            raise ValueError("give them something to talk about")
        self.room.converse(topic)
        return {"ok": True}

    def instructions(self, body: dict) -> dict:
        """{"text", "nudge_quiet_s"}: instructions for every head's prompt, and
        how long the heads may be quiet before they're reminded (0: never)."""
        text = str(body.get("text", "")).strip()[:1000]
        quiet_s = int(body.get("nudge_quiet_s") or 0)
        self.settings.update({"instructions": text, "nudge_quiet_s": quiet_s})
        self.room.instructions_changed()
        return self.state()

    def listen_room(self, body: dict) -> dict:
        found = self.room.listen_room()
        if not found:
            raise ValueError("the heads are busy (or none are connected)")
        return {"ok": True, "levels": found}

    def calibrate(self, action: str, body: dict) -> dict:
        device_id = body.get("id", "")
        if action == "preview":
            self.room.preview(device_id, str(body.get("key", "")), int(body.get("value", 0)))
            return {"ok": True}
        if action == "save":
            values = {k: v for k, v in body.items() if k != "id"}
            saved = self.room.save_calibration(device_id, values)
            log.info("head %s calibrated: %s", device_id, saved)
            return {"ok": True, "calibration": saved}
        self.room.end_calibration(device_id)
        return {"ok": True}

    # --- Characters ---

    def stage_state(self, email: str | None = "", role: str = "admin") -> dict:
        """For the stage page: the characters on it (a guest's own only), where
        to connect, and who's looking."""
        on = self.characters.on_stage()
        if role == "guest":
            on = [c for c in on if c.get("owner") == email or c.get("shared")]
        return {"characters": on, "ws_port": self.ws_port, "role": role}

    def _check_owner(self, name: str, email: str | None, role: str):
        if role == "guest" and (not self.characters.exists(name)
                                or self.characters.info(name).get("owner") != email):
            raise PermissionError("that's not one of your characters")

    def people(self, method: str, body: dict, query: dict) -> dict:
        if method == "POST":
            self.settings.access.set(str(body.get("email", "")), str(body.get("role", "guest")))
        else:
            self.settings.access.remove(query.get("email", ""))
        return {"people": self.settings.access.listing()}

    def save_character(self, body: dict, email: str | None = "", role: str = "admin") -> dict:
        """characters.Characters.save, plus "voice_audio": a clip (base64) to
        clone as a new voice named after the character, which it then uses.
        A guest may change only their own, and make up to GUEST_CHARACTERS."""
        if role == "guest":
            body.pop("shared", None)
            body.pop("backstage", None)
            body.pop("model", None)  # OpenRouter's are on the server's bill
        if "model" in body and body["model"] not in (m for m, _ in pipeline.model_choices()):
            raise ValueError("no such model")
            if body.get("name"):
                self._check_owner(body["name"], email, role)
            elif len(self.characters.owned_by(email)) >= people.GUEST_CHARACTERS:
                raise ValueError(f"you can make up to {people.GUEST_CHARACTERS} characters; change or delete "
                                 "one of yours instead")
            # An empty voice is the default, which anyone may use.
            if not body.get("voice_audio") and body.get("voice") and body["voice"] not in self.guest_voices(email):
                raise ValueError("pick one of your own voices, or record one")
        if body.get("voice_audio"):
            # First, as it's what's most likely to fail (too short, no words).
            title = body.get("title") or self.characters.info(body.get("name", ""))["title"]
            base = characters.slug(str(title)) or "voice"
            voice = next(n for n in (base, *(f"{base}-{i}" for i in range(2, 100)))
                         if not (self.settings.voices_dir / f"{n}.wav").exists())
            # "voice_text": what's said, when it's known (a designed voice's sample).
            self.save_voice({"name": voice, "text": str(body.pop("voice_text", "") or ""),
                             "audio": body["voice_audio"]})
            body["voice"] = voice
        character = self.characters.save(body, owner=email if role == "guest" else "")
        log.info("character %r saved (voice %r%s%s%s)", character["title"], character["voice"] or "default",
                 ", face" if character["face"] else "", ", on the stage" if character["stage"] else "",
                 f", by {email}" if role == "guest" else "")
        self.settings.on_change()
        return {"character": character, **self.state(email, role)}

    def delete_character(self, name: str, email: str | None = "", role: str = "admin") -> dict:
        self._check_owner(name, email, role)
        if users := self.settings.in_use("persona", name):
            raise ValueError(f"that character is in use ({users}); pick another for them first")
        self.characters.delete(name)
        self.settings.forget_head(characters.device_id(name))
        log.info("character %r deleted", name)
        return self.state(email, role)

    def generate_character(self, body: dict) -> dict:
        """A personality from a description ("idea"), keeping "title" if given."""
        own = body.get("name")
        taken = [c["title"] for c in self.characters.all() if c["name"] != own]
        return self.ai.generate_character(str(body.get("idea", ""))[:1000], taken, str(body.get("title", ""))[:40])

    def scenario(self, method: str, action: str, body: dict, query: dict) -> dict:
        """Make one of what's on now ({"title", "prompt"}), edit one ({"name",
        "title", "prompt"}), switch to one, or delete one."""
        s = self.settings.scenarios
        if method == "DELETE":
            s.delete(query.get("name", ""))
        elif action == "switch":
            # A new room: whatever's being said, a conversation or a scene ends here.
            self.room.stop()
            s.switch(str(body.get("name", "")))
        elif body.get("name"):
            s.edit(str(body["name"]), body.get("title"), body.get("prompt"))
        else:
            s.create(str(body.get("title", "")), str(body.get("prompt", "")))
        return self.state()

    def update_head(self, body: dict) -> dict:
        device_id = body.pop("id", "")
        if device_id not in self.settings.values["heads"]:
            raise ValueError("unknown head")
        old = self.settings.head(device_id)["persona"]
        self.settings.update_head(device_id, body)
        new = self.settings.head(device_id)["persona"]
        if new != old:
            self.room.recast(device_id, old, new)
        return self.state()


# What a guest (people.py) may do: make characters of their own, put them on
# the stage, and stop or wrap up whoever's talking there. Everything else (the
# room, heads, settings, voices, people) is for admins.
GUEST_ROUTES = {("GET", "/"), ("GET", "/stage"), ("GET", "/face.js"), ("GET", "/favicon.svg"), ("GET", "/api/stage"), ("GET", "/api/state"),
                ("GET", "/api/character-image"), ("GET", "/api/voice-clip"), ("POST", "/api/character"),
                ("POST", "/api/character/generate"), ("DELETE", "/api/character"), ("POST", "/api/preview"),
                ("POST", "/api/voice/design"),
                ("POST", "/api/print/eyes"), ("POST", "/api/print/cutout"), ("POST", "/api/print/fit"),
                ("POST", "/api/print/pdf"),
                ("POST", "/api/stop"), ("POST", "/api/wrap-up")}


def friendly_error(e: Exception) -> str:
    """What the page shows for an unexpected error; the log (Server tab) has it all.
    A 429, as it is, is a screenful of headers and trace IDs."""
    if "per-month" in str(e):
        return "Cohere's monthly quota is used up. Replies and Generate won't work until it resets or the key is changed."
    if pipeline.is_rate_limit(e):
        return "The model provider is rate-limiting us. Wait a minute and try again."
    return f"Something went wrong ({type(e).__name__}). The Server tab has the details."


NOT_INVITED = (b"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
               b"<title>Medusa</title><body style='font:16px system-ui;margin:40px auto;max-width:28em;"
               b"padding:0 16px'><h1>Not invited yet</h1><p>You're logged in, but not on this page's list. "
               b"Ask whoever runs Medusa to add your email.</p>")


def make_handler(app: WebApp):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # keep the server log for conversations

        def _send(self, code: int, body: bytes, kind: str):
            try:
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                # The browser left mid-reply (a page closed, an image no longer
                # wanted): nobody to tell. Raised, it filled the log with tracebacks.
                pass

        def _json(self, obj, code: int = 200):
            self._send(code, json.dumps(obj).encode(), "application/json")

        def _wav(self, pcm: bytes, rate: int):
            buf = io.BytesIO()
            with wave.open(buf, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(rate)
                w.writeframes(pcm)
            self._send(200, buf.getvalue(), "audio/wav")

        def _body(self) -> dict:
            length = int(self.headers.get("Content-Length", 0))
            return json.loads(self.rfile.read(length) or b"{}")

        def _route(self, method: str):
            url = urlparse(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            # Who's asking (people.py): Cloudflare let them in; this says what they may do.
            email = app.settings.access.email(self.headers)
            role = app.settings.access.role(email)
            if role is None:
                return self._send(403, NOT_INVITED, "text/html; charset=utf-8")
            if role == "guest" and (method, url.path) not in GUEST_ROUTES:
                return self._json({"error": "guests can only make characters"}, 403)
            try:
                if method == "GET" and url.path == "/":
                    return self._send(200, app.page, "text/html; charset=utf-8")
                if method == "GET" and url.path == "/stage":
                    return self._send(200, app.stage, "text/html; charset=utf-8")
                if method == "GET" and url.path == "/face.js":
                    return self._send(200, app.face_js, "text/javascript; charset=utf-8")
                if method == "GET" and url.path == "/favicon.svg":
                    return self._send(200, app.favicon, "image/svg+xml")
                if method == "GET" and url.path == "/api/stage":
                    return self._json(app.stage_state(email, role))
                if method in ("POST", "DELETE") and url.path == "/api/people":
                    return self._json(app.people(method, self._body() if method == "POST" else {}, query))
                if method == "GET" and url.path == "/api/character-image":
                    if role == "guest" and not any(c["name"] == query.get("name") for c in app.characters.for_guest(email)):
                        raise PermissionError("that's not one of your characters")
                    try:
                        return self._send(200, app.characters.image(query.get("name", ""), query.get("frame", "")),
                                          "image/png")
                    except FileNotFoundError:
                        return self._json({"error": "no such face"}, 404)
                if method == "POST" and url.path == "/api/character":
                    return self._json(app.save_character(self._body(), email, role))
                if method == "POST" and url.path == "/api/character/generate":
                    return self._json(app.generate_character(self._body()))
                if method == "DELETE" and url.path == "/api/character":
                    return self._json(app.delete_character(query.get("name", ""), email, role))
                if method == "GET" and url.path == "/api/state":
                    return self._json(app.state(email, role))
                if method == "GET" and url.path == "/api/log":
                    return self._json(app.server_log(int(query.get("after", 0))))
                if method == "GET" and url.path == "/api/voice-clip":
                    name = query.get("name", "")
                    path = app.settings.voices_dir / f"{name}.wav"
                    if not NAME_RE.match(name) or not path.exists():
                        return self._json({"error": "no such voice"}, 404)
                    if role == "guest" and not any(c["voice"] == name for c in app.characters.for_guest(email)):
                        raise PermissionError("that's not one of your characters' voices")
                    return self._send(200, path.read_bytes(), "audio/wav")
                if method == "POST" and url.path == "/api/settings":
                    app.settings.update(self._body())
                    return self._json(app.state())
                if method == "POST" and url.path == "/api/knowledge":
                    app.settings.save_knowledge(self._body().get("text", ""))
                    return self._json(app.state())
                if method == "POST" and url.path == "/api/voice":
                    return self._json(app.save_voice(self._body()))
                if method == "DELETE" and url.path == "/api/voice":
                    return self._json(app.delete_voice(query.get("name", "")))
                if method == "POST" and url.path == "/api/voice/design":
                    return self._json(app.design_voice(self._body()))
                if method == "POST" and url.path == "/api/preview":
                    return self._wav(app.preview(self._body(), email, role), pipeline.TTS_RATE)
                if method == "POST" and url.path == "/api/say":
                    return self._json(app.say(self._body()))
                if method == "POST" and url.path == "/api/stop":
                    return self._json(app.stop(self._body(), email, role))
                if method == "POST" and url.path == "/api/wrap-up":
                    if role == "guest":
                        log.info("wrap up pressed by %s", email)
                    return self._json({"ok": True, "wrapping": app.room.wrap_up()})
                if method == "POST" and url.path in ("/api/scene", "/api/scene/end"):
                    return self._json(app.scene("end" if url.path.endswith("/end") else "start", self._body()))
                if method == "POST" and url.path in ("/api/interview", "/api/interview/end", "/api/interview/note"):
                    action = url.path.rsplit("/", 1)[1]
                    return self._json(app.interview(action if action in ("end", "note") else "start", self._body()))
                if method == "POST" and url.path.startswith("/api/script"):
                    action = url.path.removeprefix("/api/script").strip("/") or "start"
                    if action not in ("start", "cast", "cue", "end"):
                        return self._json({"error": "not found"}, 404)
                    return self._json(app.script(action, self._body()))
                if method == "POST" and url.path == "/api/listen-room":
                    return self._json(app.listen_room(self._body()))
                if method == "POST" and url.path == "/api/meet":
                    body = self._body()
                    return self._json({"meet": app.meet.start(str(body.get("url", "")),
                                                              [str(n) for n in body.get("characters", [])])})
                if method == "POST" and url.path == "/api/meet/leave":
                    app.meet.leave(self._body().get("character") or None)
                    return self._json({"meet": app.meet.status()})
                if method == "POST" and url.path == "/api/converse":
                    return self._json(app.converse(self._body()))
                if method == "POST" and url.path == "/api/instructions":
                    return self._json(app.instructions(self._body()))
                if method == "POST" and url.path == "/api/fresh-start":
                    return self._json(app.fresh_start(self._body()))
                if method == "POST" and url.path == "/api/share":
                    return self._json(app.share(self._body()))
                if method == "POST" and url.path == "/api/camera":
                    return self._json(app.camera(self._body()))
                if url.path in ("/api/scenario", "/api/scenario/switch") and method in ("POST", "DELETE"):
                    body = self._body() if method == "POST" else {}
                    return self._json(app.scenario(method, url.path.rsplit("/", 1)[1], body, query))
                if method == "POST" and url.path == "/api/head":
                    return self._json(app.update_head(self._body()))
                if method == "POST" and url.path in ("/api/head/preview", "/api/head/save", "/api/head/done"):
                    return self._json(app.calibrate(url.path.rsplit("/", 1)[1], self._body()))
                if method == "POST" and url.path == "/api/print/eyes":
                    body = self._body()
                    return self._json({"image": headprint.generate(
                        body.get("image", ""), body.get("window"), body.get("expression", ""))})
                if method == "POST" and url.path == "/api/print/cutout":
                    return self._json(headprint.cutout(self._body().get("image", "")))
                if method == "POST" and url.path == "/api/print/fit":
                    body = self._body()
                    return self._json(headprint.fit_plate(body.get("image", ""), body.get("window"),
                                                          body.get("mouthY")))
                if method == "POST" and url.path == "/api/print/pdf":
                    return self._send(200, headprint.make_pdf(self._body()), "application/pdf")
                return self._json({"error": "not found"}, 404)
            except PermissionError as e:
                return self._json({"error": str(e)}, 403)
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except Exception as e:
                log.exception("web request failed")
                return self._json({"error": friendly_error(e)}, 500)

        def do_GET(self):
            self._route("GET")

        def do_POST(self):
            self._route("POST")

        def do_DELETE(self):
            self._route("DELETE")

    return Handler


def self_signed_cert(folder: Path, lan_ip: str) -> tuple[Path, Path]:
    """A certificate for the HTTPS page, made once. Browsers warn about it (it's
    not from a certificate authority), but after accepting, the mic works."""
    folder.mkdir(exist_ok=True)
    cert, key, made_for = folder / "cert.pem", folder / "key.pem", folder / "ip.txt"
    # Remade if the Mac's LAN address changes, since the certificate names it.
    if not (cert.exists() and key.exists() and made_for.exists() and made_for.read_text() == lan_ip):
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650",
             "-keyout", str(key), "-out", str(cert), "-subj", "/CN=robo-head",
             "-addext", f"subjectAltName=IP:{lan_ip},DNS:localhost"],
            check=True, capture_output=True)
        made_for.write_text(lan_ip)
    return cert, key


def start(app: WebApp, host: str, port: int, https_port: int = 0, lan_ip: str = "") -> None:
    handler = make_handler(app)
    servers = [ThreadingHTTPServer((host, port), handler)]
    if https_port and not shutil.which("openssl"):
        # Usual on Windows. Through the Cloudflare tunnel the page is HTTPS
        # anyway, so recording voices still works there.
        log.warning("no openssl on PATH, so no HTTPS config page (phones can't record voices "
                    "on the LAN page)")
        https_port = 0
    if https_port:
        cert, key = self_signed_cert(Path(__file__).parent / ".cert", lan_ip)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        secure = ThreadingHTTPServer((host, https_port), handler)
        secure.socket = context.wrap_socket(secure.socket, server_side=True)
        servers.append(secure)
        app.https_url = f"https://{lan_ip}:{https_port}"
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True, name="web").start()
