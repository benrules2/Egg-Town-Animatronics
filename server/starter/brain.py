"""The three pieces you fill in to make a head talk back:

    utterance PCM --SpeechToText--> text --Brain--> reply text --TextToSpeech--> PCM

Each is a tiny interface. Implement them however you like (a cloud API, a
local model, a script) and hand them to `Pipeline`. The ones at the bottom
need nothing installed, so the server works before you've written any.
"""

from typing import Protocol

from audio import beeps


class SpeechToText(Protocol):
    def transcribe(self, pcm: bytes, rate: int) -> str:
        """What was said in `pcm` (s16le mono at `rate`), or "" for nothing."""


class Brain(Protocol):
    def reply(self, text: str, history: list[tuple[str, str]], head: str) -> str:
        """What the head says back to `text`. `history` is this head's earlier
        (heard, said) pairs, oldest first; `head` is its device id."""


class TextToSpeech(Protocol):
    def speak(self, text: str) -> tuple[bytes, int]:
        """`text` as (s16le mono PCM, sample rate). 16000-24000 Hz all work."""


class Responder(Protocol):
    """What the server calls for each utterance: audio in, audio out (or None
    to stay quiet). Pipeline is one; Echo and Beep are others."""

    def respond(self, pcm: bytes, rate: int, head: str) -> tuple[bytes, int] | None: ...


class Pipeline:
    """Speech-to-text, then a brain, then text-to-speech, keeping a short
    history per head."""

    def __init__(self, stt: SpeechToText, brain: Brain, tts: TextToSpeech, history: int = 10):
        self.stt, self.brain, self.tts = stt, brain, tts
        self.keep = history
        self.history: dict[str, list[tuple[str, str]]] = {}

    def respond(self, pcm: bytes, rate: int, head: str) -> tuple[bytes, int] | None:
        heard = self.stt.transcribe(pcm, rate).strip()
        if not heard:
            return None
        past = self.history.setdefault(head, [])
        said = self.brain.reply(heard, list(past), head).strip()
        if not said:
            return None
        past.append((heard, said))
        del past[:-self.keep]
        return self.tts.speak(said)


# ---- built-ins that need nothing installed

class Echo:
    """Plays back what it heard: proves the mic, WiFi and speaker work."""

    def respond(self, pcm, rate, head):
        return pcm, rate


class Beep:
    """Beeps after each utterance: proves endpointing works."""

    def respond(self, pcm, rate, head):
        return beeps(16000), 16000


class ParrotBrain:
    """A Brain that repeats what it heard, for testing your STT and TTS."""

    def reply(self, text, history, head):
        return f"You said: {text}"
