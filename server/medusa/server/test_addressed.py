import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import pipeline
from room import Room

NAMES = ["Theo", "Marco", "Mr Pumpkin", "Warty Pumpkin"]


class AlwaysForTheHeadsTests(unittest.TestCase):
    """Saying "robot" or a head's name always counts as talking to the heads,
    whatever the model would have said (heard at the table, Oct 31)."""

    def test_robot_words_skip_the_model(self):
        client = Mock()
        for text in ["So, daddy robot?", "Robots, are you there?", "Hey robot", "Is he eating it, the bot?",
                     "Can you say hi, Theo Bot?", "There, Theobot.", "Can the robotic one hear me?"]:
            self.assertTrue(pipeline.addressed(client, text, NAMES, ["Theo: Hi."]), text)
        client.chat.assert_not_called()

    def test_names_are_heard(self):
        room = Room.__new__(Room)
        room.heads = {n: SimpleNamespace(n=n) for n in NAMES}
        room.name = lambda h: h.n
        for text in ["Mr. Pumpkin, who can you see?", "Warty Pumpkin, say hi", "Hello, Bowser Theo.",
                     "Okay Marco.", "MARCO!", "Theo Robot has died.", "There, Theobot."]:
            self.assertTrue(room.named(text), text)


    def test_short_lines_answered_while_the_heads_talk(self):
        room = Room.__new__(Room)
        head = SimpleNamespace(last_spoke=time.monotonic() - 5)
        room.heads = {"theo": head}
        self.assertTrue(room.answers_head("No, it's not sheet music."))
        self.assertFalse(room.answers_head("So, in order to complete this step, you need to find these "
                                           "pieces first. What does it say underneath there? One."))
        head.last_spoke -= 120
        self.assertFalse(room.answers_head("No, it's not sheet music."))


if __name__ == "__main__":
    unittest.main()
