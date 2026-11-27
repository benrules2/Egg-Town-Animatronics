"""Your head's speech-to-text, brain and voice. Fill these in, then run

    python server.py --pipeline

Until you do, `server.py --echo` or `--beep` work without any of this.
Each class only has to match the interface in brain.py; use any service or
local model you like. Keep API keys in the environment, never in this file.
"""

from brain import Pipeline


class MySpeechToText:
    def transcribe(self, pcm: bytes, rate: int) -> str:
        # e.g. send audio.wav_bytes-style WAV to a speech-to-text API, or run
        # a local Whisper/Parakeet model on it.
        raise NotImplementedError("fill in MySpeechToText.transcribe in my_pipeline.py")


class MyBrain:
    def __init__(self):
        # Who the head is. A few lines of personality go a long way; tell it
        # to answer in one or two short spoken sentences, with no markdown.
        self.persona = ("You are a small talking robot head on a shelf. "
                        "Answer in one or two short, friendly spoken sentences.")

    def reply(self, text: str, history: list[tuple[str, str]], head: str) -> str:
        # e.g. call a chat model with self.persona as the system prompt, the
        # history as earlier turns, and `text` as the new user message.
        raise NotImplementedError("fill in MyBrain.reply in my_pipeline.py")


class MyTextToSpeech:
    def speak(self, text: str) -> tuple[bytes, int]:
        # Return 16-bit mono PCM and its sample rate (16000-24000 Hz). Small
        # speakers sound best with a little gain and no deep bass.
        raise NotImplementedError("fill in MyTextToSpeech.speak in my_pipeline.py")


def make_pipeline() -> Pipeline:
    return Pipeline(MySpeechToText(), MyBrain(), MyTextToSpeech())
