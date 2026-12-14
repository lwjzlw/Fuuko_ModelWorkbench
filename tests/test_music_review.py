import copy
import json
import unittest

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import music_review


def note(bar, beat, pitch, length, velocity=70):
    return {"bar": bar, "beat": beat, "pitch": pitch,
            "length": length, "velocity": velocity}


class ArrangementReviewTests(unittest.TestCase):
    def test_four_held_voices_at_a_page_boundary_use_the_full_overlap_for_the_threshold(self):
        roles = {"piano":60, "guitar":64, "strings":67, "flute":69}
        score = {"version":1, "title":"Held", "bpm":100, "meter":[4,4],
                 "sections":[{"name":n, "chords":["N.C."]} for n in ("A","B")],
                 "notes":{r:[note(1, 3.875, p, .25)] for r,p in roles.items()}}
        def report(page):
            return [c for c in music_review.review(score,start_section=page,limit=1)["arrangement_cues"]
                    if c["kind"] == "shared_register"]
        for page, beat in ((1, 3.875), (2, 0)):
            cue, = report(page)
            self.assertEqual((cue["bar"], cue["beat"], cue["duration_qn"]), (page, beat, .125))
        for notes in score["notes"].values():
            notes[0]["length"] = .125
        self.assertFalse(report(1))
        for notes in score["notes"].values():
            notes[0].update(beat=2, length=6)
        self.assertEqual([report(page)[0]["duration_qn"] for page in (1,2)], [2,4])

    def test_modulation_and_pedal_are_located_including_release_after_key_up(self):
        score = {"version":1, "title":"Release", "bpm":100, "meter":[4,4],
                 "sections":[{"name":n, "chords":["N.C."]} for n in ("A","B")],
                 "notes":{"piano":[note(1,0,60,1)], "strings":[note(1,0,64,4)]},
                 "controllers":{"strings":{"cc1":[{"bar":1,"beat":0,"value":40},
                                                  {"bar":1,"beat":3,"value":90}]},
                                "piano":{"cc64":[{"bar":1,"beat":0,"value":127},
                                                 {"bar":2,"beat":0,"value":0}]}}}
        first = music_review.review(score,limit=1)["listen_at"][0]["cue"]
        self.assertIn("CC1 经过 40–90", first)
        self.assertIn("CC64 第 1 小节拍位 0 踩下", first)
        second = music_review.review(score,start_section=2)["listen_at"]
        self.assertTrue(any("CC64 第 2 小节拍位 0 释放" in row["cue"] for row in second))
        score["controllers"]["piano"]["cc64"].pop()
        self.assertTrue(any("曲末释放" in row["cue"] for row in music_review.review(score)["listen_at"]))

    def test_sustained_note_retrigger_and_rest_are_distinct_in_compound_meter(self):
        score = {"version": 1, "title": "呼吸", "bpm": 80, "meter": [6, 8],
                 "sections": [{"name": label, "chords": ["N.C."]} for label in ("问", "答", "留白")],
                 "notes": {
                     "flute": [note(1, 2, 72, 2, 90)],
                     "piano": [note(1, 2, 64, 1, 70), note(2, 0, 64, 1, 82)],
                     "bass": [note(1, 0, 48, 2), note(2, .5, 50, 1)],
                     "guitar": [note(1, 1, 65, 1)],
                     "strings": [note(2, 0, 67, 1)]}}
        source = copy.deepcopy(score)
        result = music_review.review(score)
        parts = result["boundaries"][0]["parts"]
        self.assertEqual(parts["flute"]["held"], {"count": 1, "pitches": [72]})
        self.assertNotIn("shared_edge_pitches", parts["flute"])
        self.assertEqual(parts["piano"]["shared_edge_pitches"]["pitches"], [64])
        self.assertNotIn("held", parts["piano"])
        self.assertEqual((parts["bass"]["rest_before_qn"], parts["bass"]["rest_after_qn"]), (1, .5))
        self.assertEqual(parts["guitar"]["status"], "exits")
        self.assertEqual(parts["strings"]["status"], "enters")
        sounding = result["sections"][1]
        self.assertEqual(sounding["parts"]["flute"], {"attacks": 0, "velocity": None, "pitch_range": [72, 72]})
        self.assertEqual(sounding["attacks_per_bar"], 3)
        self.assertEqual(sounding["velocity"], {"min": 70, "median": 70, "max": 82})
        self.assertTrue(any(cue["bars"] == [1, 2] for cue in result["listen_at"]))
        self.assertEqual(result["sections"][2]["parts"], {})
        self.assertEqual(score, source)

    def test_page_two_includes_its_incoming_boundary_and_remains_bounded(self):
        score = {"version": 1, "title": "十段", "bpm": 80, "meter": [4, 4],
                 "sections": [{"name": str(i), "chords": ["Fmaj7"], "parts": {"strings": "pad"}}
                              for i in range(10)]}
        first = music_review.review(score)
        self.assertEqual(first["next_section"], 9)
        second = music_review.review(score, start_section=9)
        self.assertEqual(second["boundaries"][0]["bars"], [8, 9])
        self.assertEqual(second["sections"][0]["parts"]["strings"]["attacks"], 4)
        self.assertIsNone(second["next_section"])
        for kwargs in ({"start_section": 11}, {"limit": 9}, {"limit": True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                music_review.review(score, **kwargs)
        # Dense chords should not flood MW with the full MIDI event stream.
        score["sections"] = [{"name": "稠密和弦", "chords": ["N.C."]} for _ in range(8)]
        score["notes"] = {role: [note(bar, 0, pitch, 4) for bar in range(1, 9) for pitch in range(128)]
                          for role in ("piano", "strings", "guitar", "flute", "bass", "percussion")}
        dense = music_review.review(score)
        edge = dense["boundaries"][0]["parts"]["piano"]["shared_edge_pitches"]
        self.assertEqual((edge["count"], len(edge["pitches"])), (128, 8))
        self.assertLess(len(json.dumps(dense, ensure_ascii=False)), 60_000)

    def test_a_phrase_peak_is_located_by_bar_with_rest_before_it(self):
        score = {"version": 1, "title": "拱形", "bpm": 100, "meter": [4, 4],
                 "sections": [{"name": "乐句", "chords": ["N.C."] * 4}],
                 "notes": {"piano": [note(2, 1, 60, 1, 65), note(3, 2, 65, 1, 90),
                                     note(4, 0, 60, 1, 58)]}}
        contour = music_review.review(score)["sections"][0]["bar_velocity"]
        self.assertEqual(contour, {"first": {"bar": 2, "median": 65},
                                   "peak": {"bar": 3, "median": 90},
                                   "last": {"bar": 4, "median": 58}})

    def test_compiled_controller_state_and_sustains_across_four_sections(self):
        from music_controllers import compile_cc
        score = {"version": 1, "title": "长音", "bpm": 100, "meter": [4, 4],
                 "sections": [{"name": str(i), "chords": ["N.C."]} for i in range(4)],
                 "notes": {"strings": [note(1, 0, 60, 16)]},
                 "expression_cc": {"strings": [{"bar": 2, "beat": 2, "value": 40},
                                               {"bar": 3, "beat": 0, "value": 100},
                                               {"bar": 3, "beat": 2, "value": 50}]}}
        result = music_review.review(score)
        states = [row["expression_cc"]["strings"] for row in result["sections"]]
        self.assertEqual(states[0], dict(start=None, end=None, min=None, max=None))
        emitted = compile_cc(score, 4, 480)["strings"]
        self.assertEqual(states[1]["start"], None)
        self.assertEqual(states[1]["end"], [value for tick, value in emitted if tick < 3840][-1])
        self.assertEqual(states[1]["min"], 40)
        self.assertEqual(states[2], dict(start=100, end=50, min=50, max=100))
        self.assertEqual(states[3], dict(start=50, end=50, min=50, max=50))
        self.assertEqual(result["sections"][2]["parts"]["strings"]["attacks"], 0)
        self.assertTrue(all(b["parts"]["strings"].get("held") for b in result["boundaries"]))
        self.assertTrue(any("CC11" in c["cue"] for c in result["listen_at"]))
