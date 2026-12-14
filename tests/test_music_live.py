"""MIDI target and range invariants before live operations reach REAPER."""
from pathlib import Path
import unittest
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import music_live


class LiveArguments(unittest.TestCase):
    def setUp(self):
        self.target = dict(project=str(Path('test.rpp').absolute()), track_index=0, item_index=0, revision='a'*64)

    def test_invalid_edits_never_reach_the_host(self):
        with patch.object(music_live,'_run') as run:
            for op, values in [
                ('set', {'note_index':0}),
                ('set', {'note_index':0,'pitch':True}),
                ('set', {'note_index':0,'start_beat':2,'end_beat':2}),
                ('velocity', {'note_index':0,'velocity':0}),
                ('ramp', {'start_beat':0,'end_beat':3,'start_velocity':62,'end_velocity':76,'pitch_low':77,'pitch_high':44}),
                ('legato', {'start_beat':0,'end_beat':3,'channel':16}),
                ('cc', {'controller':11,'channel':0,'value':128,'beat':1}),
                ('cc', {'controller':11,'channel':0,'beat':1}),
                ('cc', {'controller':64,'channel':0,'value':65,'beat':float('nan')}),
            ]:
                with self.subTest(op=op,values=values), self.assertRaises(ValueError):
                    music_live.edit(op,**self.target,**values)
            run.assert_not_called()

    def test_cc_filter_needs_a_midi_item_and_channel(self):
        with patch.object(music_live,'_run') as run:
            for args, values in [((0,),{'controller':11,'channel':0}), ((0,0),{'channel':3}),
                                 ((0,0),{'controller':11,'channel':16})]:
                with self.subTest(args=args,values=values), self.assertRaises(ValueError):
                    music_live.inspect(*args,**values)
            run.assert_not_called()

    def test_revisions_distinguish_identical_notes_on_different_targets(self):
        initial = dict(project='a.rpp',state='take-1|same-notes')
        self.assertNotEqual(music_live._revision(initial),music_live._revision({**initial,'project':'b.rpp'}))
        self.assertNotEqual(music_live._revision(initial),music_live._revision({**initial,'state':'take-2|same-notes'}))
