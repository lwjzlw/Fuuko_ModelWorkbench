"""Audible pitch classes, accents and historical MIDI compatibility."""
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import music_compose as music
from tests.test_music_compose import smf


def score(chords, parts, meter=(3, 4)):
    return {"version": 1, "title": "Archive meter", "meter": list(meter), "bpm": 105,
            "sections": [{"name": "A", "chords": chords, "parts": parts}]}


class HarmonyTests(unittest.TestCase):
    def test_slash_and_extended_harmonies_survive_midi_export(self):
        chords = ["F#m7b5", "Fdim7", "E7sus4", "Ammaj7", "C6/9/B", "D5/A"]
        expected = [{6, 9, 0, 4}, {5, 8, 11, 2}, {4, 9, 11, 2}, {9, 0, 4, 8},
                    {11, 0, 2, 4, 7, 9}, {9, 2}]
        for part in ({"piano": "open_pad"}, {"guitar": "open_strum"}):
            with self.subTest(part=part), TemporaryDirectory() as folder:
                dest = Path(folder) / "bundle"
                music.build(score(chords, part), dest, reaper=False)
                _, tracks = smf(dest / "song.mid")
                for bar, classes in enumerate(expected):
                    pitches = [data[0] for t, kind, data in tracks[1]
                               if kind >> 4 == 9 and bar * 1440 <= t < (bar+1) * 1440]
                    self.assertEqual({p % 12 for p in pitches}, classes)
                    self.assertEqual(min(pitches) % 12, [6, 5, 4, 9, 11, 9][bar])
        # The two-note power chord also works with the three-voice broken-chord figure.
        flow = music._compile(score(["D5"], {"piano": "flow"}))[1]["piano"]
        self.assertEqual({p % 12 for _, _, p, _ in flow}, {2, 9})

    def test_waltz_and_guitar_keep_bass_and_upper_harmony(self):
        piece = score(["G", "C/E", [{"beat": 0, "chord": "F"}, {"beat": 1, "chord": "D/F#"}]],
                      {"piano": "waltz", "guitar": "strum"})
        piece["sections"][0]["expression"] = {"piano": {"voice_leading": "nearest"}}
        tracks = music._compile(piece)[1]
        for events in tracks.values():
            inversion = [p for t, _, p, _ in events if 1440 <= t < 2880]
            self.assertEqual(min(inversion) % 12, 4)
            self.assertEqual({p % 12 for p in inversion}, {0, 4, 7})
            changed = [p for t, _, p, _ in events if t >= 3360]
            self.assertEqual(min(changed) % 12, 6)
            self.assertEqual({p % 12 for p in changed}, {2, 6, 9})

    def test_compound_beat_and_historical_revisions(self):
        source = score(["C/E", [{"beat": 0, "chord": "G"}, {"beat": .625, "chord": "F/A"}]],
                       {"piano": "waltz", "guitar": "arp", "drums": "backbeat"}, (6, 8))
        parts = music._compile(source)[1]
        self.assertEqual([t for t, _, _, _ in parts["guitar"] if t < 1440], list(range(0, 1440, 240)))
        self.assertEqual([(t, p) for t, _, p, _ in parts["piano"] if t < 1440],
                         [(0, 40), (720, 48), (720, 55)])
        hashes = {1: "4b3ff4f00b9a5aaf922265c2638ac5784cd07714febd2a14b92a24a04d99a8cb",
                  2: "0c291329c1ec33cabbadbc9f535b4374be14842ec6deb393d4f31985e6a979bd"}
        with TemporaryDirectory() as folder:
            for revision, expected in hashes.items():
                dest = Path(folder) / str(revision)
                manifest = music.build(source, dest, reaper=False, compiler_revision=revision)
                self.assertEqual(manifest["compiler_revision"], revision)
                self.assertEqual(hashlib.sha256((dest / "song.mid").read_bytes()).hexdigest(), expected)
