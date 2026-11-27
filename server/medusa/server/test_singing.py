import unittest

import pipeline
import singing


class ChordTuneTests(unittest.TestCase):
    """A looked-up song's tune: made over its chords, in its key."""

    def tune(self, key=(7, False)):  # G major
        tune = singing.Tune(seed=3, key=key)
        tune.place(55.5)  # a speaking voice around G3
        return tune

    def test_tonic_is_in_the_songs_key_near_the_voice(self):
        tune = self.tune()
        self.assertEqual(tune.tonic % 12, 7)
        self.assertLessEqual(abs(tune.tonic - (round(55.5) - 4)), 6)

    def test_beats_land_on_the_chord_and_lines_settle(self):
        tune = self.tune()
        g, c, em = (7, False), (0, False), (4, True)
        for chords in ([g, c], [em], [c, g, em]):
            notes = tune.notes(9, chords)
            for i, note in enumerate(notes):
                root, minor = chords[min(i * len(chords) // 9, len(chords) - 1)]
                tones = {root, (root + (3 if minor else 4)) % 12, (root + 7) % 12}
                if i == 8:
                    self.assertIn(note % 12, {root, (root + (3 if minor else 4)) % 12})
                elif i % 2 == 0:
                    self.assertIn(note % 12, tones)
                else:
                    self.assertIn(note % 12, {(7 + s) % 12 for s in singing.MAJOR})

    def test_same_chords_same_tune(self):
        tune = self.tune()
        first = tune.notes(7, [(7, False), (2, False)])
        tune.notes(7, [(0, False)])
        self.assertEqual(tune.notes(7, [(7, False), (2, False)]), first)


class ChordSymbolTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(pipeline.parse_chord("F#m7"), (6, True))
        self.assertEqual(pipeline.parse_chord("Bb"), (10, False))
        self.assertEqual(pipeline.parse_chord("Cmaj7"), (0, False))
        self.assertEqual(pipeline.parse_chord("Dsus4"), (2, False))
        self.assertEqual(pipeline.parse_chord("Ebmin"), (3, True))
        self.assertIsNone(pipeline.parse_chord("N.C."))


if __name__ == "__main__":
    unittest.main()
