"""--ai with only an OpenRouter key: no Cohere client, Cohere model names
answered by OpenRouter's, and the same reply shape the helpers expect."""
import json
import os
import unittest
from unittest.mock import patch

import cohere

import pipeline


class Response:
    def __init__(self, status=200, data=None, text=""):
        self.status_code = status
        self._data = data or {}
        self.text = text or json.dumps(self._data)

    def json(self):
        return self._data


def reply(text):
    return Response(data={"choices": [{"message": {"content": text}}]})


class MakeClient(unittest.TestCase):
    def test_cohere_when_its_key_is_set(self):
        with patch.dict(os.environ, {"COHERE_API_KEY": "c", "OPENROUTER_API_KEY": "o"}):
            self.assertIsInstance(pipeline.make_client(), cohere.ClientV2)

    def test_openrouter_without_a_cohere_key(self):
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "o"}, clear=True):
            client = pipeline.make_client()
        self.assertIsInstance(client, pipeline.OpenRouterClient)
        self.assertFalse(pipeline.has_cohere(client))

    def test_neither_key_stops_with_a_clear_message(self):
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(SystemExit) as stop:
            pipeline.make_client()
        self.assertIn("OPENROUTER_API_KEY", str(stop.exception))


class OpenRouterChat(unittest.TestCase):
    def setUp(self):
        self.client = pipeline.OpenRouterClient("o")
        self.sent = []

    def post(self, *responses):
        queue = list(responses)

        def fake(url, json, timeout, headers):
            self.sent.append(json)
            return queue.pop(0)
        return patch.object(pipeline.httpx, "post", fake)

    def text(self, res):
        return "".join(c.text for c in res.message.content if c.type == "text")

    def test_cohere_model_goes_to_the_openrouter_default(self):
        with self.post(reply("yes")):
            res = self.client.chat(model=pipeline.CHAT_MODEL, messages=[{"role": "user", "content": "hi"}],
                                   thinking={"type": "enabled", "token_budget": 16}, max_tokens=50,
                                   request_options=pipeline.NO_RETRY)
        self.assertEqual(self.text(res), "yes")
        self.assertEqual(self.sent[0]["model"], pipeline.OPENROUTER_MODEL)
        self.assertEqual(self.sent[0]["reasoning"], {"enabled": False})
        self.assertNotIn("request_options", self.sent[0])

    def test_a_picture_goes_to_the_vision_model(self):
        content = [{"type": "text", "text": "what is it"}, {"type": "image_url", "image_url": {"url": "data:x"}}]
        with self.post(reply("a cat")):
            self.client.chat(model=pipeline.CHAT_MODEL, messages=[{"role": "user", "content": content}])
        self.assertEqual(self.sent[0]["model"], pipeline.OPENROUTER_VISION_MODEL)

    def test_openrouter_model_names_pass_through(self):
        with self.post(reply("ok")):
            self.client.chat(model="deepseek/deepseek-v4.1-flash", messages=[{"role": "user", "content": "hi"}])
        self.assertEqual(self.sent[0]["model"], "deepseek/deepseek-v4.1-flash")

    def test_json_is_unwrapped_from_a_code_fence(self):
        with self.post(reply('Here you go:\n```json\n{"lines": ["a", "b"]}\n```')):
            res = self.client.chat(model=pipeline.CHAT_MODEL, messages=[{"role": "user", "content": "hi"}],
                                   response_format={"type": "json_object"})
        self.assertEqual(json.loads(self.text(res)), {"lines": ["a", "b"]})
        self.assertEqual(self.sent[0]["response_format"], {"type": "json_object"})

    def test_big_budget_thinks_for_real(self):
        with self.post(reply("deep")):
            self.client.chat(model=pipeline.CHAT_MODEL, messages=[{"role": "user", "content": "hi"}],
                             thinking={"type": "enabled", "token_budget": 1500})
        self.assertEqual(self.sent[0]["reasoning"], {"max_tokens": 1500})

    def test_model_that_must_reason_gets_minimal_effort(self):
        model = "z-ai/test-must-reason"
        with self.post(Response(400, text="reasoning is mandatory for this model"), reply("fine")):
            res = self.client.chat(model=model, messages=[{"role": "user", "content": "hi"}])
        self.assertEqual(self.text(res), "fine")
        self.assertEqual(self.sent[1]["reasoning"], {"effort": "minimal"})
        pipeline._MUST_REASON.discard(model)

    def test_errors_are_raised(self):
        with self.post(Response(500, text="boom")), self.assertRaises(ValueError):
            self.client.chat(model=pipeline.CHAT_MODEL, messages=[{"role": "user", "content": "hi"}])


class ModelChoices(unittest.TestCase):
    def tearDown(self):
        pipeline.USING_COHERE = True

    def test_with_cohere_everything_is_offered(self):
        pipeline.USING_COHERE = True
        self.assertEqual(pipeline.model_choices(), pipeline.MODELS)

    def test_without_cohere_no_cohere_models_are_offered(self):
        pipeline.USING_COHERE = False
        choices = pipeline.model_choices()
        self.assertEqual(choices[0][0], "")
        self.assertIn("OpenRouter, default", choices[0][1])
        self.assertTrue(all("/" in m for m, _ in choices[1:]))
        self.assertNotIn("Cohere", " ".join(label for _, label in choices))
        self.assertNotIn(pipeline.OPENROUTER_MODEL, [m for m, _ in choices])

    def test_make_client_records_which(self):
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "o"}, clear=True):
            pipeline.make_client()
        self.assertFalse(pipeline.USING_COHERE)


class RateLimits(unittest.TestCase):
    def test_openrouter_429_counts_as_a_rate_limit(self):
        client = pipeline.OpenRouterClient("o")
        with patch.object(pipeline.httpx, "post", lambda *a, **k: Response(429, text="rate limited")):
            with self.assertRaises(pipeline.OpenRouterError) as err:
                client.chat(model=pipeline.CHAT_MODEL, messages=[{"role": "user", "content": "hi"}])
        self.assertTrue(pipeline.is_rate_limit(err.exception))


class BrainWithoutCohere(unittest.TestCase):
    def test_default_model_is_answered_by_openrouter(self):
        used = []

        def fake_round(model, messages, budget, max_tokens, offer, on_thinking, calls):
            used.append(model)
            yield "Hello there."
        brain = pipeline.Brain(pipeline.OpenRouterClient("o"))
        with patch.object(pipeline, "_openrouter_round", fake_round):
            said = "".join(brain.stream([("Human", "hi")]))
        self.assertEqual(said, "Hello there.")
        self.assertEqual(used, [pipeline.OPENROUTER_MODEL])

    def test_camera_on_uses_the_vision_model(self):
        used = []

        def fake_round(model, messages, budget, max_tokens, offer, on_thinking, calls):
            used.append(model)
            yield "I see you."
        brain = pipeline.Brain(pipeline.OpenRouterClient("o"), view=lambda: "data:image/jpeg;base64,xx")
        with patch.object(pipeline, "_openrouter_round", fake_round):
            "".join(brain.stream([("Human", "what do you see")]))
        self.assertEqual(used, [pipeline.OPENROUTER_VISION_MODEL])


if __name__ == "__main__":
    unittest.main()
