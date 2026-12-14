"""Round-trip musical expression through the two independent output formats."""
import tempfile
import unittest
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import music_compose
import music_reaper
from tests.test_music_compose import smf


class ExpressionControllersTest(unittest.TestCase):
    def test_cc_values_and_order_match_for_a_held_note(self):
        score = {"version": 1, "bpm": 120, "meter": [6, 8], "title": "Held note",
                 "sections": [{"name": "A", "chords": ["N.C.", "N.C."]}],
                 "notes": {"strings": [{"bar": 1, "beat": 0, "length": 4, "pitch": 64}]},
                 "expression_cc": {"strings": [{"bar": 1, "beat": 0, "value": 32},
                                               {"bar": 2, "beat": 0, "value": 96},
                                               {"bar": 2, "beat": 1, "value": 60}]}}
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "out"
            music_compose.build(score, dest, reaper=False)
            ppq, (_, strings) = smf(dest / "song.mid")
        cc = [(tick, payload[1]) for tick, status, payload in strings if status == 0xb2 and payload[0] == 11]
        self.assertEqual(cc[0], (0, 32))
        self.assertEqual(cc[-1][1], 60)
        self.assertEqual(max(value for _,value in cc), 96)
        values = [v for tick,v in cc if tick <= 3*ppq]
        self.assertEqual(values, list(range(32,97)))
        self.assertLess(next(i for i,e in enumerate(strings) if e[1] == 0xb2),
                        next(i for i,e in enumerate(strings) if e[1] == 0x92))
        _, tracks, _, total = music_compose._compile(score)
        item = music_reaper._item("strings", tracks["strings"], total, ppq, 3, (6,8), 120, cc)
        tick = 0
        decoded = []
        for line in item:
            if line.startswith("        E "):
                _, delta, status, key, val = line.split()
                tick += int(delta)
                if (status, key) == ("b0", "0b"):
                    decoded.append((tick, int(val,16)))
        self.assertEqual(cc, decoded)

    def test_missing_track_or_ambiguous_control_points_are_rejected(self):
        score = music_compose.example()
        point = {"bar": 1, "beat": 0, "value": 60}
        for lane in ({"drums":[point]}, {"piano":[point,point]}, {"flute":[dict(point,value=128)]}):
            score["expression_cc"] = lane
            with self.subTest(lane=lane), self.assertRaises(ValueError):
                music_compose.validate(score)
