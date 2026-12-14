import copy
import unittest

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import music_compose
import music_review


def sheet(chords, parts=None, notes=None, meter=(4, 4)):
    return {"version": 1, "title": "乐句", "meter": list(meter), "bpm": 96,
            "sections": [{"name": "场景", "chords": chords, "parts": parts or {}}], "notes": notes or {}}


def note(bar, beat, length, pitch, velocity=70):
    return {"bar": bar, "beat": beat, "length": length, "pitch": pitch, "velocity": velocity}


class GrooveTests(unittest.TestCase):
    def test_strokes_and_waltz_take_distinct_roles_and_chords(self):
        score = sheet(["C", "F"], {"guitar": "strum", "piano": "waltz", "drums": "soft_pop"}, meter=(3, 4))
        tracks = music_compose._compile(score)[1]
        self.assertEqual([n[2] for n in tracks["guitar"][:6]], [48, 52, 55, 55, 52, 48])
        self.assertEqual([n[0] for n in tracks["guitar"][:3]], [0, 12, 24])
        self.assertEqual(tracks["piano"][0][2], 36)
        self.assertEqual({pitch for on, off, pitch, vel in tracks["piano"] if on == 480}, {52, 55})
        self.assertTrue({n[2] for n in tracks["drums"]} <= music_compose.MT)

    def test_offbeat_respects_harmony_and_groove_leaves_written_timing_intact(self):
        chords = [[{"beat": 0, "chord": "C"}, {"beat": 1.5, "chord": "G"}], "F"]
        score = sheet(chords, {"piano": "flow"}, {"piano": [note(1, .5, .25, 90)]})
        score["sections"][0]["groove"] = {"piano": {"swing": 2 / 3}}
        straight = music_compose._compile(score)[1]["piano"]
        self.assertIn((240, 360, 90, 70), straight)
        self.assertIn(320, [n[0] for n in straight])
        self.assertTrue(all(off <= 720 for on, off, _, _ in straight if on < 720))
        score["sections"][0]["groove"]["piano"].update(seed=64, timing_ticks=8, velocity=4)
        humanized = music_compose._compile(score)[1]
        self.assertEqual(humanized, music_compose._compile(copy.deepcopy(score))[1])
        self.assertNotEqual(humanized["piano"], straight)
        self.assertTrue(all(on < off for on, off, _, _ in humanized["piano"]))
        score["sections"][0]["groove"]["piano"]["seed"] += 1
        self.assertNotEqual(humanized, music_compose._compile(score)[1])

    def test_offbeat_chord_moves_keep_pulse_and_do_not_interrupt_drums(self):
        score = sheet(["C"], {"piano": "pulse", "bass": "pulse", "drums": "backbeat"})
        for drum_pattern in ("backbeat", "soft_pop"):
            score["sections"][0]["parts"]["drums"] = drum_pattern
            score["sections"][0]["groove"] = {"drums": {"seed": 7, "timing_ticks": 4, "velocity": 2}}
            score["sections"][0]["chords"] = ["C"]
            straight_drums = music_compose._compile(score)[1]["drums"]
            score["sections"][0]["chords"] = [[{"beat": 0, "chord": "C"}, {"beat": 1.125, "chord": "G"}]]
            tracks = music_compose._compile(score)[1]
            self.assertEqual(tracks["drums"], straight_drums)
            self.assertEqual(sorted({n[0] for n in tracks["piano"]}), [0, 480, 540, 960, 1440])
            self.assertEqual([n[0] for n in tracks["bass"]], [0, 540, 960])
            self.assertEqual([n[0] for n in music_compose._compile(score, legacy_patterns=True)[1]["bass"]],
                             [0, 540, 1500])
            score["sections"][0]["chords"][0].append({"beat": 2.5, "chord": "N.C."})
            rested = music_compose._compile(score)[1]["drums"]
            self.assertTrue(rested)
            self.assertLessEqual(max(off for _, off, _, _ in rested), 1200)

    def test_waltz_uses_the_written_bass_in_an_inversion(self):
        score = sheet(["G", "C/E"], {"piano": "waltz"}, meter=(3, 4))
        score["sections"][0]["expression"] = {"piano": {"voice_leading": "nearest"}}
        result = music_compose._compile(score)[1]["piano"]
        self.assertEqual([n[2] for n in result if n[0] == 1440], [40])

    def test_crowding_survives_entering_and_exiting_roles_and_locator_is_editable(self):
        roles = ("guitar", "piano", "strings", "bass")
        onset = 1 / music_compose.PPQ
        score = sheet(["N.C."], notes={role: [note(1, onset, .5, 60 + i)] for i, role in enumerate(roles)})
        score["notes"]["flute"] = [note(1, i/8 + onset, .0625, 69) for i in range(4)]
        cue = next(c for c in music_review.review(score)["arrangement_cues"] if c["kind"] == "shared_register")
        self.assertEqual((cue["beat"], cue["duration_qn"], set(cue["roles"])), (onset, .5, {*roles, "flute"}))
        score["notes"]["bass"][0]["beat"] = cue["beat"]
        self.assertTrue(music_compose.validate(score)["ok"])

    def test_same_note_repair_requires_explicit_role_and_can_preserve_attack(self):
        score = sheet(["C"], {"piano": "pad"}, {"piano": [note(1, 1, .5, 48)]})
        with self.assertRaisesRegex(ValueError, "overlap"):
            music_compose.validate(score)
        score["retrigger_gap"] = ["piano"]
        notes = music_compose._compile(score)[1]["piano"]
        self.assertEqual([(on, off) for on, off, pitch, _ in notes if pitch == 48], [(0, 479), (480, 720)])
        score["notes"]["piano"][0]["beat"] = 0
        with self.assertRaisesRegex(ValueError, "two ticks"):
            music_compose.validate(score)

    def test_review_finds_real_overlaps_and_deliberately_uniform_line(self):
        score = sheet(["N.C."] * 4, notes={
            "piano": [note(1, 0, .5, 60)],
            "guitar": [note(1, .25, .5, 61)],
            "strings": [note(1, .25, .25, 68)],
            "bass": [note(1, .25, .25, 48)],
            "flute": [note(1, 0, 12, 79)],
            "percussion": [note(1, 0, 1, 60)],
        })
        score["notes"]["piano"] += [note(2 + i // 8, (i % 8) / 2, .25, 76) for i in range(9)]
        cues = {row["kind"]: row for row in music_review.review(score)["arrangement_cues"]}
        self.assertEqual(cues["close_interval"]["midi"], [60, 61])
        self.assertEqual((cues["close_interval"]["beat"], cues["close_interval"]["duration_qn"]), (.25, .25))
        self.assertEqual(len(cues["shared_register"]["roles"]), 4)
        self.assertEqual(cues["even_attacks"]["bar"], 2)
        self.assertEqual(cues["flute_breath"]["duration_qn"], 12)
        score["notes"]["guitar"][0]["beat"] = .5
        kinds = {row["kind"] for row in music_review.review(score)["arrangement_cues"]}
        self.assertNotIn("close_interval", kinds)
        self.assertNotIn("shared_register", kinds)

    def test_changed_meter_places_review_and_pedal_at_the_same_boundary(self):
        score = sheet(["C", "Dm"], {"piano": "waltz"})
        score["sections"].append({"name": "回答", "chords": ["F", "G"], "parts": {"piano": "flow"}})
        score["meter_changes"] = [{"bar": 2, "meter": [2, 4]}, {"bar": 3, "meter": [6, 8]}]
        score["controllers"] = {"piano": {"cc64": [{"bar": 2, "beat": 1.5, "value": 127},
                                                   {"bar": 3, "beat": .5, "value": 0}]}}
        result = music_review.review(score, start_section=2)
        section = result["sections"][0]
        self.assertEqual(section["bars"], [3, 4])
        self.assertEqual(result["boundaries"][0]["bars"], [2, 3])
        self.assertEqual(section["controllers"]["piano"]["cc64"], dict(start=127, end=0, min=0, max=127))
        self.assertNotIn("expression_cc", section)
