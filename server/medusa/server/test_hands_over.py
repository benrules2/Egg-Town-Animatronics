import unittest

from pipeline import is_hosting


class HostingTests(unittest.TestCase):
    def test_a_head_asked_to_host_or_question_the_others(self):
        for text in ["Theo Turner, can you ask some questions to your guests?",
                     "Theo, interview your guests.",
                     "Theo Turner, you've got a show to run.",
                     "Theo, ask them what they've been up to.",
                     "Theo, ask each other a couple of things.",
                     "Mr Pumpkin, you're the host tonight."]:
            self.assertTrue(is_hosting(text), text)

    def test_the_person_asking_or_a_plain_question(self):
        for text in ["Can I ask you some questions?",
                     "Let me interview you, Theo.",
                     "We want to ask you about the show.",
                     "Who is with you?",
                     "Theo Turner, are you there?",
                     "What questions do you get asked most?",
                     "Can you guys sing a new theme song?"]:
            self.assertFalse(is_hosting(text), text)


if __name__ == "__main__":
    unittest.main()
