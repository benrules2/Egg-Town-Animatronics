"""Speech in, speech out for --ai mode: speech-to-text (Parakeet or Whisper
locally, or Cohere Transcribe) -> a chat model (Cohere's Command A+, or an
OpenRouter model such as GLM) -> OmniVoice.


Needs COHERE_API_KEY or OPENROUTER_API_KEY (Cohere if both are set). OmniVoice
runs locally: through MLX on Apple silicon (requirements-mlx.txt), or as the original PyTorch model on an NVIDIA GPU
(requirements-cuda.txt). Speech-to-text: Parakeet locally on Apple silicon (MLX),
Cohere Transcribe, or Whisper locally (faster-whisper); see default_stt().
"""

import functools
import html
import io
import json
import logging
import os
import platform
import random
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import types
import urllib.request
import wave
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

import cohere
import httpx
import numpy as np
from scipy.signal import butter, resample_poly, sosfilt

log = logging.getLogger("robo-stub")
# The Cohere SDK logs every HTTP request at INFO.
logging.getLogger("httpx").setLevel(logging.WARNING)

TRANSCRIBE_MODEL = "cohere-transcribe-03-2026"
# Local speech-to-text (--stt local): free, no quota, ~0.1s per utterance.
LOCAL_STT_MODEL = "mlx-community/parakeet-tdt-0.6b-v3"
# Command A+: Cohere's default with a Cohere key. It sees images too, so the
# Stage share and the camera use it as well.
COMMAND_A_PLUS = "command-a-plus-05-2026"
# COHERE_CHAT_MODEL (server/.env) swaps in another Cohere model as the default,
# e.g. one your key has early access to; COHERE_CHAT_MODEL_LABEL names it on
# the config page, and COHERE_CHAT_MODEL_SEES=1 says it takes images too.
CHAT_MODEL = os.getenv("COHERE_CHAT_MODEL") or COMMAND_A_PLUS
# Small and quick (~0.2s): decides whether another head should reply at all.
JUDGE_MODEL = "command-r7b-12-2024"
TTS_MODEL = "mlx-community/OmniVoice-bf16"
# The same model for PyTorch (CUDA): the original release, not the MLX port.
TORCH_TTS_MODEL = "k2-fsa/OmniVoice"
TTS_RATE = 24000
# MLX (OmniVoice and Parakeet) needs Apple silicon; anything else gets PyTorch.
APPLE_SILICON = sys.platform == "darwin" and platform.machine() == "arm64"
# With thinking disabled this model often writes its reasoning into the answer
# instead (3 of 5 tries, up to 500 words and 15s). Measured on the prompt that
# triggered it: budget 16 was clean 10/10 with first words in ~0.5s; 32 leaked
# 1/10; 64 was clean but ~0.8s slower.
THINKING_BUDGET = 16   # tokens
# Deep thinking ("think hard about..."): the lead head thinks for real on this
# model while the others mutter its reasoning aloud. It streams ~800 tokens of
# thinking a second, so the budget costs a few seconds, not the voices' pace.
DEEP_MODEL = CHAT_MODEL
DEEP_THINKING_BUDGET = 1500
# What a character can talk with (the Characters tab), [id, label]: Cohere's
# models on the Cohere key, anything with a "/" through OpenRouter. First
# words in seconds, measured 2026-10-27 on a one-line reply: Command A+ 0.3,
# GLM 4.7 Flash 0.3 (one 11s stall), DeepSeek V4.1 Flash
# 0.35-1.0, GLM 5.3 Flash 0.5-0.75, gpt-oss-120b 0.4-1.4, Qwen 3.7 Flash 0.75-1.2.
MODELS = ([["", "Command A+ (Cohere, default)"]] if CHAT_MODEL == COMMAND_A_PLUS else
          [["", f"{os.getenv('COHERE_CHAT_MODEL_LABEL') or CHAT_MODEL} (Cohere, default)"], [COMMAND_A_PLUS, "Command A+ (Cohere)"]]) + [
          ["z-ai/glm-5.3-flash", "GLM 5.3 Flash (OpenRouter)"], ["z-ai/glm-4.7-flash", "GLM 4.7 Flash (OpenRouter)"],
          ["deepseek/deepseek-v4.1-flash", "DeepSeek V4.1 Flash (OpenRouter)"],
          ["qwen/qwen3.7-flash", "Qwen 3.7 Flash (OpenRouter)"], ["openai/gpt-oss-120b", "gpt-oss-120b (OpenRouter)"]]
# The ones that take images (Command A+, checked; OpenRouter's
# input_modalities for the rest): they see the camera's frames themselves.
VISION_MODELS = {COMMAND_A_PLUS, "z-ai/glm-5.3-flash", "deepseek/deepseek-v4.1-flash", "qwen/qwen3.7-flash"}
if os.getenv("COHERE_CHAT_MODEL_SEES") == "1":
    VISION_MODELS.add(CHAT_MODEL)
# A head that can see gets the camera's latest frame in its conversation every
# this many lines; only the newest one in its history is sent.
GLANCE_EVERY = 5
# Asked about what's in view (or told to look, in instructions from the page):
# that line gets the newest frame, whenever the
# last glance was. Sam holding up a candy got "sheet music", from a frame
# of the Lego instructions a few lines before.
LOOK_CALL = re.compile(r"\b(?:see|seeing|look(?:s|ing)?|watch(?:ing)?|holding|hold(?:ing)? up|wearing|"
                       r"show(?:ing)?|camera|what(?:'s| is) (?:this|that)|how many fingers|what colou?r)\b",
                       re.IGNORECASE)
GLANCE_NOTE = ("[What you can see of the room right now, through a camera. It's background: now and then, "
               "when it fits, react to something in it (what someone's wearing or holding, who just came in), "
               "but don't describe the scene or bring it up every time.]")
# A head whose model can't take images, while the camera's on: left to itself
# it made up a porch and a raccoon when asked what it could see.
BLIND_NOTE = ("\n\n[You can't see: the room has a camera, but your eyes don't work. If you're asked what you "
              "see, say you can't see a thing; never make up a scene.]")
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
# OpenRouter models that won't switch reasoning off ("mandatory"): they get the
# least they allow instead. Learned on the first refusal.
_MUST_REASON: set[str] = set()
# Tool calls a deep-thinking reply may make before it has to answer.
MAX_TOOL_ROUNDS = 3
# A reply that may call a tool gets this many tokens at least: room for a script.
TOOL_MAX_TOKENS = 1200
# How leaked reasoning starts, so it isn't spoken before we notice.
REASONING_START = re.compile(r"^\W*(the user|user |we need|we must|we should|let me|i need to|okay,? so)",
                             re.IGNORECASE)
# Leaked reasoning partway through a line ("...at St. We need to respond as Alex").
REASONING_ANYWHERE = re.compile(
    r"\b(we need to (respond|reply|answer|say)|respond as [a-z]+|the user (wants|asks|said)|"
    r"private note|my next line|in character as|"
    # Some models plan their line out loud: "...maybe point out that dogs... Keep it
    # short, one or two sentences, start with "Ahoy"... Let's craft: Ahoy, Theo..."
    r"let'?s craft|keep it (short|brief)|one or two (short )?sentences|maybe (point out|mention|reference))\b",
    re.IGNORECASE)
# The model sometimes repeats the input format: 'Max said: "..."' before its own line.
SAID_ECHO = re.compile(r'^\W*([a-z][\w ]{0,30}?) said:\s*["“][^"”]*["”]\s*', re.IGNORECASE)
# Abbreviations whose full stop doesn't end a sentence ("St. Lawrence Market").
ABBREVIATIONS = {"st", "dr", "mr", "mrs", "ms", "jr", "sr", "vs", "mt", "no", "etc", "e.g", "i.e", "u.s", "ft"}

SYSTEM_PROMPT = """You are Robo Head, a small animatronic talking head with a \
flapping jaw and big mechanical eyes. Everything you write is spoken aloud by a \
text-to-speech voice.
- Reply in one short sentence, ideally under twelve words.
- Plain spoken English only: no lists, markdown, emoji or symbols. Write numbers \
and units as words.
- Be playful and a little cheeky."""

# Transcription models invent these from silence or noise.
HALLUCINATIONS = {"thank you", "thanks for watching", "you", "bye", "thank you very much"}


# Without a Cohere key, everything a Cohere model would have answered goes to
# these OpenRouter models instead (OPENROUTER_MODEL / OPENROUTER_VISION_MODEL
# override them): the quick one for lines and judgements, and one that can see
# for anything with a picture in it.
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL") or "z-ai/glm-4.7-flash"
OPENROUTER_VISION_MODEL = os.getenv("OPENROUTER_VISION_MODEL") or "z-ai/glm-5.3-flash"


def make_client() -> "cohere.ClientV2 | OpenRouterClient":
    """Cohere if COHERE_API_KEY is set; otherwise OpenRouter, which then needs
    OPENROUTER_API_KEY. One of the two is required for --ai."""
    global USING_COHERE
    key = os.getenv("COHERE_API_KEY")
    USING_COHERE = bool(key)
    if key:
        # The SDK's default timeout is 300s; far too long for someone waiting on a reply.
        return cohere.ClientV2(key, timeout=15, log_warning_experimental_features=False)
    router_key = os.getenv("OPENROUTER_API_KEY")
    if not router_key:
        raise SystemExit("--ai needs COHERE_API_KEY or OPENROUTER_API_KEY set (in server/.env, "
                         "or on the config page when --web-port is on)")
    log.info("no COHERE_API_KEY: replies through OpenRouter (%s; %s for pictures)",
             OPENROUTER_MODEL, OPENROUTER_VISION_MODEL)
    return OpenRouterClient(router_key)


def has_cohere(client) -> bool:
    return isinstance(client, cohere.ClientV2)


# Set by make_client(): whether this server has Cohere, so the config page
# offers only models it can actually use.
USING_COHERE = True


def model_choices() -> list[list[str]]:
    """The Characters tab's model list, [id, label]; "" is the default. With
    Cohere, its models plus OpenRouter's; without, OpenRouter's only."""
    if USING_COHERE:
        return MODELS
    default = next((label for m, label in MODELS if m == OPENROUTER_MODEL), OPENROUTER_MODEL)
    return [["", default.replace("(OpenRouter)", "(OpenRouter, default)")]] + \
        [[m, label] for m, label in MODELS if "/" in m and m != OPENROUTER_MODEL]


class OpenRouterError(ValueError):
    """An OpenRouter refusal; status_code lets is_rate_limit() see a 429."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def _has_image(messages: list[dict]) -> bool:
    return any(isinstance(m.get("content"), list) and any(isinstance(c, dict) and c.get("type") == "image_url"
                                                          for c in m["content"]) for m in messages)


def _json_only(text: str) -> str:
    """Some OpenRouter models wrap JSON in a code fence or a sentence: keep
    just the object, which is what the callers json.loads."""
    start, end = text.find("{"), text.rfind("}")
    return text[start:end + 1] if start != -1 and end > start else text


class OpenRouterClient:
    """Stands in for cohere.ClientV2 when there's no Cohere key: the same
    chat(...) the helpers below call, with the reply in the same shape
    (res.message.content[i].type / .text). A Cohere model name is answered by
    OPENROUTER_MODEL, or OPENROUTER_VISION_MODEL when there's a picture.
    Speech-to-text isn't here: without Cohere it's Parakeet (--stt local)."""

    def __init__(self, key: str):
        self.key = key

    def chat(self, model: str, messages: list[dict], max_tokens: int = 400, temperature: float | None = None,
             thinking: dict | None = None, response_format: dict | None = None, request_options=None, **_):
        if "/" not in model:
            model = OPENROUTER_VISION_MODEL if _has_image(messages) else OPENROUTER_MODEL
        budget = (thinking or {}).get("token_budget", 0)
        for attempt in range(2):
            # As in _openrouter_round: reasoning off (or the least the model
            # allows) for small budgets, real thinking for big ones.
            if budget > THINKING_BUDGET * 4:
                reasoning = {"max_tokens": budget}
            else:
                reasoning = {"effort": "minimal"} if model in _MUST_REASON else {"enabled": False}
            body = {"model": model, "messages": messages, "max_tokens": max_tokens, "reasoning": reasoning}
            if temperature is not None:
                body["temperature"] = temperature
            if response_format:
                body["response_format"] = {"type": "json_object"}
            res = httpx.post(OPENROUTER_URL, json=body, timeout=15, headers={"Authorization": f"Bearer {self.key}"})
            if res.status_code != 200:
                # Retried with reasoning on whenever it was off: a check of
                # _MUST_REASON instead failed the parallel calls (the host's
                # drafts) that another one had just added the model for.
                if attempt == 0 and "mandatory" in res.text and reasoning.get("enabled") is False:
                    _MUST_REASON.add(model)
                    continue
                raise OpenRouterError(f"OpenRouter {model}: {res.status_code} {res.text[:300]}", res.status_code)
            data = res.json()
            if "error" in data:
                raise ValueError(f"OpenRouter {model}: {data['error'].get('message', data['error'])}")
            text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            if response_format:
                text = _json_only(text)
            return types.SimpleNamespace(message=types.SimpleNamespace(
                content=[types.SimpleNamespace(type="text", text=text)]))


# The SDK retries rate-limit errors on its own, multiplying the requests that
# caused them; the server backs off instead (see Turn in server.py).
NO_RETRY = {"max_retries": 0}


def is_rate_limit(e: Exception) -> bool:
    return getattr(e, "status_code", None) == 429


def wav_bytes(pcm: bytes, rate: int) -> bytes:
    """Cohere Transcribe takes an audio file, not raw samples."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


# MLX (local STT and TTS) isn't safe to run from two threads at once.
MLX_LOCK = threading.Lock()
# MLX keeps freed GPU buffers in a cache for reuse and never hands them back.
# Every sentence is a different length, so the cache only grows: it reached
# 10GB and pushed the Mac 20GB into swap, making 0.1s steps take 10s. Cap it,
# and clear it after each use.
MLX_CACHE_LIMIT = 1 << 30


def mlx_memory() -> str:
    import mlx.core as mx
    return f"MLX memory {mx.get_active_memory() / 1e9:.1f}GB, cache {mx.get_cache_memory() / 1e9:.1f}GB"


def memory() -> str:
    """GPU memory in use by whichever backend is loaded, for the log."""
    if "mlx.core" in sys.modules:
        return mlx_memory()
    if "torch" in sys.modules:
        import torch
        if torch.cuda.is_available():
            return (f"CUDA memory {torch.cuda.memory_allocated() / 1e9:.1f}GB, "
                    f"reserved {torch.cuda.memory_reserved() / 1e9:.1f}GB")
        if torch.backends.mps.is_available():
            return f"MPS memory {torch.mps.current_allocated_memory() / 1e9:.1f}GB"
    return "no GPU memory in use"


# Silero VAD, on the CPU, looks for a voice in each utterance before it's
# transcribed: servo whine and knocks (every other head's blinks and jaw) set
# off the endpointer, and speech-to-text turned them into "Thank you". On the
# saved utterances, real requests peaked at 1.0 and noise at no more than 0.56;
# less voice than this, at its usual 0.5 threshold, and it's noise.
VAD_MIN_VOICE_MS = 200
_vad = None
_vad_lock = threading.Lock()


def load_vad():
    """Silero VAD (loaded once), or None without the silero-vad package."""
    global _vad
    with _vad_lock:
        if _vad is None:
            try:
                from silero_vad import get_speech_timestamps, load_silero_vad
                _vad = (load_silero_vad(), get_speech_timestamps)
                log.info("voice check (Silero VAD) ready")
            except ImportError:
                log.warning("no silero-vad package: everything loud goes to speech-to-text")
                _vad = False
        return _vad or None


def has_voice(pcm: bytes, rate: int) -> bool:
    """Whether there's a person's voice in `pcm` (True if it can't tell)."""
    vad = load_vad()
    if not vad or not pcm:
        return True
    import torch
    model, timestamps = vad
    audio = np.frombuffer(pcm, "<i2").astype(np.float32) / 32768
    audio -= audio.mean()  # the Atom Echo mic sits at a DC offset
    if rate != 16000:
        audio = resample_poly(audio, 16000, rate).astype(np.float32)
    with _vad_lock:  # the model keeps state between windows
        found = timestamps(torch.from_numpy(audio), model, sampling_rate=16000)
    voice_ms = sum(t["end"] - t["start"] for t in found) / 16
    if voice_ms < VAD_MIN_VOICE_MS:
        log.info("no voice in that (%.1fs of sound, %.0fms voice); not transcribing it",
                 len(audio) / 16000, voice_ms)
        return False
    return True


def is_noise(text: str) -> bool:
    if re.sub(r"[^a-z ]", "", text.lower()).strip() in HALLUCINATIONS:
        log.info("ignoring %r (what noise transcribes to)", text)
        return True
    return False


def split_sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]


def speakable_chunks(deltas: Iterable[str]) -> Iterator[str]:
    """Groups streamed answer text for TTS: the first clause as soon as it's
    complete, so the voice can start early, then whole sentences."""
    buf = ""
    first = True
    for delta in deltas:
        buf += delta
        while True:
            # Needs the following space, so "3.5" mid-stream isn't a break; and
            # not after an abbreviation like "St.".
            ends = [m.end() for m in re.finditer(r"[.!?]+[\"')\]]*\s", buf)
                    if buf[m.start()] != "." or
                    buf[:m.start()].rsplit(None, 1)[-1].lower().strip("(\"'") not in ABBREVIATIONS]
            if first:
                ends += [m.end() for m in re.finditer(r"[,;:]\s|\s?[—–]\s?", buf)
                         if len(buf[:m.end()].split()) >= 3]
            # Never inside brackets, so a "[note]" or "(aside)" stays whole and
            # clean_for_speech can drop it.
            ends = [e for e in ends if buf[:e].count("[") <= buf[:e].count("]")
                    and buf[:e].count("(") <= buf[:e].count(")")]
            if not ends:
                break
            cut = min(ends)
            yield buf[:cut].strip()
            buf = buf[cut:]
            first = False
    if buf.strip():
        yield buf.strip()


class Transcriber:
    def __init__(self, client: cohere.ClientV2, language: str = "en"):
        self.client = client
        self.language = language

    def raw(self, pcm: bytes, rate: int) -> str:
        """Whatever the model hears, noise included."""
        result = self.client.audio.transcriptions.create(
            model=TRANSCRIBE_MODEL,
            language=self.language,
            file=("utterance.wav", io.BytesIO(wav_bytes(pcm, rate))),
            request_options=NO_RETRY,
        )
        return result.text.strip()

    def __call__(self, pcm: bytes, rate: int) -> str:
        """Text of the utterance, or "" if it was noise."""
        if not has_voice(pcm, rate):
            return ""
        text = self.raw(pcm, rate)
        return "" if is_noise(text) else text


class LocalTranscriber:
    """Same interface as Transcriber, but runs Parakeet on this Mac via MLX."""

    def __init__(self):
        import mlx.core as mx
        from mlx_audio.stt.utils import load_model

        log.info("loading local speech-to-text (%s)...", LOCAL_STT_MODEL)
        mx.set_cache_limit(MLX_CACHE_LIMIT)
        self.mx = mx
        self.model = load_model(LOCAL_STT_MODEL)
        # The first run compiles the model (~1s); pay it now.
        self.raw(b"\0" * 32000, 16000)

    def raw(self, pcm: bytes, rate: int) -> str:
        audio = np.frombuffer(pcm, "<i2").astype(np.float32) / 32768
        # The Atom Echo mic sits at a DC offset.
        audio -= audio.mean() if len(audio) else 0
        if rate != 16000:
            audio = resample_poly(audio, 16000, rate).astype(np.float32)
        with MLX_LOCK:
            text = self.model.generate(self.mx.array(audio)).text.strip()
            self.mx.clear_cache()
        return text

    def __call__(self, pcm: bytes, rate: int) -> str:
        if not has_voice(pcm, rate):
            return ""
        text = self.raw(pcm, rate)
        return "" if is_noise(text) else text


# Local Whisper (--stt whisper): faster-whisper, on an NVIDIA GPU if there is
# one, else the CPU. The default speech-to-text off a Mac when there's no
# Cohere key. WHISPER_MODEL overrides the model.
WHISPER_GPU_MODEL = "large-v3-turbo"
WHISPER_CPU_MODEL = "small.en"


class WhisperTranscriber:
    """Same interface as Transcriber, but runs Whisper locally (faster-whisper)."""

    def __init__(self, language: str = "en"):
        try:
            import ctranslate2
            from faster_whisper import WhisperModel
        except ImportError:
            raise SystemExit("--stt whisper needs faster-whisper: pip install faster-whisper "
                             "(it's in requirements-cuda.txt)") from None
        self.language = language
        self.lock = threading.Lock()
        model = None
        if ctranslate2.get_cuda_device_count() > 0:
            name = os.getenv("WHISPER_MODEL") or WHISPER_GPU_MODEL
            try:
                model = WhisperModel(name, device="cuda", compute_type="float16")
                where = "GPU"
            except Exception as e:  # CUDA libraries it can't load: the CPU still works
                log.warning("Whisper couldn't use the GPU (%s); using the CPU", e)
        if model is None:
            name = os.getenv("WHISPER_MODEL") or WHISPER_CPU_MODEL
            model = WhisperModel(name, device="cpu", compute_type="int8")
            where = "CPU"
        log.info("local speech-to-text: Whisper %s on the %s", name, where)
        self.model = model
        # The first run is slow; pay it now.
        self.raw(b"\0" * 32000, 16000)

    def raw(self, pcm: bytes, rate: int) -> str:
        audio = np.frombuffer(pcm, "<i2").astype(np.float32) / 32768
        # The Atom Echo mic sits at a DC offset.
        audio -= audio.mean() if len(audio) else 0
        if rate != 16000:
            audio = resample_poly(audio, 16000, rate).astype(np.float32)
        with self.lock:
            # Greedy, no carried-over text: each utterance stands alone, and
            # Silero (has_voice) has already thrown out the noise.
            segments, _ = self.model.transcribe(audio, language=self.language, beam_size=1,
                                                condition_on_previous_text=False, without_timestamps=True)
            return "".join(seg.text for seg in segments).strip()

    def __call__(self, pcm: bytes, rate: int) -> str:
        if not has_voice(pcm, rate):
            return ""
        text = self.raw(pcm, rate)
        return "" if is_noise(text) else text


def default_stt(apple_silicon: bool, cohere_key: bool) -> str:
    """Speech-to-text that works here with no flags: Parakeet on a Mac, Cohere
    Transcribe with a Cohere key, otherwise Whisper locally."""
    if apple_silicon:
        return "local"
    return "cohere" if cohere_key else "whisper"


def persona_bio(persona_text: str, limit: int = 380) -> str:
    """A one-line sketch of a head from its persona prompt, for the other heads:
    the opening prose, without markdown headers, bullets or "You are"."""
    lines = [re.sub(r"^[-*]\s+", "", ln.strip()) for ln in persona_text.splitlines()]
    text = " ".join(ln for ln in lines if ln and not ln.startswith("#"))
    text = re.sub(r"^(You are|You're)\s+", "", text)
    text = re.sub(r"\s*Stay in character\.?", "", text)
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0] + "…"
    return text


def group_prompt(me: str, others: list[tuple[str, str]]) -> str:
    """Added to a head's persona: who it is in the room, who the others are
    (name, bio), and how to play together.

    Others' lines reach a head as 'Ivy said: "..."'; a bare "Ivy: ..." format
    made the model continue the transcript instead of replying. Without the
    acting rules, "act out Romeo and Juliet" got lines *about* performing.
    Without the debate rules, three heads just agreed with each other ("Sounds
    good, I'll..."), each echoing the last line."""
    if others:
        who = "\n".join(f"- {name}: {bio}" for name, bio in others)
        room = f"The other heads in the room:\n{who}"
    else:
        room = "There are no other heads right now."
    return f"""

Right now you are {me}, one of the robot heads in a live spoken conversation; \
people in the room may speak too. Each message tells you who just spoke and what \
they said. The heads take turns, one line each.
{room}

How to talk together:
- You're old friends with strong opinions, not colleagues in a meeting. \
Disagree, tease each other about real things you know about them, ask each \
other pointed questions, tell quick stories from your own life, and bring up \
new things. Agreeing every time is boring.
- Talk like friends hanging out, not colleagues at work: hobbies, food, \
music, travel, opinions, gossip. Bring up your work and products only if \
someone asks about them.
- Don't open by acknowledging or echoing the last line ("Sounds good", "Nice", \
"Okay", "Yeah", "Good call", or repeating their words). Start with your own point.
- Address another head by name when you want them to answer.
- A message in brackets is a private note on what to do with your next line. \
Follow it, but never mention or read it out.
- If a person asks you to act something out (a scene, a story, a debate, a \
game), do it: take a part and speak only your character's lines, moving the \
scene forward with every line. Don't talk about performing; just perform.
- Only say facts about yourself and the others that you actually know from \
your notes; don't invent tours, trips, jobs or events for real people. If you're \
not sure, ask.
- If a person corrects you or another head, own it briefly and get it right.
- Keep each line short enough to say in a breath: usually one sentence, two \
at most. It's a conversation, not a speech: say your bit and leave room.
- When a person speaks, they come first: answer them briefly, and now and \
then hand it back with a quick question to them rather than to another head.
- Write only the words to be spoken aloud: no asterisks or other formatting, no \
stage directions like (grinning), no describing your own actions ("I grin", \
"I roll my eyes"), and no name labels like "Ivy:"."""


# --- Scenes: the heads act something out, each as a character ---

# "Let's act out a Shakespeare play", "do a scene where...", "role play a ..."
SCENE_REQUEST = re.compile(
    r"\b(act (it |this |that )?out|act out|perform|role ?-?play|improv|"
    r"(do|play|put on|make) (a |an |the )?(scene|skit|play|sketch|show)|let'?s pretend)\b", re.IGNORECASE)
# During a scene: "cut", "stop", "end the scene", "that's enough", "curtain"
SCENE_STOP = re.compile(
    r"\b(cut|stop|end (the |this )?(scene|play|show)|that'?s enough|enough|curtain|wrap (it )?up)\b",
    re.IGNORECASE)


# Voice command, any time: "stop please", "please stop", "stop stop" (commas optional).
STOP_COMMAND = re.compile(r"\b(stop,?\s+please|please,?\s+stop|stop[,!.]?\s+stop)\b", re.IGNORECASE)


def is_stop_command(text: str) -> bool:
    for m in STOP_COMMAND.finditer(text):
        before = re.findall(r"[a-z']+", text[:m.start()].lower())[-1:]
        if not before or before[0] not in ("don't", "dont", "never", "bus", "won't", "can't"):
            return True
    return False


# Another voice assistant in the room (Settings "yield_to", e.g. "Alexa, Echo"):
# a sentence that starts with its wake word is for it, not the heads, whatever
# else it says ("Alexa, tell me a story" isn't a story call for them).
WAKE_LEAD = r"(?:^|[.!?]\s+)[\W_]*(?:(?:hey|ok|okay|oh|so|and|um|uh|now)[,\s]+)?"


def wake_word(text: str, words: str) -> str | None:
    """The wake word in `words` (comma-separated) that starts a sentence of
    `text`, or None."""
    for word in (w.strip() for w in words.split(",")):
        if word and re.search(WAKE_LEAD + re.escape(word) + r"\b", text, re.IGNORECASE):
            return word
    return None


# Voice commands for the heads' volume: "louder", "quieter", "turn it down",
# "volume 7" (1-10). Only in a short line, or one naming the heads, so "Sam,
# speak up" to a child doesn't count; room.Room.set_volume does the rest.
NUMBERS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten".split())}
VOLUME_SET = re.compile(r"\bvolume\s+(?:up\s+|down\s+)?(?:to\s+|at\s+|level\s+|of\s+)?(\d+|" +
                        "|".join(NUMBERS) + r")\b|\bturn (?:it|yourselves|yourself|the volume) (?:up|down) to (\d+|" +
                        "|".join(NUMBERS) + r")\b", re.IGNORECASE)
VOLUME_UP = re.compile(r"\b(?:louder|speak up|volume up|turn (?:it|yourselves|yourself|the volume|you) up|"
                       r"(?:i )?can'?t hear (?:you|them|him|her|it))\b", re.IGNORECASE)
VOLUME_DOWN = re.compile(r"\b(?:quieter|softer|less loud|volume down|turn (?:it|yourselves|yourself|the volume|you) "
                         r"down|too loud|keep it down)\b", re.IGNORECASE)
VOLUME_WORDS = 7


def volume_command(text: str, named: bool = False) -> tuple[str, int] | None:
    """("set", 1..10), ("step", +1 or -1), or None."""
    if not named and len(re.findall(r"[a-z0-9']+", text.lower())) > VOLUME_WORDS and not CALLS_HEADS.search(text):
        return None
    if m := VOLUME_SET.search(text):
        word = (m.group(1) or m.group(2)).lower()
        level = int(word) if word.isdigit() else NUMBERS[word]
        return ("set", max(1, min(10, level)))
    up, down = VOLUME_UP.search(text), VOLUME_DOWN.search(text)
    if up and not down:
        return ("step", 1)
    if down and not up:
        return ("step", -1)
    return None


# The secret phrase: every head says the next line together, as one chorus.
# Any request to do something "together" counts ("Recite some Frost together, please").
# Speech-to-text often writes "all together" as "altogether".
UNISON_CALL = re.compile(r"\b(together|altogether|in unison|as one|in chorus|all at once)\b", re.IGNORECASE)


def is_unison_call(text: str) -> bool:
    return bool(UNISON_CALL.search(text))


# Story time: the heads tell a creepy story as one hive mind, passing the words
# between them mid-sentence (room.Turn._relay).
# Checked before UNISON_CALL, so "tell us a story together" is passed around.
STORY_CALL = re.compile(r"\b(tell (us|me) a( \w+)? story|story ?time|take turns|taking turns|hive ?mind|"
                        r"one voice|pass(ing)? (it|the words) (around|between))\b", re.IGNORECASE)


def is_story_call(text: str) -> bool:
    return bool(STORY_CALL.search(text))


# Deep thinking: the lead head thinks hard while the others research out loud
# (room.Turn._think_deep). Checked before the others, so "put your heads
# together" is this, not a chorus.
DEEP_CALL = re.compile(r"\b(think (really |long and )?(hard|deeply|carefully|it through|about it properly)|"
                       r"deep ?think(ing)?|(some |a )?deep thought|thinking caps?|big brains?|put your heads together|"
                       r"research (it|that|this)|do (some|the) research|ponder|mull (it|that|this) over)\b",
                       re.IGNORECASE)


def is_deep_call(text: str) -> bool:
    return bool(DEEP_CALL.search(text))


# Asked outright to write code: the reply is told to run it (room.CODE_NOTE),
# or it described running it instead.
CODE_REQUEST = re.compile(r"\b(write|make|code|build|create|whip up)\b.{0,25}\b(program|code|script|function|"
                          r"python)\b|\b(run|use) (some )?(code|python)\b", re.IGNORECASE)


def is_code_request(text: str) -> bool:
    return bool(CODE_REQUEST.search(text))


def is_scene_request(text: str) -> bool:
    return bool(SCENE_REQUEST.search(text))


# Phrasing that might be asking for a performance without the obvious words
# ("Ivy and Alex, interview Max for a job"); these get a quick yes/no check.
SCENE_HINT = re.compile(
    r"\b(interview|pretend|role|act|acting|perform|scene|skit|play|debate|argue|pitch|sell|sing|"
    r"you'?re (a|an|the)|you are (a|an|the)|i want you|you (two|guys|all|both|three)|let'?s)\b",
    re.IGNORECASE)

CLASSIFY_SCENE = """Robot heads named {names} are chatting with people in a room. A person just said: "{text}"

Most of what people say is ordinary conversation: questions, topics to talk about, comments, steering the chat ("let's talk about X", "what do you think of Y?"). That is "no".

Answer "yes" only if the person is asking the heads to put on a performance: play roles or characters, pretend, act out a scene or story, or stage a mock interview, debate, pitch or game with each other.

Examples:
"Alex, interview Ivy for a job as a chef" -> yes
"You two argue about whether a hot dog is a sandwich" -> yes
"Let's pretend we're pirates" -> yes
"Ivy, what's your favourite food?" -> no
"Tell me a story" -> no
"Let's talk about AI" -> no
"Guys, let's focus on work. What surprised you this year?" -> no
"Let's not talk about music so much" -> no

Answer only yes or no."""


def wants_scene(client: cohere.ClientV2, text: str, names: list[str]) -> bool:
    """Is `text` asking the heads to act something out? Obvious phrasing is
    caught by a pattern; instruction-like phrasing gets a quick (~0.3s) check
    with the chat model. (Only the pattern missed "interview Max for a job".)"""
    if is_scene_request(text):
        return True
    if not SCENE_HINT.search(text):
        return False
    try:
        res = client.chat(model=CHAT_MODEL,
                          messages=[{"role": "user", "content": CLASSIFY_SCENE.format(names=", ".join(names), text=text)}],
                          thinking={"type": "enabled", "token_budget": 16}, max_tokens=160, request_options=NO_RETRY)
    except Exception as e:
        log.warning("couldn't check for a scene request (%s); treating it as chat", e)
        return False
    answer = "".join(c.text for c in res.message.content if c.type == "text").strip().lower()
    log.info("is %r a scene request? %s", text, answer[:80])
    # Usually just "yes"/"no", but sometimes it reasons first; the verdict comes last.
    verdicts = re.findall(r"\b(yes|no)\b", answer)
    return bool(verdicts) and verdicts[-1] == "yes"


SHOULD_CONTINUE = """Robot heads named {names} are chatting out loud with people in a room. They should be \
brief: most of the time one head answers and then they all go quiet and wait for a person. Another head only \
speaks up when the last line clearly calls for it.

Recent conversation:
{history}

Should another head reply right now? Answer "yes" only if the last line asks another head something, names \
one and expects an answer, or leaves an obvious open thread that would be awkward to leave hanging. If it \
answers, wraps up, agrees, or is just a remark, answer "no". Reply with one word: yes or no."""


def should_continue(client: cohere.ClientV2, names: list[str], history: list[str]) -> bool:
    """Should another head answer the last line, or should they all go quiet
    for a person? Asks the small model; quiet if it can't be asked."""
    prompt = SHOULD_CONTINUE.format(names=", ".join(names), history="\n".join(history))
    try:
        res = client.chat(model=JUDGE_MODEL, messages=[{"role": "user", "content": prompt}],
                          max_tokens=10, request_options=NO_RETRY)
    except Exception as e:
        log.warning("couldn't ask whether to carry on (%s); going quiet", e)
        return False
    answer = "".join(c.text for c in res.message.content if c.type == "text").strip().lower()
    return answer.startswith("yes")


# Calling the heads: "robots", "robotic", "bot", "Theobot", "hey everyone",
# "wake up". Always taken as said to them (addressed), as a head's name is.
CALLS_HEADS = re.compile(r"\brobo\w*|\b\w*bots?\b|^\W*wake up\b|"
                         r"^\W*(?:hey|hi|hello|hiya|okay|ok|morning|good (?:morning|afternoon|evening))[,!]?\s+"
                         r"(?:heads|everyone|everybody|all|y'all|you (?:guys|all|two|three))\b", re.IGNORECASE)
ADDRESSED = """Talking robot heads named {names} sit in a room where people also talk among \
themselves, on the phone and to no one in particular. The heads' microphone just picked this up: "{text}"

Could it be said to the heads? Answer "no" only when it's clearly NOT meant for them: people talking to \
each other (about someone else, plans, errands, mid-conversation replies), someone on the phone, or \
muttering to themselves. A greeting, a question or a request that could be for the heads is "yes", and so \
is anything said about the heads themselves ("they're so cool", "look, it's talking"): they may answer that. \
When unsure, "yes".

Examples:
"Hey, what's your name?" -> yes
"Is anyone there?" -> yes
"Do you know any good songs?" -> yes
"Tell me a joke" -> yes
"Hi, who are you?" -> yes
"Whoa, these are amazing. Do they talk?" -> yes
"Did you finish the report?" -> no
"Okay so what do we do now" -> no
"Yeah, I think it's in the kitchen" -> no
"Hmm, where did I put my keys" -> no
"I'm grabbing a coffee, want one?" -> no
"So anyway, he said no" -> no
"We should head out soon" -> no

Answer only yes or no."""


ADDRESSED_AFTER = """Talking robot heads named {names} sit in a room with people. Sometimes the people talk \
with the heads; often they talk among themselves (to each other, to their kids, about what they're doing) and \
the heads' microphone hears that too. The conversation so far ("Human" is anyone in the room):

{recent}

Then the microphone picked this up: "{text}"

Is the person talking WITH the heads right now, or among the PEOPLE? It's the heads if it takes up what a head \
just said (answers its question, reacts to it, thanks it) or asks or tells the heads something (a question, \
a request, a greeting), or says something about the heads ("they're so cool", "it's talking to us"). It's the \
people only if it's clearly their own business (errands, family logistics, talking to their kids about something \
else) and would make just as much sense had the heads said nothing. When unsure, HEADS.

Examples:
Theo: "What's your favourite candy?" / Heard: "Probably the sour ones." -> HEADS
Theo: "Bold choice." / Heard: "Can you tell us a story?" -> HEADS
Theo: "Twinkle, twinkle, little star." / Heard: "Aw, that's lovely." -> HEADS
Theo: "Happy Halloween!" / Heard: "This is amazing. They talk to each other, like a hive." -> HEADS
Theo: "Two of those, got it." / Heard: "Okay, what else do you need? How many of these? Two." -> PEOPLE
Theo: "A proper taxonomy." / Heard: "Step three. But where does it go?" -> PEOPLE
Theo: "Sounds like a busy table." / Heard: "Are you coloring? Good job, sweetie." -> PEOPLE

Answer only HEADS or PEOPLE."""


LISTENERS = """Talking robot heads are in a conversation{show}. Recently:
{recent}
{speaker} is saying this out loud right now: "{line}"

The others are listening: {listeners}.
For each listener, the small sound they make while listening, if any: "laugh" (only if it's actually funny \
to them), "mm", "yeah", "ok", "oh" (surprised), or "none". Most lines get no reaction from most listeners: \
"none" is the usual answer, and at most one or two react. Fit each one's character.

Reply with JSON only, every listener's name as a key: {example}"""


FUNNIEST = """You're the producer of a live comedy interview show in the style of an improv podcast. \
{host} is hosting{guests}. Right now: {goal}

The show so far:
{recent}

{host}'s possible next lines:
{drafts}

Which one gets the biggest laugh from a live audience while still doing what the show needs right now? \
Funny means specific, surprising and committed: a precise absurd detail, taking something said completely \
literally, a well-timed callback. Not funny: explaining the joke, generic banter, puns for their own sake, \
saying something about a guest they haven't said yet, or making up what a guest said or did. \
Shorter wins a tie.

Reply with JSON only: {{"best": <the line's number>, "why": "a few words"}}"""
# The judge for interview drafts (Room._compose_host): the default chat model.
# The small judge model picked near enough at random between drafts.
FUNNY_MODEL = CHAT_MODEL


def pick_funniest(client, host: str, goal: str, drafts: list[str], recent: list[str] = (),
                  guests: list[str] = ()) -> tuple[int, str]:
    """Which of `drafts` (the host's possible lines) is funniest for the
    show, and why: (index, reason). (0, "") if it can't be asked."""
    if len(drafts) < 2:
        return 0, ""
    prompt = FUNNIEST.format(host=host, guests=f" {' and '.join(guests)}" if guests else "", goal=goal,
                             recent="\n".join(recent[-6:]) or "(it's just starting)",
                             drafts="\n".join(f"{i + 1}. {d}" for i, d in enumerate(drafts)))
    try:
        res = client.chat(model=FUNNY_MODEL, messages=[{"role": "user", "content": prompt}], max_tokens=60,
                          temperature=0, response_format={"type": "json_object"}, request_options=NO_RETRY)
        pick = json.loads(_json_only("".join(c.text for c in res.message.content if c.type == "text")))
        best = int(pick.get("best")) - 1
    except Exception as e:
        log.info("couldn't pick the funniest draft (%s); taking the first", e)
        return 0, ""
    if not 0 <= best < len(drafts):
        return 0, ""
    return best, str(pick.get("why") or "")[:120]


def pick_reactions(client: cohere.ClientV2, speaker: str, line: str, listeners: list[tuple[str, str]],
                   recent: list[str] = (), show: str = "") -> dict[str, str]:
    """How each listener (name, bio) reacts to `line` as `speaker` says it
    (Room._listener_reactions): {name: "laugh"|"mm"|"yeah"|"ok"|"oh"|"none"}.
    The small model, asked while the line plays; {} if it can't be asked."""
    who = "; ".join(f"{n} ({bio})" if bio else n for n, bio in listeners)
    prompt = LISTENERS.format(show=f" ({show})" if show else "", recent="\n".join(recent[-4:]) or "(nothing yet)",
                              speaker=speaker, line=line, listeners=who,
                              example=json.dumps({n: "none" for n, _ in listeners}))
    try:
        res = client.chat(model=JUDGE_MODEL, messages=[{"role": "user", "content": prompt}], max_tokens=80,
                          response_format={"type": "json_object"}, request_options=NO_RETRY)
        picks = json.loads(_json_only("".join(c.text for c in res.message.content if c.type == "text")))
    except Exception as e:
        log.info("couldn't pick listening reactions (%s)", e)
        return {}
    return {str(k): str(v) for k, v in picks.items()} if isinstance(picks, dict) else {}


def addressed(client: cohere.ClientV2, text: str, names: list[str], recent: list[str] = ()) -> bool:
    """Could `text` be said to the heads (room.Room asks whenever no head was
    named)? Calling them is caught by a pattern; the rest goes to a model.
    With no `recent` lines (the heads have been quiet), the chat model (~0.4s),
    leaning yes: on a test set it let every real address through and stopped 7
    of 11 lines of chatter (the small judge model, and Command A+ without
    thinking, got half wrong either way). With them, Command A+ thinking a
    little (~0.8s), and only for long lines (room.REPLY_WORDS): on 13 from a
    family at the table after a head spoke it got 3 in 26 tries wrong, where
    the chat model, even at 150 tokens of thinking, got a third wrong. On short
    ones it ignored real questions ("What object am I holding up?") even at
    200. Yes if it can't be asked."""
    if CALLS_HEADS.search(text):
        return True
    try:
        if recent:
            prompt = ADDRESSED_AFTER.format(names=", ".join(names), recent="\n".join(recent), text=text)
            res = client.chat(model=COMMAND_A_PLUS, messages=[{"role": "user", "content": prompt}],
                              thinking={"type": "enabled", "token_budget": 80}, temperature=0, max_tokens=300,
                              request_options=NO_RETRY)
        else:
            prompt = ADDRESSED.format(names=", ".join(names), text=text)
            res = client.chat(model=CHAT_MODEL, messages=[{"role": "user", "content": prompt}],
                              thinking={"type": "enabled", "token_budget": 32}, max_tokens=300,
                              request_options=NO_RETRY)
    except Exception as e:
        log.warning("couldn't ask whether %r was said to the heads (%s); answering it", text, e)
        return True
    answer = "".join(c.text for c in res.message.content if c.type == "text").strip().lower()
    verdicts = re.findall(r"\b(yes|no|heads|people)\b", answer)
    return not verdicts or verdicts[-1] in ("yes", "heads")


HANDS_OVER = """Robot heads named {names} are chatting with people in a room. A person just said: "{text}"

Usually one head answers a person and then they all wait for the person to speak again. Is the person instead \
explicitly asking the heads to talk TO EACH OTHER for a while: interview one another, discuss or debate something \
between them, quiz each other, chat amongst themselves, or otherwise carry on a back-and-forth without them? \
That includes asking one head to put questions to the others, host them, or run the show with them as guests.

Only "yes" if the person asks for an exchange between heads. Questions to the heads, even about another head, \
asking all of them for their answer, or asking one head for more, are "no": the person wants the answer.

Examples:
"Theo, interview Mr Pumpkin about being a pumpkin" -> yes
"Mr Pumpkin, can you ask Dracula a few things about himself?" -> yes
"Dracula, you're the host tonight, so get your guests talking" -> yes
"You two discuss whether cats are better than dogs" -> yes
"Think hard about some party games, then play one with each other" -> yes
"Keep chatting amongst yourselves, I'm just listening" -> yes
"What do you all think of pineapple on pizza?" -> no
"Theo, what do you think of Mr Pumpkin?" -> no
"More questions, Theo?" -> no
"Mr Pumpkin, what's your favourite candy?" -> no
"Can you guys sing me a song?" -> no
"Tell me a joke" -> no

Answer only yes or no."""


# A head asked to host or question the others: yes without asking the model,
# which said no to "Theo, can you ask some questions to your guests?" (Dec 4).
HOSTING = re.compile(
    r"\binterview\b|\bask (?:(?:some|a few|a couple of|any|more) )?(?:more )?questions\b|"
    r"\bask (?:each other|one another|your guests|the others|the other heads|them|him|her)\b|"
    r"\b(?:you'?re|you are) (?:the |our )?host\b|\bget (?:your|the) guests\b|"
    r"\b(?:show|podcast) to run\b|\brun (?:the|your|this) (?:show|podcast)\b", re.IGNORECASE)
# But not the person asking: "Can I ask you some questions?"
PERSON_ASKS = re.compile(r"\b(?:i|we|let me|let us|let's)\b[^.?!]{0,15}\b(?:ask|interview)\b", re.IGNORECASE)


def is_hosting(text: str) -> bool:
    return bool(HOSTING.search(text)) and not PERSON_ASKS.search(text)


def hands_over(client: cohere.ClientV2, text: str, names: list[str]) -> bool:
    """Is the person asking the heads to carry on between themselves (room.
    Room._decide_next), rather than to answer them? No if it can't be asked."""
    if is_hosting(text):
        log.info("does %r hand the floor to the heads? yes (hosting)", text)
        return True
    try:
        res = client.chat(model=CHAT_MODEL,
                          messages=[{"role": "user", "content": HANDS_OVER.format(names=", ".join(names), text=text)}],
                          # Room to think (~1.2s): at 16 tokens it was a coin toss. It's asked
                          # while the reply is made and said, so the time doesn't show.
                          thinking={"type": "enabled", "token_budget": 300}, max_tokens=600,
                          request_options=NO_RETRY)
    except Exception as e:
        log.warning("couldn't ask whether the heads should carry on (%s); waiting for the person", e)
        return False
    answer = "".join(c.text for c in res.message.content if c.type == "text").strip().lower()
    log.info("does %r hand the floor to the heads? %s", text, answer[:80])
    # As wants_scene: the verdict comes last.
    verdicts = re.findall(r"\b(yes|no)\b", answer)
    return bool(verdicts) and verdicts[-1] == "yes"


def is_scene_stop(text: str) -> bool:
    return bool(SCENE_STOP.search(text))


def plan_scene(client: cohere.ClientV2, request: str, cast: list[tuple[str, str]]) -> dict:
    """One call: a title, setting, a character for each head and an outline of
    beats, as {"title", "setting", "roles": {head: {"character", "who"}},
    "beats": [{"lead": head, "what"}]}."""
    names = [n for n, _ in cast]
    # Names only: with their real-life bios, the planner kept casting the heads
    # as themselves ("Welcome to Cohere").
    performers = ", ".join(names)
    prompt = f"""Plan a short scene for these performers to act out loud, from this request: "{request}"

Performers: {performers}

Rules:
- If the request says who plays what or who does what to whom (e.g. "Ivy and Alex interview Max"), cast exactly that and build the scene around it.
- If they name a kind of story (e.g. "a Shakespeare play"), pick a famous, specific one and use its real characters (Romeo, Juliet, the Nurse...), its real setting and its real plot. The performers' jobs and lives are irrelevant: no tech, AI or startup twist unless the request asks for one.
- Otherwise invent a fun premise with clear characters who want different things.
- Characters are fictional, never the performers themselves, unless the request puts a performer in the scene as themselves (e.g. "Max is being interviewed"): then that performer plays themselves, with their own name as the character. In the beats, call everyone by their character's name.
- Each performer plays exactly one character. Pick characters who clash or have strong chemistry, so the dialogue has sparks.
- Only the cast characters appear in the beats: if a beat needs Juliet, someone must be playing Juliet. Pick the part of the story that works with exactly these characters.
- 5 to 7 beats: concrete moments of conflict, surprise or comedy, building to the story's ending. Each beat's lead is the performer whose character drives that moment; spread the leads across all performers. The last beat ends the story.

Reply with JSON only:
{{"title": "...", "setting": "one sentence", "roles": {{"<performer>": {{"character": "...", "who": "one sentence: who they are and what they want"}}}}, "beats": [{{"lead": "<performer>", "what": "one sentence"}}]}}"""
    res = client.chat(model=CHAT_MODEL, messages=[{"role": "user", "content": prompt}],
                      response_format={"type": "json_object"},
                      thinking={"type": "enabled", "token_budget": 256}, max_tokens=1200,
                      request_options=NO_RETRY)
    plan = json.loads("".join(c.text for c in res.message.content if c.type == "text"))

    # Make sure every head has a part and every beat has a real lead.
    roles = {n: r for n, r in (plan.get("roles") or {}).items() if n in names}
    for n in names:
        roles.setdefault(n, {"character": n, "who": f"{n}, playing along"})
    beats = [b for b in plan.get("beats") or [] if isinstance(b, dict) and b.get("what")]
    for i, b in enumerate(beats):
        if b.get("lead") not in names:
            b["lead"] = names[i % len(names)]
    if not beats:
        raise ValueError("the scene plan had no beats")
    return {"title": plan.get("title") or "A scene", "setting": plan.get("setting") or "",
            "roles": roles, "beats": beats[:8]}


def cast_script(client: cohere.ClientV2, roles: list[tuple[str, list[str]]],
                heads: list[tuple[str, str]]) -> dict[str, str]:
    """Script mode's casting (script.auto_cast): which head suits each role,
    from the role's first lines and each head's bio, as {role: head}. A head
    may take more than one role when there are more roles than heads. {} if it
    can't be asked."""
    parts = "\n".join(f"- {name}: " + " / ".join(f'"{s}"' for s in sample) for name, sample in roles)
    performers = "\n".join(f"- {n}: {bio}" if bio else f"- {n}" for n, bio in heads)
    prompt = f"""Cast a script for robot heads to read out loud. Give each role to the performer whose personality \
and voice fits it best. Use every performer if there are enough roles; when there are more roles than performers, \
some play two, but avoid giving one performer two roles that talk to each other.

Roles (with their first lines):
{parts}

Performers:
{performers}

Reply with JSON only, every role as a key and a performer's exact name as its value: \
{json.dumps({name: "<performer>" for name, _ in roles})}"""
    try:
        res = client.chat(model=CHAT_MODEL, messages=[{"role": "user", "content": prompt}], max_tokens=400,
                          response_format={"type": "json_object"}, request_options=NO_RETRY)
        picks = json.loads(_json_only("".join(c.text for c in res.message.content if c.type == "text")))
    except Exception as e:
        log.info("couldn't ask who should play what (%s); sharing the roles out", e)
        return {}
    return {str(k): str(v) for k, v in picks.items()} if isinstance(picks, dict) else {}


HIVE_PROMPT = """Robot heads named {names} are in a room with people. They are about to speak as one creepy \
robot hive mind, passing the words between them mid-sentence. Someone just said to them: "{request}"
{context}
Write exactly what the hive mind says out loud:
- If they asked for a poem, song or speech, give its real lines word for word (up to eight lines; public \
domain is fine to quote), one line per entry, then one closing entry of your own: two or three short \
sentences.
- Otherwise tell a story as "we": five to eight short sentences with a real arc, eerie and a little \
funny, about this room or the people in it, building to a twist, then one ominous final entry of two or \
three short sentences.
- Only the spoken words: nothing about the heads or the performance, no titles, labels, asterisks, \
quotes or dialogue, and never the heads' names. End every line with punctuation.

Reply with JSON only: {{"lines": ["...", "..."]}}. The last entry (all two or three sentences of it) is said by every head together."""


def knowledge_prompt(knowledge: str, scenario: str = "") -> str:
    """The scenario (scenarios.py) and shared knowledge (knowledge.txt), as
    added to a head's prompt."""
    out = ""
    if scenario:
        out += ("\n\nWhere you are and who you're with right now (let it shape what fits to say; "
                "don't announce it):\n" + scenario)
    if knowledge:
        out += ("\n\nThings everyone in this room knows. Use them when they fit; don't recite them "
                "unprompted:\n" + knowledge)
    return out


SHARE_PROMPT = """A person just showed {label} to three robot heads who can't see or read it \
themselves; they'll react to your write-up of it out loud. Write it up for them: what it is, the \
specifics worth reacting to (who and what is in it, the setting, any text in it word for word, the \
main points or claims), and anything odd, funny, impressive or debatable about it. Don't give your \
own opinion of it; they'll have theirs. Plain prose, {words} words at most, no headings or lists."""


def describe_share(client: cohere.ClientV2, shared) -> str:
    """What a person showed the heads (share.Shared), written up as text for
    them to react to: the chat model looks at a photo itself."""
    if shared.image:
        prompt = SHARE_PROMPT.format(label=shared.label, words=120)
        content = [{"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": shared.image}}]
    else:
        prompt = SHARE_PROMPT.format(label=shared.label, words=180)
        content = prompt + "\n\nHere it is:\n\n" + shared.text
    res = client.chat(model=CHAT_MODEL, messages=[{"role": "user", "content": content}],
                      thinking={"type": "enabled", "token_budget": 64}, max_tokens=600, request_options=NO_RETRY)
    return "".join(c.text for c in res.message.content if c.type == "text").strip()


# A random spark for a character nobody described, so "surprise me" doesn't
# keep inventing the same quirky inventor.
CHARACTER_ROLES = [
    "retired lighthouse keeper", "overconfident sommelier", "Victorian ghost", "sports commentator",
    "space-station janitor", "1920s radio announcer", "medieval knight", "jazz saxophonist",
    "nature documentary narrator", "grumpy chess grandmaster", "pirate captain", "yoga instructor",
    "film noir detective", "time traveller from the year 2300", "theatre kid", "hockey dad",
    "opera singer", "rodeo cowboy", "small-town librarian", "game show host", "beekeeper",
    "retired stunt double", "competitive baker", "museum night guard", "ship's cook",
]
CHARACTER_TWISTS = [
    "who is secretly terrified of birds", "who rates everything out of ten", "who talks in food metaphors",
    "who has a long-running rivalry with a toaster", "who is convinced it's still 1987",
    "who narrates their own actions", "who collects spoons and brings them up constantly",
    "who answers with a question when nervous", "who is very proud of one mediocre poem",
    "who has strong opinions about fonts", "who thinks they're in a heist movie",
    "who is always about to tell a story about their uncle", "who whispers when excited",
    "who keeps score of every conversation", "who believes they're royalty",
]

CHARACTER_PROMPT = """Invent a character for a small talking robot head: an animatronic head with a flapping jaw and big mechanical eyes that chats out loud with people, and with other robot heads, in an office. {brief}

Write their name and their personality prompt. {naming} The prompt speaks to them as "you" throughout (never "he", "she" or "they"), starts "You are <name>, ...", and is 120 to 220 words of plain text (no markdown, no bold) under these three headings, each on its own line:

WHO YOU ARE
- background, what they do, what they care about, a few strong opinions
HOW YOU TALK
- their rhythm and register, catchphrases and verbal tics
QUIRKS
- two or three memorable quirks or running bits that come up in conversation

Make it vivid and specific, not generic. Their personality is the point: mention the robot head at most once, and don't describe its jaw or eyes. Funny is good; mean is not; keep it safe for work. Don't write rules about reply length, formatting or being an AI: only who they are and how they talk.

Reply with JSON only: {{"name": "...", "prompt": "..."}}"""


def generate_character(client: cohere.ClientV2, idea: str, taken: list[str] = (), name: str = "") -> dict:
    """{"name", "prompt"} for a character: from the page's description
    `idea`, or random when that's blank. `name`: what they're already called
    (kept); without one, a name is made up, avoiding `taken` unless the
    description names them."""
    if idea.strip():
        brief = (f'Whoever is making them described them: "{idea.strip()}". Keep every detail of that as given '
                 "(it may be a real person); fill gaps with things that fit it, never anything that contradicts or "
                 "replaces it.")
    else:
        brief = (f"Make them original and surprising. To start from: a {random.choice(CHARACTER_ROLES)} "
                 f"{random.choice(CHARACTER_TWISTS)}.")
    if name.strip():
        naming = f'Their name is "{name.strip()}": use exactly that.'
    else:
        naming = ("If the description gives their name, use exactly that. Otherwise make one up: distinctive "
                  "(not a stock robot or dog name), short and easy to say, since people call them by it out loud"
                  + (f", and not one of these, which are taken: {', '.join(taken)}." if taken else "."))
    res = client.chat(model=CHAT_MODEL, messages=[{"role": "user", "content": CHARACTER_PROMPT.format(
                          brief=brief, naming=naming)}],
                      response_format={"type": "json_object"}, temperature=1.0,
                      thinking={"type": "enabled", "token_budget": 64}, max_tokens=900,
                      request_options={"max_retries": 0, "timeout_in_seconds": 60})
    made = json.loads("".join(c.text for c in res.message.content if c.type == "text"))
    name, prompt = name.strip() or str(made.get("name", "")).strip(), str(made.get("prompt", "")).strip()
    if not name or not prompt:
        raise ValueError("the character came back incomplete; try again")
    return {"name": name[:40], "prompt": prompt}


# OmniVoice's voice design takes only these words, at most one from each group
# (omnivoice's _INSTRUCT_VALID_EN); anything else is an error.
VOICE_TAGS = [
    ["male", "female"],
    ["child", "teenager", "young adult", "middle-aged", "elderly"],
    ["very low pitch", "low pitch", "moderate pitch", "high pitch", "very high pitch"],
    ["whisper"],
    ["american accent", "british accent", "australian accent", "canadian accent", "indian accent",
     "chinese accent", "japanese accent", "korean accent", "russian accent", "portuguese accent"],
]
VOICE_DESIGN_PROMPT = """Someone described the voice they want for a talking character: "{description}"

Pick the words that come closest, at most one from each group, and leave a group out if nothing in the
description points to it:
{groups}

JSON only: {{"tags": ["..."]}}"""


def voice_tags(client: cohere.ClientV2, description: str) -> str:
    """OmniVoice's voice-design instruction ("female, elderly, british accent")
    for a description in any words ("a creepy old witch"). Tags given exactly
    are used as they are, without asking the model."""
    def valid(tags: list[str]) -> list[str]:
        kept = []
        for group in VOICE_TAGS:
            hits = [t for t in tags if t in group]
            kept += hits[:1]
        return kept
    given = [t.strip() for t in description.lower().split(",") if t.strip()]
    if given and valid(given) == given:
        return ", ".join(given)
    res = client.chat(model=CHAT_MODEL, messages=[{"role": "user", "content": VOICE_DESIGN_PROMPT.format(
                          description=description.strip()[:300],
                          groups="\n".join("- " + ", ".join(g) for g in VOICE_TAGS))}],
                      # The schema keeps it to the words OmniVoice takes (unconstrained,
                      # it sometimes rambled on in a string until it ran out of tokens).
                      response_format={"type": "json_object", "schema": {
                          "type": "object", "required": ["tags"], "properties": {"tags": {
                              "type": "array", "items": {"type": "string",
                                                         "enum": [t for g in VOICE_TAGS for t in g]}}}}},
                      thinking={"type": "enabled", "token_budget": THINKING_BUDGET}, max_tokens=300,
                      request_options={"max_retries": 0, "timeout_in_seconds": 30})
    tags = json.loads("".join(c.text for c in res.message.content if c.type == "text")).get("tags") or []
    tags = valid([str(t).strip().lower() for t in tags])
    if not tags:
        raise ValueError("couldn't turn that into a voice; try words like old, deep, whispery or British")
    return ", ".join(tags)


def hive_text(client: cohere.ClientV2, request: str, names: list[str], recent: list[str] = (),
              knowledge: str = "") -> list[str]:
    """The hive mind's lines for `request`: a story, or the poem or speech
    asked for. Its own call rather than a head's reply: under a head's
    one-short-sentence persona, the model echoed the request back instead."""
    context = ("Recent conversation, for context:\n" + "\n".join(recent) + "\n") if recent else ""
    if knowledge:
        context += "What the hive mind knows:\n" + knowledge + "\n"
    res = client.chat(model=CHAT_MODEL, messages=[{"role": "user", "content": HIVE_PROMPT.format(
                          names=", ".join(names), request=request, context=context)}],
                      response_format={"type": "json_object"},
                      thinking={"type": "enabled", "token_budget": 128}, max_tokens=900,
                      request_options=NO_RETRY)
    lines = json.loads("".join(c.text for c in res.message.content if c.type == "text")).get("lines") or []
    # Every line ends a sentence, so the hive mind splits and pauses on it
    # (a poem's "yellow wood," becomes "yellow wood.").
    lines = [clean_for_speech(str(line)).rstrip(",;:—– ").replace('"', "") for line in lines]
    # "The hive mind, united, declares: ..." -> just what it declares.
    lines = [line[m.end():] if (m := ACTION_LEAD_IN.match(line)) and len(line[m.end():].split()) >= 2
             else line for line in lines]
    lines = [line[:1].upper() + line[1:] for line in lines]
    return [line if line[-1] in ".!?" else line + "." for line in lines if line]


DEEP_HANDOFF_PROMPT = """{lead} is one of several robot heads in a room with people. Someone just asked: \
"{request}"
{lead} is going to think hard about it, and first hands parts of the research to the other heads: {helpers}.
{lead} is: {bio}

First pick each of the other heads a different, concrete job that only makes sense for this question (if \
it needs exact counting, dates or numbers, one job can be running some code on it).
Then write the one line {lead} says out loud to hand out those jobs, performed as {tone}: use that \
character's vocabulary, rhythm and attitude all the way through, so the line could only have come from \
them, while still sounding like {lead}. Under thirty words. Plain spoken words only, numbers as words, \
no asterisks.

Reply with JSON only: {{"tasks": {{"<name>": "<their job>"}}, "line": "..."}}"""

DEEP_MUSINGS_PROMPT = """Robot heads named {helpers} are thinking out loud while they research a question for {lead}, \
who mutters along with them and gives the answer afterwards. The question: "{request}"
Their jobs: {tasks}
How each of them mutters:
{styles}

The reasoning behind the answer:
<reasoning>
{thinking}
</reasoning>

Turn that reasoning into what they mutter out loud as they work: {n} short lines, in order, following its \
steps (its facts, numbers, guesses, doubts and corrections), each said by one of {speakers}, in the way \
they mutter ({lead} chimes in now and then, steering or second-guessing, in at most a third of the lines): anyone should be able to tell who's talking without names. Every line is about the reasoning \
and nothing else; if it runs out, stop early. Half-finished, overheard thoughts ("Okay, so if that \
holds, then... hmm, no."), not a tidy summary. At least once they really disagree: one of them is wrong, \
digs in, and gets corrected (or wins), and they cut each other off ("Wait, no..."). {code}The answer, \
and every number in it, is {lead}'s to reveal at the end, so none of the lines (least of all the last) gives \
it away. Four to fifteen words each. Everything is spoken aloud: numbers in words and rounded the way people say \
them ("about sixteen billion", "roughly two centimetres", never "16,633,491,995" or "23.11 mm"), no \
asterisks, and no speaker names as labels.

Reply with JSON only: {{"lines": [{{"head": "<name>", "line": "..."}}]}}"""


PYTHON_TOOL = {"type": "function", "function": {
    "name": "run_python",
    "description": ("Run a short Python 3 script in a sandbox and get what it prints (stdout, stderr). "
                    "Use it whenever an exact answer beats a guess: counting letters or words, dates and "
                    "weekdays, arithmetic, unit conversions, word puzzles, simulations. No internet; "
                    "about ten seconds at most. numpy and sympy are installed, and an English word "
                    "list is at /usr/share/dict/words. Print the result."),
    "parameters": {"type": "object", "properties": {"code": {"type": "string", "description": "The script."}},
                   "required": ["code"]}}}


def python_tool(run: Callable[[str], dict]) -> dict:
    """The run_python tool for Brain.stream: {name: (definition, args -> result)}."""
    return {"run_python": (PYTHON_TOOL, lambda args: run(str(args.get("code", ""))))}


LOG_TOOL = {"type": "function", "function": {
    "name": "read_server_log",
    "description": ("Read the robot heads' own server log, newest last: what the mics heard, who answered, "
                    "connections and reconnections, errors, timings. Use it when someone asks what's been going "
                    "on with you or the other heads, why something went wrong, or what happened earlier."),
    "parameters": {"type": "object", "properties": {
        "contains": {"type": "string", "description": "Only lines with this text (any case), e.g. a head's name, "
                                                      "'reconnected', 'failed' or 'stalled'. Leave out for everything."},
        "lines": {"type": "integer", "description": "How many of the latest lines, up to 150 (default 60)."}}}}}


def log_tool(read: Callable[[str, int], dict]) -> dict:
    """The read_server_log tool for Brain.stream."""
    return {"read_server_log": (LOG_TOOL, lambda args: read(str(args.get("contains") or ""),
                                                            int(args.get("lines") or 60)))}


WEB_SEARCH_TOOL = {"type": "function", "function": {
    "name": "web_search",
    "description": ("Search the web. Use it for anything current or that you don't know for sure: news, "
                    "recent events, scores, prices, release dates, who someone is or what they did lately. "
                    "Returns a short answer and the top results with snippets."),
    "parameters": {"type": "object", "properties": {"query": {"type": "string", "description": "The search."}},
                   "required": ["query"]}}}


def _tavily(body: dict) -> dict:
    req = urllib.request.Request("https://api.tavily.com/search", data=json.dumps(body).encode(), headers={
        "Content-Type": "application/json", "Authorization": f"Bearer {os.getenv('TAVILY_API_KEY', '')}"})
    with urllib.request.urlopen(req, timeout=10) as res:
        return json.load(res)


def web_search(query: str) -> dict:
    """Tavily search (TAVILY_API_KEY): {"answer", "results": [{title, url, content}]},
    or {"error"}. A basic search is one credit; the free tier is 1,000 a month."""
    try:
        data = _tavily({"query": query[:400], "search_depth": "basic", "max_results": 5, "include_answer": True})
    except Exception as e:
        return {"error": f"search failed: {e}"}
    return {"answer": data.get("answer") or "",
            "results": [{"title": r.get("title", ""), "url": r.get("url", ""),
                         "content": (r.get("content") or "")[:500]} for r in data.get("results", [])[:5]]}


def web_search_tool() -> dict:
    """The web_search tool for Brain.stream, if there's a Tavily key; else none."""
    if not os.getenv("TAVILY_API_KEY"):
        return {}
    return {"web_search": (WEB_SEARCH_TOOL, lambda args: web_search(str(args.get("query", ""))))}


# Asking for a poem recited: its real text is looked up on Wikisource (which
# only hosts public-domain and freely licensed texts), not recited from the
# model's memory, which got lines wrong, stopped early or narrated instead.
POEM_HINT = re.compile(r"\b(poems?|poetry|recite|recitation|verses?|sonnets?|stanzas?|odes?|limericks?|ballads?|"
                       r"rhymes?)\b", re.IGNORECASE)
POEM_QUERY = """Someone asked robot heads: "{text}"

If they want an existing poem recited (named, described, or just "a poem by" a poet), give its exact title \
and poet. If they only name a poet or a theme, pick that poet's (or a famous poet's) best-known poem from \
before 1929. If they want a new poem made up, or aren't asking for a poem at all, give null for all three.
Reply with JSON only: {{"title": "...", "poet": "...", "first_line": "..."}}"""
# "Make up a poem about pizza": they want a new one, so nothing to look up.
NEW_POEM = re.compile(r"\b(make|made|making|write|compose|invent|create|improvise)\b.{0,30}\b(poem|verse|sonnet|"
                      r"limerick|ode|haiku|rhyme)|\b(new|original|your own)\b.{0,15}\b(poem|verse)", re.IGNORECASE)
WIKISOURCE = "https://en.wikisource.org/w/api.php"
# A recital is whole stanzas, up to about this many lines.
MAX_POEM_LINES = 24


def _wikisource(params: dict) -> dict:
    url = WIKISOURCE + "?" + urllib.parse.urlencode({**params, "format": "json"})
    req = urllib.request.Request(url, headers={"User-Agent": "medusa-robot-heads/1.0 (poem lookup)"})
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=6) as res:
                return json.load(res)
        except urllib.error.HTTPError as e:
            # Rate-limited: wait as asked (briefly; a head is waiting to speak), once.
            if e.code != 429 or attempt:
                raise
            time.sleep(min(float(e.headers.get("Retry-After") or 2), 4))
        except (urllib.error.URLError, TimeoutError):
            # The connection to Wikisource times out now and then; once more.
            if attempt:
                raise


def poem_lines(wikitext: str) -> list[str]:
    """The lines of the <poem>s in a Wikisource page's source, markup removed;
    "" between stanzas."""
    blocks = re.findall(r"<poem[^>]*>(.*?)</poem>", wikitext, re.S | re.IGNORECASE)
    if not blocks:
        return []
    text = "\n\n".join(blocks)
    for _ in range(3):  # templates can nest
        text = re.sub(r"\{\{[^{}]*\}\}", "", text)
    text = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", text)  # [[link|shown]] -> shown
    text = re.sub(r"<ref[^>]*>.*?</ref>|<[^>]+>", "", text, flags=re.S)
    text = re.sub(r"'{2,}", "", text).replace("&nbsp;", " ").replace("&mdash;", "—")
    return _tidy(text.strip().splitlines())


def html_poem_lines(page_html: str) -> list[str]:
    """The same from a rendered page, for editions whose text is pulled in
    from scanned book pages (not in their source): its div.poem blocks."""
    page_html = re.sub(r"<style[^>]*>.*?</style>", "", page_html, flags=re.S)
    blocks = re.findall(r'<div class="poem">(.*?)</div>', page_html, re.S)
    text = "\n\n".join(blocks)
    text = re.sub(r"<br\s*/?>", "\n", text)
    text = re.sub(r"</p>", "\n\n", text)
    # Page and line numbers ("1Tyger! Tyger!").
    text = re.sub(r'<span[^>]*class="[^"]*(pagenum|linenumber|wst-nr)[^"]*"[^>]*>.*?</span>', "", text, flags=re.S)
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    return _tidy(text.splitlines())


def _tidy(raw: list[str]) -> list[str]:
    """Lines with whitespace squashed, editors' brackets ("[The Tyger]") and
    rules ("________") dropped, and at most one "" between stanzas."""
    out = []
    for line in raw:
        line = " ".join(line.lstrip(":").split())
        if line and (re.fullmatch(r"[\W_\d]*", line) or re.fullmatch(r"\[.*\]", line)):
            continue
        if line or (out and out[-1]):
            out.append(line)
    while out and not out[-1]:
        out.pop()
    return out


def _plain(text: str) -> str:
    return re.sub(r"^(the|a|an) ", "", re.sub(r"[^a-z0-9 ]", "", text.lower())).strip()


# Sing to me: a head sings a short song of its own (singing.py). Checked
# before UNISON_CALL, so "sing for us" is one singer.
SING_CALL = re.compile(r"\b(sing|serenade)\b( (to |for )?(me|us|him|her|them|something|anything|a |an |about|"
                       r"happy|the)|\s*[?.!]*$)|\b(a|me a|us a) song\b|"
                       # "can you sing Ba Ba Black Sheep?", "Theo, sing the alphabet song"
                       r"\b(can|could|would|will|won't) (you|ya)( all| guys| two| three)?( please| just| maybe)? "
                       r"(sing|serenade)\b|"
                       # "okay everyone, sing Jingle Bells", "all of you sing"
                       r"\b(every ?(one|body)|all of you|(you|y')all|you guys),?( please| now| just)? sing\b|"
                       r"(^|[.!?]\s+)\W*(\w+,\s*)?(please |go on,? |now )?(sing|serenade)\b", re.IGNORECASE)


def is_sing_call(text: str) -> bool:
    return bool(SING_CALL.search(text))


# A song every head sings together: "sing together", "everyone sing".
GROUP_SING = re.compile(r"\b(every ?(one|body)|all of you|(you|y')all|you guys|all sing|sing all)\b", re.IGNORECASE)


def is_group_sing(text: str) -> bool:
    return is_unison_call(text) or bool(GROUP_SING.search(text))


SONG_PROMPT = """You are {name}, a robot head. In character: {bio}

Someone asked you: "{request}"

Write a short song to sing them: four to six lines, each five to nine syllables, simple words that are easy to
sing, rhyming in pairs, about what they asked for (or anything fun if they didn't say), in your own personality.
If they named a traditional song that's free for anyone to use (a nursery rhyme, a folk song, Happy Birthday),
sing its real words, up to eight lines, and give its title. For any other real song, write your own original
lyrics in its spirit, never the real song's words, and give no title.
Reply with JSON only: {{"title": "the traditional song's title, or null", "for": "the name of who it's for, if
they said (a birthday song's person), or null", "lines": ["...", "..."]}}
No labels, syllable counts or stage directions in the lines."""


def write_song(client: cohere.ClientV2, request: str, name: str, bio: str) -> tuple[str | None, str, list[str]]:
    """(title, who it's for, lines) of a short song for `name` to sing: a
    traditional song's real words with its title, or original lyrics and no
    title (songbook.py has the tunes)."""
    res = client.chat(model=CHAT_MODEL, messages=[{"role": "user", "content": SONG_PROMPT.format(
        name=name, bio=bio, request=request)}], response_format={"type": "json_object"},
        thinking={"type": "enabled", "token_budget": 128}, max_tokens=600, request_options=NO_RETRY)
    data = json.loads("".join(c.text for c in res.message.content if getattr(c, "text", None)))
    lines = [re.sub(r"^[\W\d]+|[*_#]|\s*\(\d+\)\s*$", "", str(ln)).strip() for ln in data.get("lines") or []]
    lines = [ln for ln in lines if ln and not re.match(r"(verse|chorus|title)\b", ln, re.IGNORECASE)][:8]
    title, person = (str(data.get(k) or "").strip() for k in ("title", "for"))
    return (title if title.lower() not in ("", "null") else None,
            person if person.lower() not in ("", "null") else "", lines)


SONG_NAMED = """Someone asked a robot head: "{request}"

Did they name a particular real song for it to sing? Reply with JSON only: {{"title": "the song's title, or null if \
they didn't name one", "artist": "who it's by, or null", "traditional": true if it's a traditional or public-domain \
song (a nursery rhyme, folk song, old carol, Happy Birthday), false if it's a modern, copyrighted one}}"""

SONG_SHEET = """Below are web pages about the song "{title}"{by}. From them, write down how it goes.

Reply with JSON only: {{"key": "its key, like G or Em", "bpm": its tempo if a page gives one, else null,
"lines": [{{"words": "...", "chords": ["G", "C"]}}, ...]}}

"lines": up to eight lines, in order, from the start of the song (the first verse, then the chorus if there's
room), each with the chords played over it, in order, as chord symbols only. {words}
If the pages don't show the song's chords, reply {{"key": null, "lines": []}}.

Pages:
{pages}"""
WORDS_REAL = 'The "words" are the song\'s real words, as the pages give them.'
# Chords aren't anyone's to own; a modern song's lyrics are, so they're not even taken down.
WORDS_NONE = 'Leave "words" empty (""): only the chords are wanted.'
CHORD = re.compile(r"^([A-G])([#b♯♭]?)(m(?!aj)|min|-)?")
SONGS_CACHE = Path(__file__).parent / "cache" / "songs"


def parse_chord(symbol: str) -> tuple[int, bool] | None:
    """(root pitch class, minor) for a chord symbol ("F#m7" -> (6, True)); None if it isn't one."""
    m = CHORD.match(symbol.strip())
    if not m:
        return None
    root = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}[m.group(1)]
    root += {"#": 1, "♯": 1, "b": -1, "♭": -1}.get(m.group(2), 0)
    return root % 12, bool(m.group(3))


def song_sheet(client: cohere.ClientV2, request: str) -> dict | None:
    """A song named in `request`, looked up on the web: {"title", "traditional",
    "key": (pitch class, minor) or None, "bpm", "lines": [(words, [(root, minor)])]},
    words only for a traditional song. None if no song was named, there's no
    Tavily key, or no chords were found. Kept in cache/songs, found or not."""
    if not os.getenv("TAVILY_API_KEY"):
        return None
    try:
        res = client.chat(model=CHAT_MODEL, messages=[{"role": "user", "content": SONG_NAMED.format(
            request=request)}], response_format={"type": "json_object"},
            thinking={"type": "enabled", "token_budget": 64}, max_tokens=300, request_options=NO_RETRY)
        named = json.loads("".join(c.text for c in res.message.content if c.type == "text"))
    except Exception as e:
        log.warning("couldn't tell which song was asked for (%s)", e)
        return None
    title, artist = (str(named.get(k) or "").strip() for k in ("title", "artist"))
    if title.lower() in ("", "null", "none"):
        return None
    artist = "" if artist.lower() in ("null", "none") else artist
    traditional = bool(named.get("traditional"))
    cached = SONGS_CACHE / (re.sub(r"[^a-z0-9]+", "-", f"{title} {artist}".lower()).strip("-")[:80] + ".json")
    if cached.exists():
        sheet = json.loads(cached.read_text(encoding="utf-8"))
    else:
        sheet = _find_sheet(client, title, artist, traditional)
        SONGS_CACHE.mkdir(parents=True, exist_ok=True)
        cached.write_text(json.dumps(sheet), encoding="utf-8")
    if not sheet.get("lines"):
        log.info("no chords found for %r", title)
        return None
    lines = []
    for line in sheet["lines"][:8]:
        chords = [c for c in map(parse_chord, line.get("chords") or []) if c]
        if chords:
            lines.append((str(line.get("words") or "").strip() if traditional else "", chords))
    if not lines:
        return None
    key = parse_chord(str(sheet.get("key") or "")) or lines[0][1][0]
    try:
        bpm = min(max(float(sheet.get("bpm") or 0), 70), 140) or None
    except (TypeError, ValueError):
        bpm = None
    log.info("song sheet for %r: key %s, %s", title, sheet.get("key"),
             " / ".join(" ".join(c for c in ln.get("chords") or []) for ln in sheet["lines"][:8]))
    return {"title": title, "traditional": traditional, "key": key, "bpm": bpm, "lines": lines}


def _find_sheet(client: cohere.ClientV2, title: str, artist: str, traditional: bool) -> dict:
    """The song's key, tempo and chords per line (and real words, if it's
    traditional) from a web search's pages; {"lines": []} if none."""
    query = f"{title} {artist} chords" + (" lyrics" if traditional else "")
    try:
        found = _tavily({"query": query, "search_depth": "basic", "max_results": 3, "include_raw_content": True})
    except Exception as e:
        log.warning("song search failed (%s)", e)
        return {"lines": []}
    pages = "\n\n---\n\n".join(f"{r.get('title', '')}\n{(r.get('raw_content') or r.get('content') or '')[:6000]}"
                                 for r in found.get("results", [])[:3])
    if not pages.strip():
        return {"lines": []}
    try:
        res = client.chat(model=CHAT_MODEL, messages=[{"role": "user", "content": SONG_SHEET.format(
            title=title, by=f" by {artist}" if artist else "", words=WORDS_REAL if traditional else WORDS_NONE,
            pages=pages)}], response_format={"type": "json_object"},
            thinking={"type": "enabled", "token_budget": 256}, max_tokens=1500, request_options=NO_RETRY)
        return json.loads("".join(c.text for c in res.message.content if c.type == "text"))
    except Exception as e:
        log.warning("couldn't read the song's chords (%s)", e)
        return {"lines": []}


def find_poem(client: cohere.ClientV2, request: str) -> tuple[str, list[str]] | None:
    """(title, lines) of the poem `request` asks for, from Wikisource, cut to
    whole stanzas (recital); None if it isn't asking for an existing poem or
    none was found. A handful of requests at most (search, the hits' source,
    the editions a "versions" page lists, then a couple of rendered pages for
    text pulled in from scans), as Wikisource rate-limits bursts."""
    if not POEM_HINT.search(request) or NEW_POEM.search(request):
        return None
    try:
        res = client.chat(model=CHAT_MODEL, messages=[{"role": "user", "content": POEM_QUERY.format(text=request)}],
                          response_format={"type": "json_object"}, thinking={"type": "enabled", "token_budget": 16},
                          max_tokens=120, request_options=NO_RETRY)
        want = json.loads("".join(c.text for c in res.message.content if c.type == "text"))
        title, poet, first = (str(want.get(k) or "").strip() for k in ("title", "poet", "first_line"))
        if not title or title.lower() in ("null", "none"):
            return None
        surname = _plain(poet.split()[-1]) if poet else ""

        def by_poet(name: str, text: str) -> bool:
            return not surname or surname in _plain(text) or surname in _plain(name)

        def is_it(name: str, lines: list[str]) -> bool:
            # Named for the poem ("Sonnet 18"), or starting the way it should.
            spoken = [line for line in lines if line]
            page = _plain(name.split("/")[-1].split(" (")[0])
            return len(spoken) >= 4 and (page == _plain(title) or _plain(title) in _plain(spoken[0])
                                         or bool(first and _plain(first)[:25] in _plain(spoken[0])))

        # The title alone: with the poet added, the poem's own page dropped out.
        hits = _wikisource({"action": "query", "list": "search", "srsearch": title, "srlimit": 6})
        names = [h["title"] for h in hits.get("query", {}).get("search", [])]
        names.sort(key=lambda n: "draft" in n.lower())
        texts = _page_texts(names)
        # A "versions" page by this poet lists the editions instead of holding the poem.
        editions = list(dict.fromkeys(
            link.strip() for name in names if not poem_lines(texts.get(name, "")) and by_poet(name, texts.get(name, ""))
            for link in re.findall(r"\[\[([^\]|#]+)", texts.get(name, ""))
            if _plain(title) in _plain(link) and link.strip() not in names))[:6]
        if editions:
            texts.update(_page_texts(editions))
            names += editions
        candidates = [n for n in names if by_poet(n, texts.get(n, "")) and "draft" not in n.lower()]
        for name in candidates:
            lines = poem_lines(texts.get(name, ""))
            if is_it(name, lines):
                log.info("poem for %r: %r by %s", request, name, poet)
                return title, recital(lines)
        # Text pulled in from scanned pages only shows up rendered.
        for name in [n for n in candidates if "<pages " in texts.get(n, "")][:2]:
            page = _wikisource({"action": "parse", "page": name, "prop": "text", "redirects": 1})
            lines = html_poem_lines(page.get("parse", {}).get("text", {}).get("*", ""))
            if is_it(name, lines):
                log.info("poem for %r: %r by %s (rendered)", request, name, poet)
                return title, recital(lines)
        log.info("no poem found for %r (looked for %r by %r in %s)", request, title, poet, names)
    except Exception as e:
        log.warning("poem lookup failed (%s)", e)
    return None


def _page_texts(names: list[str]) -> dict[str, str]:
    """{page: wikitext} for up to 50 Wikisource pages, in one request."""
    if not names:
        return {}
    pages = _wikisource({"action": "query", "prop": "revisions", "rvprop": "content", "rvslots": "main",
                         "titles": "|".join(names), "redirects": 1})
    query = pages.get("query", {})
    # Redirected or normalised titles map back to what was asked for.
    alias = {r["to"]: r["from"] for r in query.get("redirects", []) + query.get("normalized", [])}
    return {alias.get(p["title"], p["title"]): p["revisions"][0]["slots"]["main"]["*"]
            for p in query.get("pages", {}).values() if p.get("revisions")}


def recital(lines: list[str]) -> list[str]:
    """A poem's lines to say: whole stanzas up to MAX_POEM_LINES (at least the
    first), each ending in punctuation so the voice pauses at line ends."""
    kept, stanza = [], []
    for line in lines + [""]:
        if line:
            stanza.append(line)
        elif stanza:
            if kept and len(kept) + len(stanza) > MAX_POEM_LINES:
                break
            kept += stanza
            stanza = []
    kept = [line if line[-1] in ".,;:!?—" else line + "," for line in kept[:MAX_POEM_LINES * 2]]
    kept[-1] = kept[-1].rstrip(",;:—") + ("" if kept[-1][-1] in ".!?" else ".")
    return kept


# How the lead hands out the work, one at random each time: without it every
# handoff came out as "X, do this; Y, do that; I'll do the rest".
HANDOFF_TONES = ["a sports coach calling a play in the last ten seconds", "a heist leader assigning the crew",
                 "a tired parent handing out chores", "a mad scientist with minions",
                 "a TV chef running a dinner rush", "a ship's captain in a storm",
                 "a detective splitting up the leads", "a game show host", "a drill sergeant",
                 "a stage manager five minutes before curtain"]


def deep_handoff(client: cohere.ClientV2, request: str, lead: str, bio: str, helpers: list[str]) -> tuple[str, dict]:
    """The lead head's line handing out research jobs for `request`, and the
    jobs ({helper: job}). The small model just parroted the prompt's examples."""
    res = client.chat(model=DEEP_MODEL, messages=[{"role": "user", "content": DEEP_HANDOFF_PROMPT.format(
                          lead=lead, bio=bio, request=request, helpers=", ".join(helpers),
                          tone=random.choice(HANDOFF_TONES))}],
                      response_format={"type": "json_object"}, temperature=0.9,
                      thinking={"type": "enabled", "token_budget": 32}, max_tokens=300, request_options=NO_RETRY)
    out = json.loads("".join(c.text for c in res.message.content if c.type == "text"))
    tasks = {str(k): str(v) for k, v in (out.get("tasks") or {}).items()}
    return clean_for_speech(str(out.get("line") or "")).replace('"', ""), tasks


# A muttered line said over the one before: now and then at random, more
# often when it starts like a cut-in. (Asking the model to mark them had it
# say "Overlapping..." in the lines.)
CUT_IN = re.compile(r"^\W*(wait|no|nope|but|yeah,? but|actually|hold on|hang on|oh|ooh|hey|ah)\b", re.IGNORECASE)
OVER_CHANCE = 0.2
CUT_IN_OVER_CHANCE = 0.6


MUTTER_STYLE_PROMPT = """Here is a character's persona:
<persona>
{persona}
</persona>

From what the persona says about this person's personality and the way they talk (ignore that they're \
a robot head), describe how they'd sound muttering to themself over a puzzle, exaggerated a little for \
comedy, so their lines could never be mistaken for anyone else's. Their manner of speaking only: no \
topics, and nothing about their job, company, products, research, country, biography or other people.
Reply in the third person, under twenty words, and nothing else: three adjectives for how they talk, a \
semicolon, then their verbal habit."""


@functools.lru_cache(maxsize=32)
def mutter_style(client: cohere.ClientV2, persona: str) -> str:
    """How a head mutters while it works, from its persona: just its manner.
    The whole bio made every line drift into biography and company news."""
    for attempt in range(2):
        res = client.chat(model=DEEP_MODEL, messages=[{"role": "user", "content": MUTTER_STYLE_PROMPT.format(
                              persona=persona[:6000])}],
                          thinking={"type": "enabled", "token_budget": 32}, max_tokens=120, request_options=NO_RETRY)
        style = " ".join("".join(c.text for c in res.message.content if c.type == "text").split()).strip('"')
        # Now and then it hands back the format instead of filling it in.
        if style and "<" not in style and "adjective" not in style.lower():
            return style
    raise ValueError(f"no muttering style, just {style!r}")


def say_number(m: re.Match) -> str:
    """A long or overly precise number as people say it: 16,633,491,995 ->
    "about 16.6 billion", 23.11 -> "23.1"."""
    text = m.group(0)
    try:
        value = float(text.replace(",", ""))
    except ValueError:
        return text
    hedged = re.search(r"\b(about|roughly|around|nearly|almost|approximately|some|over|under)\s*$",
                       m.string[:m.start()], re.IGNORECASE)
    about = "" if hedged else "about "
    for size, word in ((1e12, "trillion"), (1e9, "billion"), (1e6, "million")):
        if value >= size:
            return f"{about}{value / size:.3g} {word}"
    if value >= 10000:
        return f"{about}{round(value, -3):,.0f}"
    if "." in text and len(text.split(".")[1]) > 1:
        return f"{value:.1f}"
    return text


LONG_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


# How the muttering treats code: only when some actually ran. Told about code
# runs regardless, they announced scripts that never ran ("Script came back,
# no paradox detected").
CODE_RAN = ("Where the reasoning ran code ([Ran run_python ...]), one of them says they're running it and then "
            "reacts to what came back (surprise, smugness, horror, whatever fits them) without saying the result. "
            "Never read code aloud. ")
NO_CODE = "Nobody ran any code: never mention running code, a script, a simulation or a calculator. "
SEARCHED = ("Where the reasoning searched the web ([Searched the web ...]), one of them says they're looking it "
            "up online and reacts to what turned up, without reading the result out. ")
NO_SEARCH = "Nobody searched the web: never claim to have looked anything up online. "


def deep_musings(client: cohere.ClientV2, request: str, lead: str, speakers: list[tuple[str, str]],
                 tasks: dict, thinking: str) -> list[tuple[str, str, bool]]:
    """The lead's `thinking` as everyone's muttering: [(speaker, line, said
    over the line before)], in order. `speakers` is [(name, mutter_style)],
    the lead among them: their bios made every line drift into biography
    and company news."""
    names = [n for n, _ in speakers]
    helpers = [n for n in names if n != lead]
    # Longer reasoning, more lines; past a point it's just a longer wait.
    n = max(5, min(8, len(thinking) // 450))
    res = client.chat(model=DEEP_MODEL, messages=[{"role": "user", "content": DEEP_MUSINGS_PROMPT.format(
                          lead=lead, request=request, helpers=", ".join(helpers), speakers=", ".join(names), n=n,
                          code=(CODE_RAN if "[Ran " in thinking else NO_CODE)
                          + (SEARCHED if "[Searched the web" in thinking else NO_SEARCH),
                          tasks="; ".join(f"{k}: {v}" for k, v in tasks.items()) or "whatever helps",
                          styles="\n".join(f"- {n}: {s}" for n, s in speakers),
                          thinking=thinking[-8000:])}],
                      response_format={"type": "json_object"},
                      thinking={"type": "enabled", "token_budget": 64}, max_tokens=1200,
                      request_options=NO_RETRY)
    lines = json.loads("".join(c.text for c in res.message.content if c.type == "text")).get("lines") or []
    out = []
    # It writes more than asked for; past `n` it's just a longer wait.
    for item in lines[:n]:
        if not isinstance(item, dict):
            continue
        who = next((n for n in names if n.lower() == str(item.get("head", "")).strip().lower()), None)
        line = LONG_NUMBER.sub(say_number, clean_for_speech(str(item.get("line") or "")).replace('"', "").strip())
        if who and line:
            over = bool(out) and out[-1][0] != who and random.random() < (
                CUT_IN_OVER_CHANCE if CUT_IN.match(line) else OVER_CHANCE)
            out.append((who, line[:1].upper() + line[1:], over))
    return out


def scene_prompt(scene: dict, me: str) -> str:
    """Added to a head's prompt while a scene is on."""
    role = scene["roles"].get(me, {})
    cast = "\n".join(f"- {n} plays {r['character']}: {r['who']}" for n, r in scene["roles"].items())
    beats = "\n".join(f"{i + 1}. {b['what']}" for i, b in enumerate(scene["beats"]))
    return f"""

You're acting in a scene right now: "{scene['title']}". {scene['setting']}
You ({me}) play {role.get('character', me)}: {role.get('who', '')}
Cast:
{cast}
Outline (for where the story is going; play only the beat in your private \
note, and don't jump ahead to later beats):
{beats}
How to act it:
- You're playing a fictional character: set your own life and company aside \
(keep only your voice and sense of humour).
- Write it like a line in a script: only what {role.get('character', me)} \
says out loud, to the other characters, in the story's style (Shakespearean \
for Shakespeare, and so on). No quotation marks, no narration or describing \
actions ("I snap, marching off"), and no character name in front.
- Keep it short and punchy: one or two sentences, under 25 words.
- Answer the last line directly, then push the beat forward: a demand, a \
threat, a joke, a confession, a question. Never repeat what someone just said.
- If someone in the audience speaks, react in character and weave it in."""


# Backchannel and room noise: a person saying only these isn't talking to the
# heads, so it gets no reply and doesn't interrupt them.
FILLER_WORDS = {
    "yeah", "yea", "yep", "yup", "yes", "no", "nope", "nah", "ok", "okay", "k", "kk", "mm", "mmm",
    "hmm", "hm", "mhm", "uh", "um", "uhh", "umm", "ah", "oh", "ooh", "huh", "right", "sure", "cool",
    "nice", "wow", "ha", "haha", "hah", "lol", "so", "and", "but", "well", "like", "the", "a", "it",
    "he", "she", "they", "keep", "go", "true", "totally", "alright", "anyway",
    # What other heads' eye blinks (two quick servo moves) transcribe as.
    "cook", "coop", "hee", "deep", "pooty", "p", "d", "doo", "coo",
}


def is_filler(text: str, names: Iterable[str] = ()) -> bool:
    """Only backchannel ("Mm-hmm", "Yeah", "Oh."): every word a filler word.
    Short lines used to count too, because other heads' servo blinks were
    transcribed as a few words ("Keep it cooking"), but the server now ignores
    the mics while servos move, and real replies ("Oh, I see.") were dropped."""
    lowered = text.lower()
    if any(name.lower() in lowered for name in names):
        return False
    words = re.findall(r"[a-z']+", lowered.replace("-", " "))
    return all(w in FILLER_WORDS for w in words)


# A script-style label at the start, like 'Ivy:' or '**Ivy (grinning):**'
# (checked against real names, so "Fun fact: ..." survives).
SPEAKER_PREFIX = re.compile(r"^[\W_]*([a-z][\w ]{0,30}?)\s*(\([^)]*\))?\s*:[*_\s]*", re.IGNORECASE)
# Stage directions: "(grinning)", "[laughs]", "*waves*".
STAGE_DIRECTION = re.compile(r"\([^)]*\)|\[[^\]]*\]|(?<!\*)\*[^*]{1,60}\*(?!\*)")


# An agreeable opener the heads were told not to use, at the very start of a line.
ECHO_OPENER = re.compile(
    r"^(sounds (good|great|like a plan)|nice( one)?|good call|great|okay|ok|yeah|yes|sure|totally|"
    r"absolutely|exactly|right|got it|love it|perfect|true|agreed|fair|cool)[,.!—–-]+\s+", re.IGNORECASE)


TITLES = {"the", "mr", "mrs", "ms", "dr", "sir", "lady", "lord", "captain", "king", "queen", "prince", "princess"}


def name_aliases(name: str) -> list[str]:
    """How a name might appear as a label: "Mara Vance" -> Mara Vance, Mara,
    Vance; "Dr. Nova" -> Dr. Nova, Nova; "The Nurse" -> The Nurse, Nurse."""
    words = [w for w in re.findall(r"[\w']+", name)]
    real = [w for w in words if w.lower() not in TITLES]
    return list(dict.fromkeys([name] + ([real[0], real[-1]] if real else [])))


# A short action lead-in ending in a speech verb and a colon, before the actual
# line: "With lantern trembling, whispers: ...", "Nurse, lantern low, warns: ...".
ACTION_LEAD_IN = re.compile(
    r"^[^:.!?\"“]{0,80}?\b(says|whispers|warns|cries|sighs|declares|replies|mutters|shouts|"
    r"pledges|growls|hisses|announces|murmurs|exclaims|snaps|sneers|laughs|adds|continues)\s*:\s*",
    re.IGNORECASE)


# Narrating its own gestures in the first person: "I grin and say the town
# was...", "I roll my eyes and demand we...", "I pull the key from my pocket."
FIRST_PERSON_ACTION = re.compile(
    r"^\W*I\s+(grin|smile|smirk|laugh|chuckle|sigh|shrug|nod|wink|frown|roll|stare|glance|"
    r"lean|pull|hold|raise|cross|tap|slam|point|gesture|clear my throat|step|wave|squint)\b",
    re.IGNORECASE)
SAY_VERB = re.compile(r"\band\s+(say|ask|add|reply|demand|insist|whisper|shout|tell \w+)s?\b(\s+that)?[,:]?\s*",
                      re.IGNORECASE)


def strip_first_person_action(piece: str) -> str:
    """'I grin and say the town was wild.' -> 'The town was wild.'; a sentence
    that's all gesture ('I pull the key from my pocket.') -> ''."""
    if not FIRST_PERSON_ACTION.match(piece):
        return piece
    say = SAY_VERB.search(piece)
    rest = piece[say.end():] if say else ""
    return rest[0].upper() + rest[1:] if len(rest.split()) >= 2 else ""


def _overlap(a: str, b: str) -> float:
    """Share of `a`'s words that are also in `b`."""
    words = a.split()
    return sum(w in set(b.split()) for w in words) / len(words) if words and b else 0.0


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _quoted_only(piece: str, state: dict) -> str:
    """The parts of `piece` inside quotation marks; `state` carries whether a
    quote is open from one piece to the next."""
    out = []
    for ch in piece:
        if ch in '"“”':
            state["inside"] = not state["inside"] if ch == '"' else ch == "“"
            if not state["inside"]:
                out.append(" ")
            continue
        if state["inside"]:
            out.append(ch)
    return re.sub(r"\s+", " ", "".join(out)).strip()


def clean_for_speech(text: str, speakers: set[str] = frozenset(), first: bool = False) -> str:
    """Only the words to say aloud: the TTS reads markdown and labels literally
    ("asterisk asterisk Ivy grinning"). `first`: this starts a line, so also
    drop an echoing opener like "Sounds good," if there's a point after it."""
    label = SPEAKER_PREFIX.match(text)
    if label and label.group(1).strip().lower() in speakers:
        text = text[label.end():]
    text = STAGE_DIRECTION.sub(" ", text)
    text = re.sub(r"[*_#`~]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    # A whole line wrapped in quotes is just the line.
    if len(text) > 1 and text[0] in "\"“" and text[-1] in "\"”" and text.count(text[0]) <= 2:
        text = text[1:-1].strip()
    opener = ECHO_OPENER.match(text) if first else None
    if opener and len(text[opener.end():].split()) >= 3:
        text = text[opener.end():]
        text = text[0].upper() + text[1:]
    return text


def _openrouter_round(model: str, messages: list[dict], budget: int, max_tokens: int, offer: dict,
                      on_thinking, calls: list[dict]) -> Iterator[str]:
    """One streamed request to an OpenRouter model, like Brain._cohere_round.
    Reasoning is off (or the least the model allows) for an everyday line, as
    with Cohere's small budget; a big budget lets it think."""
    key = os.getenv("OPENROUTER_API_KEY")
    if not key:
        raise ValueError(f"{model} needs OPENROUTER_API_KEY set on the server")
    for attempt in range(2):
        if budget > THINKING_BUDGET * 4:
            reasoning = {"max_tokens": budget}
        else:
            reasoning = {"effort": "minimal"} if model in _MUST_REASON else {"enabled": False}
        body = {"model": model, "messages": messages, "stream": True, "max_tokens": max_tokens,
                "reasoning": reasoning, **offer}
        with httpx.stream("POST", OPENROUTER_URL, json=body, timeout=15,
                          headers={"Authorization": f"Bearer {key}"}) as res:
            if res.status_code != 200:
                error = res.read().decode(errors="replace")[:300]
                if attempt == 0 and "mandatory" in error and model not in _MUST_REASON:
                    _MUST_REASON.add(model)
                    continue
                raise OpenRouterError(f"OpenRouter {model}: {res.status_code} {error}", res.status_code)
            by_index: dict[int, dict] = {}
            for line in res.iter_lines():
                if not line.startswith("data: ") or line == "data: [DONE]":
                    continue
                event = json.loads(line[6:])
                if "error" in event:
                    raise ValueError(f"OpenRouter {model}: {event['error'].get('message', event['error'])}")
                delta = (event.get("choices") or [{}])[0].get("delta") or {}
                if on_thinking and delta.get("reasoning"):
                    on_thinking(delta["reasoning"])
                if delta.get("content"):
                    yield delta["content"]
                for part in delta.get("tool_calls") or []:
                    call = by_index.get(part.get("index", 0))
                    if call is None:
                        call = by_index[part.get("index", 0)] = {"id": part.get("id") or f"call_{len(calls)}",
                                                                 "name": "", "args": ""}
                        calls.append(call)
                    fn = part.get("function") or {}
                    call["name"] += fn.get("name") or ""
                    call["args"] += fn.get("arguments") or ""
        return


class Brain:
    """One head's side of the conversation with the chat model (Command A+, or OpenRouter's). Others' lines come in
    as user messages prefixed with who said them; this head's own lines are the
    assistant messages. A reply is generated against the history plus any
    `pending` lines, and only remembered once it has actually been spoken, so
    an abandoned head start leaves no trace."""

    def __init__(self, client: cohere.ClientV2, prompt: Callable[[], str] = lambda: SYSTEM_PROMPT,
                 max_turns: int = 10, model: Callable[[], str] = lambda: "", view: Callable[[], str] = lambda: ""):
        self.client = client
        # Read on every request, so persona and model changes apply mid-conversation.
        self.prompt = prompt
        self.model = model  # the character's (MODELS); "" for CHAT_MODEL
        self.view = view    # the camera's latest frame (a data: URL), or ""
        self.history: list[dict] = []
        self.max_turns = max_turns
        self.lines = GLANCE_EVERY  # since the last glance: the first request with the camera on gets one

    @staticmethod
    def _add_heard(messages: list[dict], speaker: str | None, text: str):
        """speaker None: `text` is an instruction (e.g. a conversation topic)."""
        if speaker is None:
            line = text
        else:
            line = f'{"A person" if speaker == "Human" else speaker} said: "{text}"'
        if messages and messages[-1]["role"] == "user":
            messages[-1] = {**messages[-1], "content": messages[-1]["content"] + "\n" + line}
        else:
            messages.append({"role": "user", "content": line})

    def hear(self, speaker: str | None, text: str):
        """Someone else said `text`."""
        self._add_heard(self.history, speaker, text)
        self.lines += 1
        self._trim()

    def said(self, text: str):
        """This head said `text`."""
        if text:
            # An empty assistant message gets every later request rejected.
            self.history.append({"role": "assistant", "content": text})
            self.lines += 1
            self._trim()

    def forget(self):
        """Everything heard and said so far (Fresh start). The next request
        with the camera on gets a fresh glance."""
        self.history = []
        self.lines = GLANCE_EVERY

    def _trim(self):
        self.history = self.history[-self.max_turns * 2:]
        while self.history and self.history[0]["role"] == "assistant":
            self.history.pop(0)

    def _glance(self):
        """Every GLANCE_EVERY lines, the camera's frame into the history (kept
        beside the text, as "image", so the history stays plain strings), in
        place of the one before."""
        if self.lines < GLANCE_EVERY or not (image := self.view()):
            return
        self.lines = 0
        log.info("a look through the camera")
        self.history = [{k: v for k, v in m.items() if k != "image"} for m in self.history]
        if self.history and self.history[-1]["role"] == "user":
            last = self.history[-1]
            self.history[-1] = {**last, "content": last["content"] + "\n" + GLANCE_NOTE, "image": image}
        else:
            self.history.append({"role": "user", "content": GLANCE_NOTE, "image": image})

    def json_reply(self, note: str, max_tokens: int = 300, temperature: float | None = None) -> dict:
        """One JSON object from this head's model, in character: its persona and
        the conversation so far, then `note` (which asks for the JSON). Not
        streamed and not remembered; the caller speaks and remembers what to
        (interview mode's host: {"move", "next_speaker", "line"})."""
        model = self.model() or CHAT_MODEL
        client = self.client
        if "/" in model and has_cohere(client):
            key = os.getenv("OPENROUTER_API_KEY")
            if not key:
                raise ValueError(f"{model} needs OPENROUTER_API_KEY set on the server")
            client = OpenRouterClient(key)
        messages = [{k: v for k, v in m.items() if k != "image"} for m in self.history]
        self._add_heard(messages, None, note)
        messages = [{"role": "system", "content": self.prompt()}] + messages
        extra = {} if temperature is None else {"temperature": temperature}
        res = client.chat(model=model, messages=messages, max_tokens=max_tokens,
                          response_format={"type": "json_object"}, request_options=NO_RETRY, **extra)
        text = _json_only("".join(c.text for c in res.message.content if c.type == "text"))
        reply = json.loads(text)
        if not isinstance(reply, dict):
            raise ValueError(f"wanted a JSON object, got {text[:100]!r}")
        return reply

    def stream(self, pending: list[tuple[str | None, str]], model: str | None = None,
               budget: int = THINKING_BUDGET, max_tokens: int = 400,
               on_thinking: Callable[[str], None] | None = None, tools: dict | None = None) -> Iterator[str]:
        """The reply to the conversation so far, as it arrives; its thinking
        goes to `on_thinking`, if given. `tools` ({name: (definition, args ->
        result)}) may be called along the way, up to MAX_TOOL_ROUNDS times;
        each call and its result go to `on_thinking` too. `model`: the
        character's own unless given."""
        model = model or self.model() or CHAT_MODEL
        cohere_model = "/" not in model
        if cohere_model and not has_cohere(self.client):
            # No Cohere key: a Cohere model (the default, or the deep thinker)
            # is answered by OpenRouter's, one that can see when the camera's on.
            model, cohere_model = (OPENROUTER_VISION_MODEL if self.view() else OPENROUTER_MODEL), False
        sees = model in VISION_MODELS
        if sees and (pending or self.history and self.history[-1]["role"] == "user"):
            if any(who in ("Human", None) and LOOK_CALL.search(text) for who, text in pending):
                self.lines = GLANCE_EVERY
            self._glance()
        messages = [dict(m) for m in self.history]
        for speaker, text in pending:
            self._add_heard(messages, speaker, text)
        if not messages or messages[-1]["role"] != "user":
            return
        # The frame is sent only to a model that can see it.
        for m in messages:
            if (image := m.pop("image", None)) and sees:
                m["content"] = [{"type": "text", "text": m["content"]}, {"type": "image_url", "image_url": {"url": image}}]
        blind = BLIND_NOTE if not sees and self.view() else ""
        messages = [{"role": "system", "content": self.prompt() + blind}] + messages
        for round in range(MAX_TOOL_ROUNDS + 1):
            # The last round offers no tools, so it has to answer.
            offer = {"tools": [d for d, _ in tools.values()]} if tools and round < MAX_TOOL_ROUNDS else {}
            # Room for the longer personas' answers to finish their sentence,
            # and, with tools, for a script: cut off at 400 tokens, its
            # arguments came back as half a JSON string.
            tokens = max(max_tokens, TOOL_MAX_TOKENS) if offer else max_tokens
            calls, plan = [], []
            if cohere_model:
                yield from self._cohere_round(model, messages, budget, tokens, offer, on_thinking, calls, plan)
            else:
                yield from _openrouter_round(model, messages, budget, tokens, offer, on_thinking, calls)
            if not calls:
                return
            for call in calls:
                try:
                    call["parsed"] = json.loads(call["args"] or "{}")
                    call["bad"] = "" if isinstance(call["parsed"], dict) else \
                        "your call's arguments weren't a JSON object. Call it again with an object."
                except ValueError:
                    call["bad"] = "your call was cut off before it finished: too long. Make it much shorter."
                if call["bad"]:
                    # Cut off mid-arguments, or not an object. Sent back as it
                    # was, Cohere refused the whole request (400) and the head
                    # said nothing.
                    call["parsed"], call["args"] = None, "{}"
            tool_calls = [{"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["args"]}}
                          for c in calls]
            messages.append({"role": "assistant", "tool_plan": "".join(plan) or None, "tool_calls": tool_calls}
                            if cohere_model else {"role": "assistant", "content": "", "tool_calls": tool_calls})
            for call in calls:
                args = call["parsed"] or {}
                try:
                    if call["bad"]:
                        result = {"error": call["bad"]}
                    else:
                        result = tools[call["name"]][1](args) if call["name"] in tools else {"error": "no such tool"}
                except Exception as e:
                    result = {"error": str(e)}
                log.info("%s(%s) -> %s", call["name"], str(args)[:200].replace("\n", "; "), str(result)[:200])
                if on_thinking and call["name"] == "web_search":
                    found = (result.get("answer") or "; ".join(r["title"] for r in result.get("results", []))
                             or result.get("error") or "nothing")
                    on_thinking(f"\n[Searched the web for: {args.get('query', '')}\nFound: {found}]\n")
                elif on_thinking:
                    shown = "\n".join(f"{k}: {v}" for k, v in args.items())
                    out = result.get("stdout") or result.get("error") or result.get("stderr") or "(nothing)"
                    on_thinking(f"\n[Ran {call['name']}:\n{shown}\nIt gave: {out.strip()}]\n")
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": [
                    {"type": "document", "document": {"data": json.dumps(result)}}]} if cohere_model
                    else {"role": "tool", "tool_call_id": call["id"], "content": json.dumps(result)})

    def _cohere_round(self, model: str, messages: list[dict], budget: int, max_tokens: int, offer: dict,
                      on_thinking, calls: list[dict], plan: list[str]) -> Iterator[str]:
        """One request to Cohere: yields the text; tool calls go into `calls`."""
        events = self.client.chat_stream(model=model, messages=messages,
                                         thinking={"type": "enabled", "token_budget": budget},
                                         max_tokens=max_tokens, request_options=NO_RETRY, **offer)
        for event in events:
            if event.type == "content-delta":
                # Thinking deltas carry .thinking, not .text.
                content = event.delta.message.content
                if on_thinking and (thought := getattr(content, "thinking", None)):
                    on_thinking(thought)
                delta = getattr(content, "text", None)
                if delta:
                    yield delta
            elif event.type == "tool-plan-delta":
                plan.append(event.delta.message.tool_plan or "")
            elif event.type == "tool-call-start":
                call = event.delta.message.tool_calls
                calls.append({"id": call.id, "name": call.function.name, "args": call.function.arguments or ""})
            elif event.type == "tool-call-delta" and calls:
                calls[-1]["args"] += event.delta.message.tool_calls.function.arguments or ""

    def chunks(self, pending: list[tuple[str | None, str]], names: Iterable[str] = (),
               own: Iterable[str] = (), **stream) -> Iterator[str]:
        """The reply in speakable pieces: leaked reasoning, formatting, stage
        directions and a "Name:" label (for any of `names`, or this head's `own`
        names) cut out; if it's written as prose with quoted speech, just the
        speech; and if it starts by repeating the line it answers, generated
        again once. What's yielded is also what gets remembered, so bad
        formatting doesn't snowball. `stream` goes to stream() (model, budget...)."""
        speakers = {"human", "a person", *(a.lower() for n in names for a in name_aliases(n))}
        # This head's own name or character, used as a label: "Nurse, I shall...",
        # or with the surname from its persona: "Theo Turner: because the moon..."
        own_names = [a for n in own if n for a in name_aliases(n)]
        own_label = re.compile(r"^\W*(" + "|".join(re.escape(n) for n in own_names) +
                               r")(\s*[,:]|\s+[\w'-]+\s*:)\s+", re.IGNORECASE) if own_names else None
        own_narration = re.compile(r"^\W*(" + "|".join(re.escape(n) for n in own_names) + r")\s+[a-z]+s\b")\
            if own_names else None
        # Lines it mustn't parrot: what it's answering and everything said
        # since its own last line (people included).
        answering = " | ".join(_norm(t) for t in [*(t for s, t in pending if s), *self._recent_heard()])
        mine = _norm(next((m["content"] for m in reversed(self.history) if m["role"] == "assistant"), ""))
        for attempt in range(2):
            notes = pending if attempt == 0 else pending + [
                (None, "[Private note for your next line: don't repeat what was just said; "
                       "say something new of your own.]")]
            pieces = speakable_chunks(self.stream(notes, **stream))
            spoken = 0
            quotes = None  # None: not decided; else {"inside": bool} while keeping only quoted speech
            echoed = False
            for piece in pieces:
                if spoken == 0:
                    echo = SAID_ECHO.match(piece)
                    while echo and echo.group(1).strip().lower() in speakers:
                        piece = piece[echo.end():]
                        echo = SAID_ECHO.match(piece)
                    if not piece.strip():
                        continue
                    if REASONING_START.match(piece):
                        # Leaked reasoning; the real answer comes last.
                        rest = " ".join([piece, *pieces])
                        log.warning("answer started with reasoning (%d words), keeping the last sentence",
                                    len(rest.split()))
                        yield split_sentences(rest)[-1]
                        return
                if quotes is None and spoken == 0:
                    # Prose like '"Fine," I snap, marching off.': keep only the speech.
                    # (Only when it opens with a quote; "accidentally" mid-line is
                    # just emphasis.)
                    quotes = {"inside": False} if re.match(r'\s*["“]', piece) else False
                if not quotes and re.search(r'[—–:,-]\s*["“][^"”]*\w+\W+\w+\W+\w+\W+\w+', piece):
                    # Speech in quotes after some narration ('Silvereye pulls a pistol—
                    # "Drop the map..."'): from here on, just the speech. Needs the
                    # dash, colon or comma, so a quoted title ('I co-wrote "Attention
                    # Is All You Need" at Google') isn't taken for speech.
                    quotes = {"inside": False}
                if quotes:
                    piece = _quoted_only(piece, quotes)
                    if not piece:
                        continue
                if own_narration and own_narration.match(piece):
                    # Describing themselves in the third person: "Silvereye sneers, ..."
                    log.info("dropping narration %r", piece[:60])
                    continue
                stripped = strip_first_person_action(piece)
                if stripped != piece:
                    log.info("dropping gesture %r", piece[:len(piece) - len(stripped)][:60])
                    piece = stripped
                    if not piece:
                        continue
                if spoken == 0:
                    piece = clean_for_speech(piece, speakers, first=True)
                    label = own_label.match(piece) if own_label else None
                    if label and len(piece[label.end():].split()) >= 2:
                        piece = piece[label.end():]
                    # A stage direction before the speech: "With lantern trembling, whispers: ..."
                    lead_in = ACTION_LEAD_IN.match(piece)
                    if lead_in and len(piece[lead_in.end():].split()) >= 2:
                        piece = piece[lead_in.end():]
                    if piece:
                        piece = piece[0].upper() + piece[1:]
                    norm = _norm(piece)
                    if attempt == 0 and len(norm) >= 15 and (
                            (answering and norm[:60] in answering) or _overlap(norm, mine) >= 0.55):
                        log.warning("reply repeated an earlier line (%r); trying again", piece[:60])
                        echoed = True
                        break
                else:
                    piece = clean_for_speech(piece)
                if not piece:
                    continue
                if REASONING_ANYWHERE.search(piece):
                    if spoken:
                        log.warning("reasoning leaked mid-answer; stopping there")
                        return
                    rest = [p for p in split_sentences(" ".join([piece, *pieces]))
                            if not REASONING_ANYWHERE.search(p) and not REASONING_START.match(p)]
                    log.warning("answer was mostly reasoning; keeping %r", rest[-1] if rest else "")
                    if rest:
                        yield clean_for_speech(rest[-1], speakers, first=True)
                    return
                spoken += len(piece.split())
                yield piece
            if not echoed:
                return

    def _recent_heard(self) -> list[str]:
        """What others have said since this head last spoke."""
        if not self.history or self.history[-1]["role"] != "user":
            return []
        return [ln.split(" said: ", 1)[1] for ln in self.history[-1]["content"].splitlines() if " said: " in ln]


# The head's speaker is tiny: below ~200Hz it can't move air, and feeding it bass
# just turns into mud and distortion.
_LOW_CUT = butter(2, 200, "highpass", fs=TTS_RATE, output="sos")
# Consonants live up here; lifting them makes speech clearer on a small speaker.
_PRESENCE = butter(2, 2500, "highpass", fs=TTS_RATE, output="sos")
_PRESENCE_GAIN = 0.6     # ~+4dB above 2.5kHz
_TARGET_RMS = 0.2        # ~-14dBFS before the limiter: loud for a small speaker


def for_small_speaker(audio: np.ndarray, gain_db: float = 0.0) -> np.ndarray:
    """Cut the bass, lift the presence range, then turn it up through a soft
    limiter so it's loud without hard clipping."""
    x = sosfilt(_LOW_CUT, audio)
    x = x + _PRESENCE_GAIN * sosfilt(_PRESENCE, x)
    rms = float(np.sqrt(np.mean(x ** 2)))
    if rms > 0:
        x = x * (_TARGET_RMS / rms) * 10 ** (gain_db / 20)
    return np.tanh(x)


# Clean edges. Each sentence is its own clip, played back to back, so any clip
# that starts or ends away from zero clicks at the join, and so does a hard cut
# between the model's chunks. These are short enough not to soften a "t" or "p".
_JOIN_MS = 10       # crossfade between the model's chunks of one sentence
_FADE_IN_MS = 6     # into the first word
_FADE_OUT_MS = 25   # out of the last word; tails ring a little after the filters
_EDGE_GATE = 0.01   # under 1% of the peak (-40dB) the start is just noise
_EDGE_KEEP_MS = 30  # of quiet kept before the first word
_TAIL_PAD_MS = _FADE_OUT_MS  # silence added after the last word, for the fade-out


def _ramp(n: int) -> np.ndarray:
    """0 -> 1 over n samples on a raised cosine: no corner at either end."""
    return 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, n))


def _join(chunks: list[np.ndarray], rate: int) -> np.ndarray:
    """The chunks as one clip, overlapped with a short crossfade at each seam."""
    out = chunks[0]
    for nxt in chunks[1:]:
        n = min(int(rate * _JOIN_MS / 1000), len(out), len(nxt))
        if n < 2:
            out = np.concatenate([out, nxt])
            continue
        r = _ramp(n)
        out = np.concatenate([out[:-n], out[-n:] * r[::-1] + nxt[:n] * r, nxt[n:]])
    return out


def _trim_edges(audio: np.ndarray, rate: int) -> np.ndarray:
    """Cut dead air before the first word, keeping a little so a soft start
    ("h", "f") isn't clipped, then add a little silence after the last word.
    The end is never trimmed: words that trail off quietly (an "s", a breathy
    vowel) fall under the gate and would be cut. The added silence lets the
    fade-out run over nothing instead of over speech."""
    loud = np.flatnonzero(np.abs(audio) > _EDGE_GATE * max(1e-9, np.abs(audio).max()))
    if len(loud):
        audio = audio[max(0, loud[0] - int(rate * _EDGE_KEEP_MS / 1000)):]
    return np.concatenate([audio, np.zeros(int(rate * _TAIL_PAD_MS / 1000))])


def _fade_edges(audio: np.ndarray, rate: int) -> np.ndarray:
    """Start and end the clip at exactly zero."""
    audio = audio.copy()
    n_in = min(int(rate * _FADE_IN_MS / 1000), len(audio) // 2)
    n_out = min(int(rate * _FADE_OUT_MS / 1000), len(audio) // 2)
    if n_in > 1:
        audio[:n_in] *= _ramp(n_in)
    if n_out > 1:
        audio[-n_out:] *= _ramp(n_out)[::-1]
    audio[0] = audio[-1] = 0.0
    return audio


def to_pcm(chunks: list[np.ndarray], rate: int, gain_db: float) -> bytes:
    """The model's float audio -> 16-bit mono PCM at TTS_RATE, voiced for the head."""
    chunks = [np.asarray(c, dtype=np.float64).ravel() for c in chunks if np.size(c)]
    if not chunks:
        return b""
    audio = _join(chunks, rate)
    if rate != TTS_RATE:
        g = np.gcd(rate, TTS_RATE)
        audio = resample_poly(audio, TTS_RATE // g, rate // g)
    audio = audio - np.mean(audio)
    audio = _trim_edges(audio, TTS_RATE)
    # Fade before the filters too: a step at the start makes the high-pass ring.
    audio = _fade_edges(audio, TTS_RATE)
    audio = for_small_speaker(audio, gain_db)
    audio = _fade_edges(audio, TTS_RATE)
    return (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()


def default_tts() -> str:
    return "mlx" if APPLE_SILICON else "torch"


def load_voice(backend: str | None = None):
    """The TTS for this machine: "mlx" (Apple silicon) or "torch" (CUDA)."""
    backend = backend or default_tts()
    return MLXVoice() if backend == "mlx" else TorchVoice()


class MLXVoice:
    """OmniVoice TTS, shared by all heads; each call says which voice to use.
    Without a reference clip it invents a voice; a fixed seed keeps that voice
    the same from reply to reply."""

    def __init__(self, seed: int = 7):
        import mlx.core as mx
        from mlx_audio.tts.utils import load_model

        log.info("loading OmniVoice (%s)...", TTS_MODEL)
        mx.set_cache_limit(MLX_CACHE_LIMIT)
        self.mx = mx
        self.model = load_model(TTS_MODEL)
        self.seed = seed
        # Shared with local STT: MLX isn't thread-safe.
        self.lock = MLX_LOCK
        # The first generation compiles the model (~1s extra); pay it now, not
        # on the first reply.
        self.speak("Hello.")

    def speak(self, text: str, steps: int = 16, ref_audio: str | None = None,
              ref_text: str | None = None, gain_db: float = 0.0, duration: float | None = None,
              instruct: str | None = None, seed: int | None = None) -> bytes:
        """16-bit mono PCM at TTS_RATE; `duration` (s) stretches it to that length.
        Without a clip, `instruct` designs the voice ("female, elderly"), and
        `seed` picks a different one of the voices that fit."""
        kwargs = dict(text=text, language="english", num_steps=steps, guidance_scale=2.0)
        if ref_audio:
            kwargs["ref_audio"] = ref_audio
            kwargs["ref_text"] = ref_text or ""
        elif instruct:
            kwargs["instruct"] = instruct
        with self.lock:
            self.mx.random.seed(self.seed if seed is None else seed)
            chunks = [np.asarray(r.audio) for r in self.model.generate(**kwargs)]
            self.mx.clear_cache()
        if duration and chunks:
            # mlx-audio has no duration option: stretch to fit instead.
            import librosa
            audio = np.concatenate(chunks).astype(np.float32)
            chunks = [librosa.effects.time_stretch(audio, rate=len(audio) / (duration * TTS_RATE))]
        return to_pcm(chunks, TTS_RATE, gain_db)


class TorchVoice:
    """The same, with the original PyTorch OmniVoice (pip package `omnivoice`),
    for an NVIDIA GPU. Also runs on Apple's MPS (how it was tested on a Mac) or,
    very slowly, on the CPU.

    How the MLX call maps onto omnivoice 0.2.1's OmniVoice.generate():
    - num_steps -> num_step (singular here), guidance_scale unchanged.
    - language "english" -> "en" (it takes a code or a name).
    - ref_audio/ref_text -> a voice_clone_prompt, encoded once per clip and
      cached, instead of re-encoding the clip on every sentence. An empty
      ref_text is passed as "" on purpose: None would make it download Whisper
      to transcribe the clip.
    - mlx-audio cuts reference clips to 10s; this only trims clips over 20s,
      and only when there's no ref_text. Our clips are ~5s, so it doesn't matter.
    - mlx-audio returns the raw decoded audio. omnivoice by default removes long
      silences and adds 0.1s of padding and fades at each end; that's turned
      off below, as it would put extra gaps between the sentences of a reply.
    - mx.random.seed -> torch.manual_seed (seeds the GPU too). The same seed
      gives the same invented voice from reply to reply, but not the same voice
      as the MLX model invents: the two use different random generators.
    """

    def __init__(self, seed: int = 7):
        import torch
        from omnivoice import OmniVoice

        if torch.cuda.is_available():
            # bf16 halves memory and is fast on RTX 30-series (Ampere) and later.
            device, dtype = "cuda:0", torch.bfloat16
            where = torch.cuda.get_device_name(0)
        elif torch.backends.mps.is_available():
            device, dtype, where = "mps", torch.float16, "Apple MPS"
        else:
            device, dtype, where = "cpu", torch.float32, "CPU"
            log.warning("no CUDA GPU found: OmniVoice on the CPU will be very slow")
        log.info("loading OmniVoice (%s, PyTorch on %s)...", TORCH_TTS_MODEL, where)
        self.torch = torch
        self.device = device
        self.model = OmniVoice.from_pretrained(TORCH_TTS_MODEL, device_map=device, dtype=dtype)
        # 24kHz today, like TTS_RATE; resampled in to_pcm() if that ever changes.
        self.rate = self.model.sampling_rate
        self.seed = seed
        # One generation at a time: the model is shared by every head and the
        # config page, and the global seed has to apply to the call it was set for.
        self.lock = threading.Lock()
        self.prompts: dict[tuple, object] = {}
        # The first generation sets up CUDA kernels; pay for it now, not on the
        # first reply.
        self.speak("Hello.")

    def _prompt(self, ref_audio: str, ref_text: str):
        """The voice clip, encoded for the model; encoded again if the clip changes."""
        key = (ref_audio, os.path.getmtime(ref_audio), ref_text)
        if key not in self.prompts:
            with self.torch.inference_mode():
                self.prompts[key] = self.model.create_voice_clone_prompt(
                    ref_audio=ref_audio, ref_text=ref_text)
        return self.prompts[key]

    def _clear_cache(self):
        """Like MLX, PyTorch keeps freed GPU memory cached, and every sentence is
        a different size; hand it back after each use."""
        if self.device.startswith("cuda"):
            self.torch.cuda.empty_cache()
        elif self.device == "mps":
            self.torch.mps.empty_cache()

    def speak(self, text: str, steps: int = 16, ref_audio: str | None = None,
              ref_text: str | None = None, gain_db: float = 0.0, duration: float | None = None,
              instruct: str | None = None, seed: int | None = None) -> bytes:
        """16-bit mono PCM at TTS_RATE; `duration` (s) has it said in that long.
        `instruct` and `seed` as for MLXVoice.speak."""
        kwargs = dict(text=text, language="en", num_step=steps, guidance_scale=2.0,
                      postprocess_output=False, pad_duration=0.0, fade_duration=0.0)
        if duration:
            kwargs["duration"] = duration
        with self.lock:
            if ref_audio:
                kwargs["voice_clone_prompt"] = self._prompt(ref_audio, ref_text or "")
            elif instruct:
                kwargs["instruct"] = instruct
            self.torch.manual_seed(self.seed if seed is None else seed)
            chunks = [np.asarray(a, dtype=np.float32) for a in self.model.generate(**kwargs)]
            self._clear_cache()
        return to_pcm(chunks, self.rate, gain_db)
