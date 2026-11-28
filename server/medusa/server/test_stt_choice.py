"""Speech-to-text: a default that works on every machine, and local Whisper."""
import sys
import types
import unittest
from unittest.mock import patch

import numpy as np

import pipeline


class DefaultStt(unittest.TestCase):
    def test_mac_is_parakeet_with_or_without_cohere(self):
        self.assertEqual(pipeline.default_stt(True, True), "local")
        self.assertEqual(pipeline.default_stt(True, False), "local")

    def test_elsewhere_cohere_key_means_transcribe(self):
        self.assertEqual(pipeline.default_stt(False, True), "cohere")

    def test_elsewhere_no_cohere_key_means_local_whisper(self):
        self.assertEqual(pipeline.default_stt(False, False), "whisper")


def fake_whisper(cuda_devices=0, cuda_fails=False):
    """Stand-ins for ctranslate2 and faster_whisper; records what was built and heard."""
    built, heard = [], []

    class Segment:
        def __init__(self, text):
            self.text = text

    class WhisperModel:
        def __init__(self, name, device, compute_type):
            if device == "cuda" and cuda_fails:
                raise RuntimeError("libcudnn not found")
            built.append((name, device, compute_type))

        def transcribe(self, audio, **kw):
            heard.append((audio, kw))
            return iter([Segment(" hello"), Segment(" there ")]), None

    modules = {"ctranslate2": types.SimpleNamespace(get_cuda_device_count=lambda: cuda_devices),
               "faster_whisper": types.SimpleNamespace(WhisperModel=WhisperModel)}
    return patch.dict(sys.modules, modules), built, heard


class Whisper(unittest.TestCase):
    def test_gpu_gets_turbo_in_float16(self):
        mods, built, heard = fake_whisper(cuda_devices=1)
        with mods:
            t = pipeline.WhisperTranscriber()
        self.assertEqual(built, [(pipeline.WHISPER_GPU_MODEL, "cuda", "float16")])
        self.assertEqual(t.raw(b"\0\0" * 16000, 16000), "hello there")
        self.assertEqual(heard[-1][1]["language"], "en")
        self.assertFalse(heard[-1][1]["condition_on_previous_text"])

    def test_no_gpu_uses_the_cpu_model(self):
        mods, built, _ = fake_whisper(cuda_devices=0)
        with mods:
            pipeline.WhisperTranscriber()
        self.assertEqual(built, [(pipeline.WHISPER_CPU_MODEL, "cpu", "int8")])

    def test_broken_cuda_falls_back_to_cpu(self):
        mods, built, _ = fake_whisper(cuda_devices=1, cuda_fails=True)
        with mods:
            pipeline.WhisperTranscriber()
        self.assertEqual(built, [(pipeline.WHISPER_CPU_MODEL, "cpu", "int8")])

    def test_audio_is_resampled_to_16k_float(self):
        mods, _, heard = fake_whisper()
        with mods:
            t = pipeline.WhisperTranscriber()
            t.raw((np.ones(24000, "<i2") * 1000).tobytes(), 24000)
        audio = heard[-1][0]
        self.assertEqual(audio.dtype, np.float32)
        self.assertEqual(len(audio), 16000)

    def test_missing_package_says_how_to_install(self):
        with patch.dict(sys.modules, {"faster_whisper": None}), self.assertRaises(SystemExit) as stop:
            pipeline.WhisperTranscriber()
        self.assertIn("faster-whisper", str(stop.exception))

    def test_noise_is_dropped_before_whisper(self):
        mods, _, heard = fake_whisper()
        with mods:
            t = pipeline.WhisperTranscriber()
            n = len(heard)
            with patch.object(pipeline, "has_voice", lambda pcm, rate: False):
                self.assertEqual(t(b"\0\0" * 16000, 16000), "")
        self.assertEqual(len(heard), n)


if __name__ == "__main__":
    unittest.main()
