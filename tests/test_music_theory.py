import unittest
from unittest.mock import patch

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import music_theory


def passage():
    return {
        'version': 1, 'title': '理论核对', 'bpm': 96, 'meter': [3, 4],
        'sections': [{'name': 'A', 'chords': ['C', 'Dm', 'G/B', 'C', 'N.C.'],
                      'parts': {'strings': 'pad', 'bass': 'sustain', 'drums': 'backbeat'}}],
        'notes': {'flute': [{'bar': 4, 'beat': 2, 'length': 2, 'pitch': 'F#5'}]},
    }


class MusicTheoryTests(unittest.TestCase):
    def test_compiled_events_preserve_sustains_and_exclude_unpitched_roles(self):
        evidence = music_theory._evidence(passage(), 3, 3)
        self.assertEqual(evidence['excluded_roles'], ['drums'])
        slash, tonic, nc = evidence['bars']
        self.assertEqual(slash['lowest_at_first_sound_midi'] % 12, 11)
        self.assertEqual(slash['additional_pitches'], [])
        self.assertEqual(tonic['additional_pitches'], ['F#'])
        self.assertEqual(nc['sounding_pitch_classes'], ['F#'])
        self.assertIsNone(nc['missing_declared_pitches'])
        self.assertEqual(nc['longest_sonority']['duration_quarters'], 1)
        with self.assertRaisesRegex(ValueError, 'start_bar'):
            music_theory._evidence(passage(), 6, 1)

    def test_real_pinned_music21_if_installed(self):
        try:
            music_theory._interpreter()
        except ValueError as error:
            self.skipTest(str(error))
        report = music_theory.analyze(passage(), limit=2)
        self.assertEqual(report['music21_version'], music_theory.MUSIC21_VERSION)
        self.assertEqual(report['next_bar'], 3)
        self.assertEqual(report['key_candidates'][0]['tonic'], 'C')
        self.assertEqual(report['key_candidates'][0]['mode'], 'major')
        self.assertEqual(report['bars'][0]['longest_sonority']['name'], 'C-major triad')
        score = passage()
        score['sections'][0]['parts'] = {'drums': 'backbeat'}
        score.pop('notes')
        drums = music_theory.analyze(score)
        self.assertEqual(drums['key_candidates'], [])
        self.assertTrue(all(row['longest_sonority'] is None for row in drums['bars']))

    def test_unavailable_override_reports_remedy(self):
        with patch.dict('os.environ', {music_theory.ENV_PYTHON: 'relative-python'}):
            with self.assertRaisesRegex(ValueError, '绝对路径'):
                music_theory.analyze(passage())

    def test_octave_doublings_and_dense_harmony_fit_the_mw_page(self):
        import json
        try:
            music_theory._interpreter()
        except ValueError as error:
            self.skipTest(str(error))
        score = passage()
        changes = [{"beat": beat/16, "chord": "Cmaj9"} for beat in range(64)]
        score.update(meter=[4, 4], sections=[{"name": "One", "chords": [changes]*2}],
                     notes={"piano": [{"bar": 1, "beat": 0, "length": 8, "pitch": p} for p in range(128)]})
        report = music_theory.analyze(score)
        self.assertLess(len(json.dumps(report, ensure_ascii=False)), 60000)
        self.assertEqual(report["next_bar"], 2)
        chord = report["bars"][0]["longest_sonority"]
        self.assertEqual((chord["midi_count"], chord["midi_range"]), (128, [0, 127]))
        self.assertEqual(len(chord["lowest_midi_per_pitch_class"]), 12)
        self.assertEqual(len(report["bars"][0]["chord_segments"]), 64)
        # music21 treats plain integers 0–11 as pitch classes in octave 4.
        # Here MIDI 1 is the actual bass below MIDI 12.
        score["notes"]["piano"] = [n for n in score["notes"]["piano"] if n["pitch"] in (1, 12, 17, 20)]
        low = music_theory.analyze(score, limit=1)["bars"][0]
        self.assertEqual(low["lowest_at_first_sound_midi"], 1)
        self.assertTrue(low["longest_sonority"]["name"].endswith("above C#"))
