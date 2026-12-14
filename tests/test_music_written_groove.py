"""Check performed timing, phrase boundaries and the exported MIDI of handwritten parts."""
import copy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import music_compose as music
from tests.test_music_compose import smf
from tests.test_music_groove import note, sheet


class WrittenGrooveTests(unittest.TestCase):
    def test_cross_bar_ties_and_unselected_sections_survive_export(self):
        source = [note(1, 0, 4.5, 62), note(2, .5, .5, 62), note(2, .5, .5, 65),
                  note(2, 2.5, 1.25, 67), note(3, .75, .25, 67), note(3, 1, .5, 62)]
        score = sheet(["N.C.", "N.C."], notes={"flute":source})
        score["meter_changes"] = [{"bar":2, "meter":[3,4]}]
        score["sections"].append({"name":"原拍位", "chords":["N.C."]})
        score["sections"][0]["groove"] = {"flute":{"swing":.625, "seed":12, "timing_ticks":3}}
        original = copy.deepcopy(score)
        with TemporaryDirectory() as temp:
            folder = Path(temp) / "performed"
            music.build(score, folder, reaper=False)
            _, tracks = smf(folder / "song.mid")
        self.assertEqual(score, original)
        attacks = {pitch:[] for pitch in (62,65,67)}
        releases = {pitch:[] for pitch in attacks}
        for tick, status, data in tracks[1]:
            if status in (0x93, 0x83):
                (attacks if status == 0x93 else releases)[data[0]].append(tick)
        self.assertEqual(releases[62][0], attacks[62][1])
        self.assertEqual(attacks[62][1], attacks[65][0])
        self.assertLessEqual(abs(attacks[65][0] - (1920 + 300)), 3)
        self.assertEqual(releases[67][0], 3360 + 360)
        self.assertEqual(attacks[67][1], releases[67][0])
        self.assertEqual((attacks[62][-1], releases[62][-1]), (3840, 4080))
        ordered = music._compile(score)[1]
        score["notes"]["flute"].reverse()
        self.assertEqual(ordered, music._compile(score)[1])

    def test_target_selection_does_not_move_generated_notes_or_change_fixed_boundaries(self):
        chords = [[{"beat":0,"chord":"C"}, {"beat":1.5,"chord":"F"}]]
        score = sheet(chords, {"piano":"pulse"}, {"piano":[note(1, .5, .125, 79),
                      note(1, 1, .25, 78), note(1, 1.5, .25, 82)]})
        plain = music._compile(score)[1]["piano"]
        settings = {"target":"notes", "swing":.625, "seed":20, "timing_ticks":4,"velocity":4}
        score["sections"][0]["groove"] = {"piano":settings}
        performed = music._compile(score)[1]["piano"]
        generated = [event for event in plain if event[2] < 78]
        self.assertEqual([event for event in performed if event[2] < 78], generated)
        self.assertTrue(any(296 <= on <= 304 and pitch == 79 for on, _, pitch, _ in performed))
        self.assertTrue(any(on == 720 and pitch == 82 for on, _, pitch, _ in performed))
        # A written note may use the tiny gap between two generated notes of the same pitch.
        score["notes"]["piano"].append(note(1, 402/480, 78/480, 48))
        with self.assertRaisesRegex(ValueError,"overlap"):
            music.validate(score)
        score["notes"]["piano"][-1] = note(1, 403/480, 77/480, 48)
        self.assertIn((403,480), [(a,b) for a,b,p,_ in music._compile(score)[1]["piano"] if p==48])

    def test_downbeat_and_breath_are_preserved_on_the_written_grid(self):
        score = sheet(["C"], notes={"flute":[note(1,0,.25,71,125), note(1,1,.25,75,70),
                                          note(1,3.5,.25,77), note(1,3.75,.25,79)]})
        score["sections"][0]["groove"] = {"flute":{"downbeat":5, "timing_ticks":24, "seed":2}}
        score["sections"][0]["expression"] = {"flute":{"breath":.25}}
        events = music._compile(score)[1]["flute"]
        self.assertEqual([row[3] for row in events], [127,70,70])
        self.assertEqual(events[-1][1],1800)
        self.assertEqual([row[2] for row in events], [71,75,77])
