"""The head-to-server protocol (docs/server-spec.md), as constants and small
helpers. Binary WebSocket frames are audio (PCM s16le, mono); text frames are
JSON with a "type". Both sides ignore types and fields they don't know.
"""

import json
from dataclasses import dataclass, field

PROTOCOL = 1
DEFAULT_PORT = 8765
MDNS_TYPE = "_robohead._tcp.local."

# The mic: 16 kHz, 640 samples (40 ms) per binary frame.
MIC_RATE = 16000
FRAME_MS = 40

# Eye poses every head understands (a head's `body` may list others).
EYE_POSES = ("open", "blink", "surprised")

# Cue codes in a jaw-tracked audio frame's header (§4.2a).
CUE_NONE, CUE_SURPRISED, CUE_BLINK = 0, 1, 2


@dataclass
class Hello:
    """What a head says about itself when it connects."""
    device_id: str = "unknown"
    mic_rate: int = MIC_RATE
    speaker_buffer_bytes: int = 32 * 1024
    features: list[str] = field(default_factory=list)
    # The parts the server may drive, e.g. {"jaw": {"type": "servo"}, "eyes": {...}}.
    # Older firmware sends no body: that's the classic servo jaw and eyes.
    parts: dict = field(default_factory=dict)
    raw: dict = field(default_factory=dict)

    @property
    def can_drive(self) -> bool:
        """The head lets the server move its jaw and eyes (§4.2a)."""
        return "drive" in self.features

    @property
    def jaw_track(self) -> bool:
        """Jaw positions can ride inside the reply audio."""
        return "jaw_track" in self.features

    @classmethod
    def parse(cls, msg: dict) -> "Hello":
        parts = (msg.get("body") or {}).get("parts") or {
            "jaw": {"type": "servo", "noisy": True},
            "eyes": {"type": "servo", "noisy": True, "poses": list(EYE_POSES)},
        }
        return cls(device_id=str(msg.get("device_id", "unknown")),
                   mic_rate=int((msg.get("mic") or {}).get("sample_rate", MIC_RATE)),
                   speaker_buffer_bytes=int(msg.get("speaker_buffer_bytes") or 32 * 1024),
                   features=list(msg.get("features") or []),
                   parts=parts, raw=msg)


def message(kind: str, **fields) -> str:
    """A JSON control message, e.g. message("eyes", pose="blink", ms=200)."""
    return json.dumps({"type": kind, **fields})


def audio_start(rate: int, jaw_ms: int | None = None) -> str:
    extra = {"jaw_ms": jaw_ms} if jaw_ms else {}
    return message("audio_start", sample_rate=rate, format="s16le", channels=1, **extra)


def drive(jaw: bool, eyes: bool) -> str:
    return message("drive", jaw=jaw, eyes=eyes)


def eyes(pose: str, ms: int = 0) -> str:
    return message("eyes", pose=pose, ms=ms)
