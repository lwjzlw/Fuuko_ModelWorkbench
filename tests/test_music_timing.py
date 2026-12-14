import copy
from pathlib import Path
import tempfile
import unittest

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import music_compose
import music_theory
from music_timing import Timeline
from tests.test_music_compose import smf


def passage():
    return {
        "version": 1, "title": "Meter and tempo test", "bpm": 120, "meter": [4, 4],
        "sections": [
            {"name": "Start", "chords": [[{"beat": 0, "chord": "Dm7"}, {"beat": 2, "chord": "G7"}]],
             "parts": {"bass": "sustain", "piano": "pad"}},
            {"name": "Insert", "chords": ["G7"], "parts": {"piano": "pad"}},
            {"name": "Answer", "chords": ["C", "F"], "parts": {"piano": "pad"}}],
        "meter_changes": [{"bar": 2, "meter": [2, 4]}, {"bar": 3, "meter": [6, 8]},
                          {"bar": 4, "meter": [3, 4]}],
        "tempo_changes": [{"bar": 1, "beat": 2, "bpm": 112},
                          {"bar": 3, "beat": 0, "bpm": 72, "transition": "linear"},
                          {"bar": 4, "beat": 1, "bpm": 100}],
        "notes": {"flute": [{"bar": 2, "beat": 1, "length": 2, "pitch": "E5"}]},
        "controllers": {"piano": {"cc64": [{"bar": 1, "beat": 0, "value": 127},
                                           {"bar": 1, "beat": 2, "value": 0},
                                           {"bar": 3, "beat": 0, "value": 100}]},
                        "flute": {"cc1": [{"bar": 2, "beat": 1, "value": 20},
                                          {"bar": 3, "beat": 0, "value": 80}]}}}


class MusicTimeTests(unittest.TestCase):
    def test_final_ritardando_can_end_exactly_at_score_end(self):
        score = passage()
        score["tempo_changes"] = [{"bar":1,"beat":0,"bpm":120},
                                  {"bar":4,"beat":0,"bpm":120},
                                  {"bar":4,"beat":3,"bpm":66,"transition":"linear"}]
        grid = Timeline.from_score(score)
        self.assertEqual(grid.tempos[grid.total_ticks], round(60e6 / 66))
        self.assertGreater(grid.seconds_at(grid.total_ticks) - grid.seconds_at(grid.bar_ticks[-2]), 1.5)

    def test_pedal_changes_are_between_note_off_and_retrigger_in_both_formats(self):
        import music_reaper
        score = {"version": 1, "title": "Pedal", "meter":[4,4], "bpm":96,
                 "sections":[{"name":"A","chords":["N.C."]}],
                 "notes":{"piano":[{"bar":1,"beat":t,"length":1,"pitch":64} for t in (0,1)]},
                 "controllers":{"piano":{"cc64":[{"bar":1,"beat":0,"value":0},{"bar":1,"beat":1,"value":127}]}}}
        controllers = {}
        summary, tracks, markers, total = music_compose._compile(score, controllers=controllers)
        lines = music_reaper._item("piano",tracks["piano"],total,480,2.5,(4,4),96,controllers["piano"])
        rpp = []
        tick = 0
        for line in lines:
            if line.startswith("        E "):
                _,delta,status,key,value = line.split()
                tick += int(delta)
                rpp.append((tick,int(status,16),bytes((int(key,16),int(value,16)))))
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp) / "events.mid"
            file.write_bytes(music_compose._midi(summary, tracks, markers, total, controllers))
            _, (_, midi) = smf(file)
        expected = [(480,0x80,bytes((64,0))),(480,0xb0,bytes((64,127))),(480,0x90,bytes((64,76)))]
        self.assertEqual([row for row in midi if row[0] == 480], expected)
        self.assertEqual([row for row in rpp if row[0] == 480], expected)
        self.assertIn((total,0xb0,bytes((64,0))), rpp)

    def test_independent_smf_decode_and_sound_in_each_harmonic_window(self):
        score = passage()
        grid = Timeline.from_score(score)
        self.assertEqual(grid.bar_ticks, [0, 1920, 2880, 4320, 5760])
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "test"
            manifest = music_compose.build(score, out, reaper=False)
            ppq, (conductor, *instruments) = smf(out / "song.mid")
        signatures = [(t, data[:2]) for t, kind, data in conductor if kind == 88]
        self.assertEqual(signatures, [(0,b"\x04\x02"), (1920,b"\x02\x02"), (2880,b"\x06\x03"), (4320,b"\x03\x02")])
        tempos = [(t, int.from_bytes(data, "big")) for t, kind, data in conductor if kind == 81]
        self.assertEqual([t for t, _ in tempos], [0, *range(960, 2881, 60), 4800])
        self.assertEqual(tempos[2][1], round(60_000_000 / 110.75))
        sec = sum((end - start) * us for (start, us), (end, _) in zip(tempos, tempos[1:] + [(5760,0)])) / (1e6 * ppq)
        self.assertAlmostEqual(sec, manifest["duration_seconds"], places=6)
        self.assertIn((2880, 6, b"Answer"), conductor)
        notes = {rows[0][2].decode(): rows for rows in instruments}
        self.assertEqual([(t, payload[1]) for t, status, payload in notes["piano"] if status == 0xb0],
                         [(0,127), (960,0), (2880,100), (5760,0)])
        flute = notes["flute"]
        self.assertIn((2400, 0x93, bytes([76,76])), flute)
        self.assertIn((3360, 0x83, bytes([76,0])), flute)
        self.assertIn((2400, 0xb3, bytes((1,20))), flute)
        report = music_theory._evidence(score, 1, 1)
        chords = report["bars"][0]["chord_segments"]
        self.assertEqual([(ch["beat"], ch["score_symbol"], ch["additional_pitches"]) for ch in chords],
                         [(0, "Dm7", []), (2, "G7", [])])

    def test_invalid_duplicate_or_out_of_bar_events_are_reported_at_source(self):
        score = passage()
        invalid = [
            ("tempo_changes", [{"bar": 2, "beat": 2, "bpm": 92}], "beat"),
            ("meter_changes", [{"bar": 2, "meter": [2, 4]}]*2, "bar"),
            ("controllers", {"piano": {"cc9": []}}, "cc64"),
            ("expression_cc", {"flute": [{"bar": 2, "beat": 1, "value": 20}]}, "also specified"),
        ]
        for key, value, error in invalid:
            sample = copy.deepcopy(score)
            if key == "expression_cc":
                sample["controllers"]["flute"]["cc11"] = value["flute"]
            sample[key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, error):
                music_compose.validate(sample)
        score["sections"][0]["chords"][0][0]["beat"] = 1
        with self.assertRaisesRegex(ValueError, "first chord starts at zero"):
            music_compose.validate(score)
