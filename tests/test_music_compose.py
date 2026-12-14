"""Decode the SMF independently to test timing, chords and channel routing."""
import json
import struct
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import music_compose as music


def smf(path):
    data = path.read_bytes()
    magic, size, fmt, tracks, ppq = struct.unpack(">4sIHHH",data[:14])
    assert (magic,size,fmt)==(b"MThd",6,1)
    offset = 14
    results = []
    for _ in range(tracks):
        tag,n = struct.unpack(">4sI",data[offset:offset+8])
        assert tag == b"MTrk"
        body = iter(data[offset+8:offset+8+n])
        offset += 8+n
        def var(first):
            result = first & 127
            while first & 128:
                first = next(body)
                result = (result << 7) | (first & 127)
            return result
        tick, events = 0,[]
        for first in body:
            tick += var(first)
            status = next(body)
            if status == 255:
                subtype = next(body)
                payload = bytes(next(body) for _ in range(var(next(body))))
                events.append((tick, subtype, payload))
            else:
                payload = bytes(next(body) for _ in range(1 if status>>4==12 else 2))
                events.append((tick,status,payload))
        results.append(events)
    assert offset==len(data)
    return ppq, results


class ScoreTest(unittest.TestCase):
    def test_largest_supported_note_count_stays_readable_after_build(self):
        score = {"version": 1, "title": "Dense", "bpm": 96, "meter": [4, 4],
                 "sections": [{"name": "A", "chords": ["N.C."] * 500}],
                 "notes": {"piano": [{"bar": i // 64 + 1, "beat": (i % 64) / 16,
                                       "pitch": 60, "velocity": 64, "length": .03125} for i in range(32000)]}}
        self.assertGreater(len(music._json_bytes(score)), 4_000_000)
        with TemporaryDirectory() as directory:
            bundle = Path(directory) / "dense"
            music.build(score, bundle, reaper=False)
            self.assertEqual(music._read(bundle / "score.json"), score)

    def test_compound_meter_unicode_slash_bass_and_cross_bar_note(self):
        score={"version":1,"title":"练习","bpm":120,"meter":[6,8],"sections":[
            {"name":"起","chords":["F/A"],"parts":{"bass":"sustain","drums":"backbeat"}},
            {"name":"收","chords":["N.C."]}],"notes":{"flute":[{"bar":1,"beat":2,"pitch":"C5","length":2}]}}
        with TemporaryDirectory() as root, patch.object(music,'profile',side_effect=AssertionError("MIDI-only accessed host profile")):
            bundle = Path(root)/"new"
            info = music.build(score,bundle,reaper=False)
            self.assertEqual(info["duration_seconds"],3)
            self.assertEqual(score,json.loads((bundle/"score.json").read_text("utf-8")))
            ppq, rows=smf(bundle/"song.mid")
            self.assertEqual(ppq,480)
            for track in rows:
                self.assertEqual(track[-1],(2880,47,b""))
            self.assertIn((1440,6,"收".encode()),rows[0])
            self.assertIn((0,88,bytes((6,3,36,8))),rows[0])
            self.assertIn((0,81,bytes.fromhex('07a120')),rows[0])
            tracks={r[0][2].decode():r for r in rows[1:]}
            self.assertIn((0,0x94,bytes((45,70))),tracks["bass"])  # slash A2
            self.assertIn((960,0x93,bytes((72,76))),tracks["flute"])
            self.assertIn((1920,0x83,bytes((72,0))),tracks["flute"])
            self.assertEqual([(tick, data[0]) for tick, typ, data in tracks["drums"] if typ == 0x99],
                             [(0, 36), (0, 42), (720, 38), (720, 42)])
            before = (bundle/"song.mid").read_bytes()
            with self.assertRaises(FileExistsError): music.build(score,bundle,reaper=False)
            self.assertEqual(before,(bundle/"song.mid").read_bytes())

    def test_invalid_input_cannot_publish(self):
        score=music.example()
        score["notes"]["flute"].append(dict(score["notes"]["flute"][0]))
        with TemporaryDirectory() as root:
            dest=Path(root)/"refused"
            with self.assertRaisesRegex(ValueError,"overlap"): music.build(score,dest,reaper=False)
            self.assertFalse(dest.exists())
        for field, value in (("beat",0.0001),("length",500),("pitch",128),("velocity",False)):
            score=music.example()
            score["notes"]["flute"][0][field]=value
            with self.subTest(field=field), self.assertRaisesRegex(ValueError,field): music.validate(score)
        score=music.example()
        score["sections"][0]["chords"][0]="H7"
        with self.assertRaisesRegex(ValueError,"unknown chord"): music.validate(score)

    def test_rpp_preserves_opaque_fx_and_matches_score(self):
        import music_reaper
        import re
        cfg=music.profile()
        if not cfg: self.skipTest("no local REAPER profile")
        orig=Path(cfg["template"])
        if not orig.is_file() or not music_reaper.inspect_template(orig)["supported"]:
            self.skipTest("no reviewed local template")
        def fx(text): return re.findall(r"^    <FXCHAIN\n.*?^    >$",text,re.M|re.S)
        score=music.example()
        with TemporaryDirectory() as root:
            out=Path(root)/"result"
            summary=music.build(score,out)
            original=orig.read_text("utf-8-sig")
            text=(out/"song.rpp").read_text("utf-8")
            self.assertEqual(8,len(fx(original)))
            self.assertEqual(fx(text),fx(original))
            self.assertEqual(text.count("<SOURCE MIDI"),4)
            self.assertEqual(sum(summary["note_counts"].values()),len(re.findall(r"^        E \d+ 90 ",text,re.M)))
            self.assertEqual(len(re.findall(r"^  MARKER ",text,re.M)),2)
            self.assertNotIn("<SOURCE MIDI",original)
