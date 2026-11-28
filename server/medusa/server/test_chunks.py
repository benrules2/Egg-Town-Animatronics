"""Brain.chunks cleanup on lines a chat model actually produced (dry runs, 2026-10-29)."""

import unittest
from unittest import mock

import pipeline


def said(reply: str, own: str, names=("Theo", "Priya", "Mr. Pumpkin")) -> str:
    brain = pipeline.Brain(client=None)
    brain.hear("Human", "Why does the moon follow our car?")
    with mock.patch.object(brain, "stream", return_value=iter([reply])):
        return " ".join(brain.chunks([], names, [own]))


class ChunksTests(unittest.TestCase):
    def test_label_with_surname_is_dropped(self):
        self.assertEqual(said("Theo Turner: because the moon is very far away.", "Theo"),
                         "Because the moon is very far away.")

    def test_planned_line_is_not_spoken(self):
        leaked = ("To push back on Theo's claim, maybe point out that dogs can be alert. Keep it short, "
                  "one or two sentences, start with Ahoy. Let's craft: Ahoy, a dog guards the treasure!")
        out = said(leaked, "Priya")
        self.assertNotIn("maybe point out", out)
        self.assertNotIn("Keep it short", out)
        self.assertNotIn("craft", out)


if __name__ == "__main__":
    unittest.main()
