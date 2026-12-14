import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import music_render as render


def write_wav(path, *, width=3, channels=2, frames=800, values=(105, -400)):
    with wave.open(str(path), "wb") as w:
        w.setparams((channels, width, 8000, 0, "NONE", "not compressed"))
        w.writeframes(b"".join(v.to_bytes(width, "little", signed=True) for v in values[:channels]) * frames)


class MeasureTest(unittest.TestCase):
    def test_silent_audition_and_exact_frame_crop(self):
        with tempfile.TemporaryDirectory() as d:
            src, part = Path(d) / "prefix.wav", Path(d) / "part.wav"
            with wave.open(str(src), "wb") as wav:
                wav.setparams((2, 2, 8000, 0, "NONE", "not compressed"))
                wav.writeframes(b"\x01\x00\x01\x00" * 400 + b"\x00" * 1600)
            render._crop(src, part, .05, .1)
            result = render.measure(part, .05, allow_quiet=True)
            self.assertEqual(result["frames"], 400)
            self.assertEqual(result["channel_peak_dbfs"], [None, None])
            self.assertTrue(result["quiet_channel_below_minus_80_dbfs"])

    def test_selection_respects_the_tempo_and_meter_map(self):
        score = {"bpm": 120, "meter": [4, 4], "sections": [{"chords": ["C", "Dm", "G"]}],
                 "meter_changes": [{"bar": 2, "meter": [2, 4]}],
                 "tempo_changes": [{"bar": 2, "beat": 1, "bpm": 60}]}
        self.assertEqual(render._bars("2", score), (2, 2, 2., 3.5))
        for value in ((0, 2), [3, 2], "2-4", [True, 3], "-1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                render._bars(value, score)
        self.assertEqual(render._tracks("flute,piano"), ["flute", "piano"])
        for value in ("reverb", ["piano", "piano"], ["flute", "unknown"]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                render._tracks(value)

    def test_all_signed_widths_with_unequal_stereo_peaks(self):
        with tempfile.TemporaryDirectory() as d:
            wav = Path(d) / "preview.wav"
            for w in (2, 3, 4):
                with self.subTest(width=w):
                    # Half scale on left, negative quarter scale on right.
                    write_wav(wav, width=w, values=(1 << (8*w-2), -(1 << (8*w-3))))
                    report = render.measure(wav, .1)
                    self.assertEqual(report["channel_peak_dbfs"], [-6.021, -12.041])
                    self.assertEqual(report["full_scale_samples"], [0, 0])
                    self.assertEqual(report["frames"], 800)

    def test_bad_audio_never_passes(self):
        with tempfile.TemporaryDirectory() as d:
            w = Path(d) / "p.wav"
            bad = [
                ({"channels": 1}, "stereo"),
                ({"width": 2, "values": (0, 10000)}, "silent"),
                ({"width": 3, "values": (90000, 8388607)}, "Full-scale"),
                ({"width": 3, "values": (-8388608, 90000)}, "Full-scale"),
                ({"frames": 1600}, "duration"),
            ]
            for flags, reason in bad:
                with self.subTest(reason=reason, flags=flags):
                    write_wav(w, **flags)
                    with self.assertRaisesRegex(ValueError, reason):
                        render.measure(w, .1)
            write_wav(w)
            w.write_bytes(w.read_bytes()[:-18])
            with self.assertRaisesRegex(ValueError, "Truncated"):
                render.measure(w, .1)


class RenderBoundaryTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.bundle = self.root / "source"
        self.bundle.mkdir()
        self.exe = self.root / "reaper.exe"
        self.exe.touch()
        self.resource = self.root / "resource"
        self.resource.mkdir()
        (self.resource/"REAPER.ini").write_text("[REAPER]\nvstpath64=known-vst\nrecent_project=test-secret\n"
                                               "[audioconfig]\nmode=5\nunknown=unused\n")
        self.project = b"  <TRACK\n      IGUID {00000000-0000-0000-0000-000000000001}\n  >\n"
        self.score = {"version": 1}
        self.write_bundle(self.project)
        m = mock.patch.object(render.music_compose, "profile", return_value={
            "reaper_exe": str(self.exe), "resource_dir": str(self.resource)})
        m.start()
        self.addCleanup(m.stop)

    def write_bundle(self, project):
        score = json.dumps(self.score).encode()
        (self.bundle / "score.json").write_bytes(score)
        (self.bundle / "song.rpp").write_bytes(project)
        hashes = {"song.rpp": hashlib.sha256(project).hexdigest(), "score.json": hashlib.sha256(score).hexdigest()}
        (self.bundle / "manifest.json").write_text(json.dumps({"format_version": 1, "sha256": hashes}))

    def compiler(self, score, dest, *, compiler_revision):
        self.assertEqual(score, self.score)
        dest.mkdir()
        (dest / "song.rpp").write_bytes(self.project.replace(b"0001}", b"0002}"))
        return {"duration_seconds": .1}

    def test_original_modified_forged_or_wrong_exe(self):
        p = self.bundle / "song.rpp"
        p.write_bytes(self.project + b"changed")
        with mock.patch.object(render, "_run") as run, mock.patch.object(render.music_compose, "build", self.compiler):
            with self.assertRaisesRegex(ValueError, "differs from its build"):
                render.render(self.bundle, self.exe)
            self.write_bundle(self.project + b"changed")
            with self.assertRaisesRegex(ValueError, "not the project compiled"):
                render.render(self.bundle, self.exe)
            other = self.root / "other.exe"
            other.touch()
            with self.assertRaisesRegex(ValueError, "local profile"):
                render.render(self.bundle, other)
            run.assert_not_called()
            self.assertEqual(set(f.name for f in self.bundle.iterdir()), {"score.json", "song.rpp", "manifest.json"})

    def test_only_private_rebuilt_project_and_unique_outputs(self):
        def run(exe, ini, rpp, timeout):
            self.assertNotEqual(rpp, self.bundle / "song.rpp")
            self.assertNotIn("test-secret", ini.read_text())
            self.assertIn("vstpath64=known-vst", ini.read_text())
            self.assertIn("mode=5", ini.read_text())
            out = rpp.parent / "renders"
            out.mkdir()
            write_wav(out / "mix.wav", values=(1000000, -2000000))

        with mock.patch.object(render, "_run", side_effect=run), mock.patch.object(render.music_compose, "build", self.compiler):
            a = render.render(self.bundle, self.exe)
            b = render.render(self.bundle, self.exe)
            self.assertNotEqual(a["wav"], b["wav"])
            self.assertEqual(a, json.loads((Path(a["wav"]).parent / "report.json").read_text()))
            self.assertEqual(a["sha256"], hashlib.sha256(Path(a["wav"]).read_bytes()).hexdigest())
            self.assertEqual((self.bundle/"song.rpp").read_bytes(), self.project)

    def test_older_pattern_is_rendered_from_a_verified_rebuild(self):
        calls = []
        reject_current = False
        def compile_revision(score, dest, *, compiler_revision):
            calls.append(compiler_revision)
            if reject_current and compiler_revision != 1:
                raise ValueError("Overlapping generated and written notes")
            result = self.compiler(score, dest, compiler_revision=compiler_revision)
            if compiler_revision != 1:
                (dest / "song.rpp").write_bytes(b"Different onsets from revised compiler")
            return result

        def run(exe, ini, rpp, timeout):
            self.assertNotEqual(rpp, self.bundle / "song.rpp")
            self.assertEqual(render._without_generated_ids(rpp.read_bytes()), render._without_generated_ids(self.project))
            (rpp.parent / "renders").mkdir()
            write_wav(rpp.parent / "renders" / "mix.wav", values=(1000000, -2000000))

        with mock.patch.object(render.music_compose, "build", side_effect=compile_revision), mock.patch.object(render, "_run", side_effect=run):
            render.render(self.bundle, self.exe)
            reject_current = True
            render.render(self.bundle, self.exe)
            path = self.bundle / "manifest.json"
            old = json.loads(path.read_bytes())
            path.write_text(json.dumps(dict(old, compiler_revision=1)))
            render.render(self.bundle, self.exe)
            path.write_text(json.dumps(dict(old, compiler_revision=2)))
            with self.assertRaisesRegex(ValueError, "Overlapping"):
                render.render(self.bundle, self.exe)
            path.write_text(json.dumps(dict(old, compiler_revision=3)))
            with self.assertRaisesRegex(ValueError, "Overlapping"):
                render.render(self.bundle, self.exe)
        self.assertEqual(calls, [2, 1, 2, 1, 1, 2, 3])

    def test_timeout_stops_only_owned_process(self):
        popen = subprocess.Popen
        captured = []
        def start(cmd, **kwargs):
            self.assertIn("-newinst", cmd)
            p = popen([sys.executable, "-c", "import time;time.sleep(30)"], **kwargs)
            captured.append(p)
            return p
        other = popen([sys.executable, "-c", "import time;time.sleep(30)"])
        try:
            with mock.patch.object(render.subprocess, "Popen", side_effect=lambda cmd, **kw:
                    start(cmd, **kw) if "-newinst" in cmd else popen(cmd, **kw)):
                with self.assertRaisesRegex(RuntimeError, "timed out"):
                    render._run(self.exe, self.resource / "REAPER.ini", self.bundle / "song.rpp", 1)
            self.assertIsNotNone(captured[0].poll())
            self.assertIsNone(other.poll())
        finally:
            other.kill()
            other.wait(timeout=3)


if __name__ == "__main__":
    unittest.main()
