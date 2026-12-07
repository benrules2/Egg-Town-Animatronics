"""Another assistant in the room (Settings "yield_to"): the heads keep out of
what's said to it and of its answer. Lines from a real session with an Echo."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import room
from pipeline import wake_word
from room import Room


class WakeWordTests(unittest.TestCase):
    def test_for_the_assistant(self):
        for text in ["Alexa, tell me a story.", "Alexa, Volume 8", "Alexa, play Bohemian Rhapsody.",
                     "Hey Alexa, what time is it?", "alexa what's the weather",
                     "I wonder if they need different power supplies. Alexa, can you sing happy birthday?"]:
            self.assertEqual(wake_word(text, "Alexa"), "Alexa", text)
        self.assertEqual(wake_word("Echo, are you there?", "Alexa, Echo"), "Echo")

    def test_not_for_it(self):
        for text in ["Okay, I'm prompting you guys not to respond when I say Alexa.",
                     "Why don't you try talking to Alexa?", "Alexander, your turn.", "What's the weather?"]:
            self.assertIsNone(wake_word(text, "Alexa"), text)
        self.assertIsNone(wake_word("Alexa, tell me a story.", ""))


class YieldingTests(unittest.TestCase):
    def make_room(self, yield_to="Alexa"):
        r = Room.__new__(Room)
        r.heads = {}
        r.assistant_until = 0.0
        r.ai = SimpleNamespace(settings=SimpleNamespace(values={"yield_to": yield_to}), wake_word=wake_word)
        r.named = lambda text: ["ben"] if "ben" in text.lower() else []
        return r

    def test_wake_then_its_answer(self):
        r = self.make_room()
        with patch.object(room.time, "monotonic", return_value=100.0):
            self.assertTrue(r.yielding("Alexa, tell me a story."))
        # Its answer, in pieces, each keeping the heads quiet a little longer.
        for t, piece in [(103.0, "Once upon a time, a carpenter"), (106.5, "tape measure in disbelief."),
                         (110.0, "Tape measure and a note that read, measure twice, cut once.")]:
            with patch.object(room.time, "monotonic", return_value=t):
                self.assertTrue(r.yielding(piece), piece)
        # Well after it's done, the heads are back.
        with patch.object(room.time, "monotonic", return_value=115.0):
            self.assertFalse(r.yielding("So what did you think of that?"))

    def test_naming_a_head_cuts_through(self):
        r = self.make_room()
        with patch.object(room.time, "monotonic", return_value=100.0):
            r.yielding("Alexa, tell me a joke.")
        with patch.object(room.time, "monotonic", return_value=102.0):
            self.assertFalse(r.yielding("Ben, what did you think of that?"))

    def test_off(self):
        r = self.make_room(yield_to="")
        self.assertFalse(r.yielding("Alexa, tell me a story."))


if __name__ == "__main__":
    unittest.main()
