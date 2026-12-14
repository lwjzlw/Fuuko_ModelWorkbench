import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import music_compose as music
from tests.test_music_compose import smf


def fixture(sections, notes=None):
    return {"version":1, "title":"Phrase test", "bpm":96, "meter":[4,4],
            "sections":sections, "notes":notes or {}}


class ExpressionTest(unittest.TestCase):
    def test_reviewed_legacy_midi_is_byte_identical(self):
        payload = music._midi(*music._compile(music.example()))
        self.assertEqual(hashlib.sha256(payload).hexdigest(),
                         "e2ef8e557903edf56c35d572e7f03400d13d47c250f713510445f4d15390cfa8")

    def test_envelopes_follow_absolute_attack_time_and_preserve_other_tracks(self):
        score = fixture([{"name":"before","chords":["N.C."]},
                         {"name":"phrase","chords":["C"],"parts":{"piano":"pulse","bass":"sustain"},
                          "expression":{"flute":{"velocity_curve":[[0,-16],[2,16],[3,0]]},
                                        "piano":{"velocity_curve":[[1,-8],[2,12]]}}}],
                        {"flute":[{"bar":2,"beat":beat,"pitch":72,"length":0.25,"velocity":base}
                                  for beat,base in [(0,8),(1,70),(2,125),(3.5,80)]]})
        with TemporaryDirectory() as temp:
            out = Path(temp)/"new"
            music.build(score,out,reaper=False)
            _, tracks = smf(out/"song.mid")
            events = {track[0][2].decode():track for track in tracks}
            for role, velocities in (("flute",[1,70,127,80]),("bass",[70])):
                actual = [data[1] for _tick,status,data in events[role] if status >> 4 == 9]
                self.assertEqual(actual, velocities)
            piano = [data[1] for _tick,status,data in events["piano"]
                     if status >> 4 == 9 and data[0] == 48]
            self.assertEqual(piano,[69,65,85,85])

    def test_breath_shortens_crossing_note_and_respects_next_pickup(self):
        score = fixture([{"name":"first","chords":["C"]},
                         {"name":"breath","chords":["C"],"expression":{"flute":{"breath":0.5}}},
                         {"name":"answer","chords":["C"]}],
                        {"flute":[{"bar":1,"beat":3.5,"pitch":72,"length":5},
                                  {"bar":2,"beat":3.75,"pitch":75,"length":0.25},
                                  {"bar":3,"beat":0,"pitch":74,"length":1}],
                         "guitar":[{"bar":2,"beat":3.75,"pitch":55,"length":0.25}]})
        _, tracks, _, _ = music._compile(score)
        self.assertEqual(tracks["flute"],[(1680,3600,72,76),(3840,4320,74,76)])
        self.assertEqual(tracks["guitar"],[(3720,3840,55,76)])

    def test_nearest_inversion_works_across_section_then_resets_at_rest(self):
        score = fixture([{"name":"C","chords":["C"],"parts":{"strings":"pad"}},
                         {"name":"F","chords":["F","N.C.","F/A"],
                          "parts":{"strings":"pad","bass":"sustain"},
                          "expression":{"strings":{"voice_leading":"nearest"}}}],
                        {"strings":[{"bar":2,"beat":2,"pitch":82,"length":0.5}]})
        _, tracks, _, _ = music._compile(score)
        span = 4*music.PPQ
        def attacks(role, tick):
            return [pitch for start,_end,pitch,_velocity in tracks[role] if start==tick]
        self.assertEqual(attacks("strings",0),[60,64,67])
        self.assertEqual(attacks("strings",span),[60,65,69])
        self.assertEqual(attacks("strings",span+960),[82])
        self.assertEqual(attacks("strings",3*span),[65,69,72])
        self.assertEqual(attacks("bass",3*span),[45])

    def test_invalid_curves_do_not_publish_or_hide_user_error(self):
        bad = ({"velocity_curve":[]}, {"velocity_curve":[[2,1],[1,-2]]},
               {"velocity_curve":[[0,1.5]]}, {"velocity_curve":[[4.1,0]]},
               {"breath":False}, {"breath":-1}, {"voice_leading":"nearest"},
               {"accentRandom":3})
        for control in bad:
            score = fixture([{"name":"A","chords":["C"],"parts":{"piano":"arp"},
                              "expression":{"flute":control}}])
            with self.subTest(control=control), self.assertRaisesRegex(ValueError,r"sections\[0\]\.expression\.flute"):
                music.validate(score)
