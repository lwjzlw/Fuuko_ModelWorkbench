"""Render the locally reviewed score template in a private REAPER instance."""
from __future__ import annotations

from array import array
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import wave

import music_compose


def _read(path, limit):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected an ordinary bundle file: {path.name}")
    with path.open("rb") as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{path.name} exceeds {limit} bytes")
    return data


def _bundle_input(folder):
    manifest = json.loads(_read(folder / "manifest.json", 500_000).decode("utf-8-sig"))
    if not isinstance(manifest, dict) or manifest.get("format_version") != 1:
        raise ValueError("Expected a Fuuko Compose build manifest (version 1)")
    hashes = manifest.get("sha256")
    score = _read(folder / "score.json", 4_000_000)
    rpp = _read(folder / "song.rpp", 64_000_000)
    for name, data in (("score.json", score), ("song.rpp", rpp)):
        if not isinstance(hashes, dict) or hashlib.sha256(data).hexdigest() != hashes.get(name):
            raise ValueError(f"{name} differs from its build; build the edited score in a new directory")
    return json.loads(score.decode("utf-8-sig")), rpp, manifest.get("compiler_revision")


_GUID = rb"\{[A-F0-9]{8}(?:-[A-F0-9]{4}){3}-[A-F0-9]{12}\}"
_ITEM_ID = re.compile(rb"(?m)^(      (?:IGUID|GUID) |        GUID )" + _GUID + rb"$")
_MARKER_ID = re.compile(rb"(?m)^(  MARKER [^\r\n]* 0 0 1 B )" + _GUID + rb"( 0)$")


def _without_generated_ids(project):
    # Only the IDs actually randomized by music_reaper.write_project are variable.
    return _MARKER_ID.sub(rb"\1<id>\2", _ITEM_ID.sub(rb"\1<id>", project))


def _private_ini(cfg_dir, resource):
    cfg_dir.mkdir()
    device, vst, section = {}, None, ""
    for line in _read(resource / "REAPER.ini", 8_000_000).decode("utf-8-sig", errors="replace").splitlines():
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].lower()
        k, sep, val = line.partition("=")
        if not sep:
            continue
        if section == "reaper" and k.lower() == "vstpath64":
            vst = val
        if section == "audioconfig" and (k == "mode" or re.fullmatch(r"wasapi_[a-z0-9_]+", k)):
            if re.fullmatch(r"-?[0-9]+", val):
                device[k] = val
    ini = cfg_dir / "reaper.ini"
    ini.write_text("[REAPER]\nrenderclosewhendone=4\n" + (f"vstpath64={vst}\n" if vst else "") +
                   "[audioconfig]\n" + "".join(f"{k}={v}\n" for k, v in device.items()), encoding="utf-8")
    for name in ("reaper-vstplugins64.ini", "reaper-install-rev.txt"):
        src = resource / name
        if src.is_file():
            (cfg_dir / name).write_bytes(_read(src, 16_000_000))
    return ini


def _run(exe, ini, rpp, timeout):
    cmd = [str(exe), "-newinst", "-nosplash", "-ignoreerrors", "-cfgfile", str(ini),
           "-renderproject", str(rpp)]
    kwargs = {}
    if os.name == "nt":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = subprocess.SW_HIDE
        kwargs.update(startupinfo=si, creationflags=subprocess.CREATE_NO_WINDOW)
    with subprocess.Popen(cmd, cwd=rpp.parent, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs) as proc:
        try:
            code = proc.wait(timeout=timeout)
        except BaseException as exc:
            if proc.poll() is None:
                if os.name == "nt":
                    system_dir = Path(os.environ["SystemRoot"]) / "System32"
                    try:
                        subprocess.run([str(system_dir / "taskkill.exe"), "/PID", str(proc.pid), "/T", "/F"],
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=10)
            if isinstance(exc, subprocess.TimeoutExpired):
                raise RuntimeError(f"REAPER preview timed out after {timeout}s") from exc
            raise
    if code:
        raise RuntimeError(f"REAPER preview process exited with code {code}")


def _samples(data, width):
    if width == 3:
        padded = bytearray((len(data) // 3) * 4)
        padded[1::4], padded[2::4], padded[3::4] = data[0::3], data[1::3], data[2::3]
        data = padded  # signed 24-bit samples left-aligned in 32 bits
    out = array("h" if width == 2 else "i")
    out.frombytes(data)
    if sys.byteorder != "little":
        out.byteswap()
    return out


def _loudness(path):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return {"available": False, "reason": "FFmpeg is not installed"}
    try:
        process = subprocess.run([ffmpeg, "-nostdin", "-hide_banner", "-nostats", "-i", str(path),
                                  "-af", "ebur128=framelog=verbose:peak=true", "-f", "null", "-"],
                                 capture_output=True, encoding="utf-8", errors="replace", timeout=60,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"available": False, "reason": type(exc).__name__}
    summary = process.stderr.rpartition("Summary:")[-1]
    integrated = re.search(r"\bI:\s*(-?[\d.]+|-inf) LUFS", summary)
    peak = re.search(r"\bPeak:\s*(-?[\d.]+|-inf) dBFS", summary)
    if process.returncode or not integrated or not peak:
        return {"available": False, "reason": "FFmpeg ebur128 summary unavailable"}
    level, maximum = float(integrated[1]), float(peak[1])
    return {"available": True, "method": "FFmpeg ebur128", "integrated_lufs": level if level > -70 else None,
            "true_peak_dbtp": maximum if math.isfinite(maximum) else None}


def measure(wav_path: Path, expected_seconds: float, *, allow_quiet=False) -> dict:
    """Inspect the rendered PCM. A selected part or intentional rest can be silent."""
    try:
        with wave.open(str(wav_path), "rb") as wav:
            ch, rate, width, count = wav.getnchannels(), wav.getframerate(), wav.getsampwidth(), wav.getnframes()
            if ch != 2 or width not in (2, 3, 4) or not 8000 <= rate <= 192000:
                raise ValueError("Preview must be a stereo 16/24/32-bit PCM WAV")
            duration = count / rate
            if not count or abs(duration - expected_seconds) > max(0.05, 2 / rate):
                raise ValueError(f"Preview duration {duration:.4f}s differs from score {expected_seconds:.4f}s")
            scale = 32768 if width == 2 else 2147483648
            hi, lo = scale - (256 if width == 3 else 1), -scale
            peaks, rails, frames = [0, 0], [0, 0], 0
            while frames < count:
                raw = wav.readframes(min(32768, count - frames))
                if not raw or len(raw) % (width * ch):
                    raise ValueError("Truncated PCM data in REAPER preview")
                vals = _samples(raw, width)
                for i in (0, 1):
                    chan = vals[i::2]
                    peaks[i] = max(peaks[i], max(chan), -min(chan))
                    rails[i] += chan.count(hi) + chan.count(lo)
                frames += len(raw) // (width * ch)
    except (wave.Error, EOFError, struct.error) as e:
        raise ValueError(f"Invalid PCM WAV from REAPER: {e}") from e
    quiet = min(peaks) / scale < 0.0001
    if quiet and not allow_quiet:
        raise ValueError("Preview is silent or below -80 dBFS peak in at least one channel")
    if any(rails):
        raise ValueError(f"Full-scale PCM sample(s) in preview; check clipping: {rails}")
    return {"channels": ch, "sample_rate": rate, "bits_per_sample": width*8, "frames": frames,
            "duration_seconds": duration,
            "channel_peak_dbfs": [round(20*math.log10(x/scale), 3) if x else None for x in peaks],
            "full_scale_samples": rails, "quiet_channel_below_minus_80_dbfs": quiet}


def _tracks(value):
    if value is None:
        return None
    if isinstance(value, str):
        value = [part.strip() for part in value.split(",")]
    if (not isinstance(value, (list, tuple)) or not value or
            any(not isinstance(role, str) or role not in music_compose.ROLES for role in value) or
            len(set(value)) != len(value)):
        raise ValueError("tracks must contain distinct instrument roles: " + ", ".join(music_compose.ROLES))
    return list(value)


def _bars(value, score):
    if value is None:
        return None
    from music_timing import Timeline
    if isinstance(value, str):
        match = re.fullmatch(r"([1-9][0-9]{0,2})(?:-([1-9][0-9]{0,2}))?", value)
        if not match:
            raise ValueError("bars must be a 1-based inclusive range such as 4-6")
        value = [int(match[1]), int(match[2] or match[1])]
    timeline = Timeline.from_score(score)
    if (not isinstance(value, (tuple, list)) or len(value) != 2 or any(type(v) is not int for v in value)
            or not 1 <= value[0] <= value[1] < len(timeline.bar_ticks)):
        raise ValueError(f"bars must be in 1..{len(timeline.bar_ticks) - 1}, first <= last")
    first, last = value
    return (first, last, timeline.seconds_at(timeline.bar_ticks[first-1]), timeline.seconds_at(timeline.bar_ticks[last]))


def _select_project(project, tracks, bars):
    """Change track mutes and render bounds in the freshly rebuilt project only."""
    import music_reaper
    lines = project.read_text(encoding="utf-8").splitlines()
    if tracks:
        for role, (start, end, _) in zip(music_reaper.ROLES, music_reaper._layout(lines)):
            if role != "reverb" and role not in tracks:
                for i in range(start, end):
                    if lines[i].startswith("    MUTESOLO "):
                        parts = lines[i].split()
                        parts[1] = "1"
                        lines[i] = "    " + " ".join(parts)
                        break
                else:
                    raise ValueError(f"Missing mute state on {role} in reviewed project")
    if bars:
        # Start processing at zero to seed controller, held-note, and effect state.
        # A time selection ends exactly at the requested bar boundary.
        for i, line in enumerate(lines):
            if line.startswith("  RENDER_RANGE "):
                parts = line.split()
                parts[1] = "2"
                lines[i] = "  " + " ".join(parts)
            elif line.startswith(("  SELECTION ", "  SELECTION2 ")):
                lines[i] = f"  {line.split()[0]} 0 {bars[3]:.12g}"
    project.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))


def _crop(source, dest, start_seconds, end_seconds):
    with wave.open(str(source), "rb") as src, wave.open(str(dest), "wb") as dst:
        dst.setparams(src.getparams())
        rate = src.getframerate()
        start, end = round(start_seconds * rate), round(end_seconds * rate)
        # REAPER writes rounded sample bounds; allow one frame of rounding at the edge.
        if abs(src.getnframes() - end) > 1:
            raise ValueError("REAPER did not render the requested end boundary")
        src.setpos(start)
        remaining = min(end, src.getnframes()) - start
        frame_bytes = src.getsampwidth() * src.getnchannels()
        while remaining > 0:
            raw = src.readframes(min(32768, remaining))
            if not raw or len(raw) % frame_bytes:
                raise ValueError("Truncated WAV while extracting the bar range")
            dst.writeframesraw(raw)
            remaining -= len(raw) // frame_bytes


def render(bundle: Path, exe: Path, *, timeout: int = 120, tracks=None, bars=None) -> dict:
    if type(timeout) is not int or not 1 <= timeout <= 3600:
        raise ValueError("timeout must be an integer from 1 to 3600 seconds")
    folder = Path(bundle).resolve(strict=True)
    cfg = music_compose.profile()
    if not cfg:
        raise ValueError("Local REAPER render profile is missing")
    exe = Path(exe).resolve(strict=True)
    if not exe.is_file() or not exe.samefile(cfg["reaper_exe"]):
        raise ValueError("Render requires the REAPER executable in the local profile")
    score, original, revision = _bundle_input(folder)
    selected_tracks = _tracks(tracks)
    selected_bars = _bars(bars, score)
    with tempfile.TemporaryDirectory(prefix=".fuuko-render-", dir=folder) as tmp:
        tmp = Path(tmp)
        rebuilt = tmp / "bundle"
        fresh = rebuilt / "song.rpp"
        expected = _without_generated_ids(original)
        if revision is not None and (type(revision) is not int or revision not in (1, 2, music_compose.COMPILER_REVISION)):
            raise ValueError(f"Unsupported score compiler revision: {revision}")
        # Unversioned bundles predate revision 2. Try the previously deployed
        # compiler first, then revision 1 when a historical pattern differs.
        try:
            manifest = music_compose.build(score, rebuilt, compiler_revision=revision or 2)
        except ValueError:
            if revision is not None:
                raise
            # The revised pattern can collide with a hand-written note in a valid older score.
            matches = False
        else:
            matches = expected == _without_generated_ids(fresh.read_bytes())
        if not matches and revision is None:
            rebuilt = tmp / "legacy-bundle"
            manifest = music_compose.build(score, rebuilt, compiler_revision=1)
            fresh = rebuilt / "song.rpp"
            matches = expected == _without_generated_ids(fresh.read_bytes())
        if not matches:
            raise ValueError("song.rpp is not the project compiled from this score and the reviewed template")
        # Never load the caller's project. The trusted builder also checks the exact template hash.
        if selected_tracks or selected_bars:
            _select_project(fresh, selected_tracks, selected_bars)
        ini = _private_ini(tmp / "config", Path(cfg["resource_dir"]))
        _run(exe, ini, fresh, timeout)
        wav = rebuilt / "renders" / "mix.wav"
        seconds = manifest["duration_seconds"]
        if selected_bars:
            clip = tmp / "excerpt.wav"
            _crop(wav, clip, selected_bars[2], selected_bars[3])
            wav = clip
            seconds = selected_bars[3] - selected_bars[2]
        audio = measure(wav, seconds, allow_quiet=bool(selected_tracks or selected_bars))
        audio["loudness"] = _loudness(wav)
        dest = Path(tempfile.mkdtemp(prefix="render-", dir=folder))
        out = dest / "mix.wav"
        created = []
        try:
            with wav.open("rb") as src, out.open("xb") as dst:
                created.append(out)
                shutil.copyfileobj(src, dst)
            with out.open("rb") as src:
                digest = hashlib.file_digest(src, "sha256").hexdigest()
            result = {"wav": str(out), "sha256": digest, "audio": audio,
                      "score_duration_seconds": manifest["duration_seconds"], "isolated_instance": True}
            if selected_tracks or selected_bars:
                result["selection"] = {"tracks": selected_tracks, "bars": list(selected_bars[:2]) if selected_bars else None,
                                       "start_seconds": selected_bars[2] if selected_bars else 0,
                                       "end_seconds": selected_bars[3] if selected_bars else seconds,
                                       "routing": "instrument tracks through their original master and reverb sends"}
            report = dest / "report.json"
            with report.open("x", encoding="utf-8") as f:
                created.append(report)
                json.dump(result, f, indent=2)
                f.write("\n")
            return result
        except BaseException:
            # The directory is ours; leave unrelated files intact if another writer appeared.
            for path in created:
                path.unlink(missing_ok=True)
            if not any(dest.iterdir()):
                dest.rmdir()
            raise
