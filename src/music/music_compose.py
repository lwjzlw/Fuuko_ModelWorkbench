"""Portable, deterministic score-to-MIDI compiler; optional local REAPER template."""
from __future__ import annotations
if __name__ == '__main__':  # run by path: the other module folders (see mw_paths.py) become importable
    import sys as _sys, pathlib as _pathlib; _sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
    import mw_paths  # noqa: E402,F401

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import struct
import sys
import tempfile
from itertools import groupby

import music_expression
import music_groove
from music_timing import Timeline, PPQ

ROLES = ("piano", "guitar", "strings", "flute", "bass", "drums", "percussion")
CHANNEL = dict(zip(ROLES, (0, 1, 2, 3, 4, 9, 5)))
# Zero-based GM program hints for standalone MIDI players only. Never send
# program changes to the preset-bearing REAPER template.
GM = {"piano":0, "guitar":24, "strings":48, "flute":73, "bass":33}
# Only MT's own plugin-reported drum map; Gearbox is a separate instrument.
MT = {36, 37, 38, 41, 42, 44, 45, 46, 48, 49, 51, 52, 53, 55, 57, 58, 65}
PARTS = {"piano": ("arp", "pad", "pulse"), "guitar": ("arp", "pad", "pulse"),
         "strings": ("pad", "pulse"), "bass": ("pulse", "sustain"), "drums": ("backbeat",)}
PARTS = {role: patterns + music_groove.PATTERNS.get(role, ()) for role, patterns in PARTS.items()}
QUALITIES = {"": (0,4,7), "m": (0,3,7), "7": (0,4,7,10), "maj7": (0,4,7,11),
             "m7": (0,3,7,10), "dim": (0,3,6), "aug": (0,4,8), "sus2": (0,2,7),
             "sus4": (0,5,7), "6": (0,4,7,9), "m6": (0,3,7,9), "add9": (0,4,7,14),
             "m9": (0,3,7,10,14), "9": (0,4,7,10,14), "maj9": (0,4,7,11,14),
             "m7b5": (0,3,6,10), "dim7": (0,3,6,9), "7sus4": (0,5,7,10),
             "mmaj7": (0,3,7,11), "6/9": (0,4,7,9,14), "5": (0,7)}
COMPILER_REVISION = 3
NAT = dict(zip("CDEFGAB", (0,2,4,5,7,9,11)))


def profile():
    """Machine paths live outside the shareable distribution."""
    location = Path(os.environ.get("APPDATA", Path.home())) / "FuukoCompose" / "profile.json"
    if not location.is_file():
        return {}
    obj = _read(location)
    if not isinstance(obj, dict) or not all(isinstance(obj.get(k), str) and Path(obj[k]).is_absolute()
            for k in ("template", "reaper_exe", "resource_dir")):
        raise ValueError("invalid local FuukoCompose/profile.json")
    result = {k: obj[k] for k in ("template", "reaper_exe", "resource_dir")}
    if "library" in obj:
        result["library"] = obj["library"]
    return result


def doctor():
    import music_reaper
    cfg = profile()
    result = {"midi_ready": True, "profile": cfg, "reaper_project_ready": False,
              "render_exe_found": False, "audio_test_performed": False}
    if not cfg:
        return result
    path = Path(cfg["template"])
    if path.is_file():
        result["template"] = info = music_reaper.inspect_template(path)
        result["reaper_project_ready"] = info["supported"]
        if info["supported"]:
            from music_patch_profile import describe
            result["patch_profile"] = describe(path)
    result["render_exe_found"] = Path(cfg["reaper_exe"]).is_file()
    res = Path(cfg["resource_dir"])
    # Read only the named device fields (never publish recent projects or license data).
    ini = res / "REAPER.ini"
    fields = {"mode", "wasapi_mode", "wasapi_srate", "wasapi_bs", "wasapi_nch_out"}
    if ini.is_file():
        result["device_settings"] = {k:v for line in ini.read_text("utf-8-sig", errors="replace").splitlines()
            for k, sep, v in [line.partition("=")] if sep and k in fields}
    cache = res / "reaper-vstplugins64.ini"
    entries = {s.partition("=")[0].lower() for s in cache.read_text("utf-8-sig", errors="replace").splitlines()} if cache.is_file() else set()
    result["vst_scan_cache"] = {n:n.lower() in entries for n in
        ("SINE_Player.vst3", "MT_PowerDrumKit.vst3", "ValhallaSupermassive.vst3", "Dexed.vst3")}
    return result


def example(expressive=False, scene=None):
    if scene is not None:
        if expressive:
            raise ValueError("choose either a named scene or the expressive example")
        from music_scene_examples import scene as get_scene
        return get_scene(scene)
    if expressive:
        from music_design_example import expressive_example
        return expressive_example()
    return {"version": 1, "title": "小径 · 编曲示例", "bpm": 88, "meter": [4,4],
            "sections": [{"name": "A · 动机", "chords": ["Cmaj7", "Am7"],
                          "parts": {"piano": "arp", "bass": "sustain"}},
                         {"name": "B · 回答", "chords": ["Fmaj7", "G7"],
                          "parts": {"piano": "pulse", "strings": "pad", "bass": "pulse"}}],
            "notes": {"flute": [{"bar": b, "beat": t, "length": d, "pitch": p, "velocity": v}
                for b,t,d,p,v in [(1,0,1.5,"E5",78),(1,2,1,"G5",72),(2,0,2,"A5",80),
                                    (3,0,1,"A5",77),(3,1.5,1,"G5",70),(4,0,3,"D5",74)]]}}


def library_documents(cfg, names):
    """Read named, bounded reference files from the user's shared music library."""
    if not cfg.get("library"):
        return []
    if not isinstance(cfg["library"], str) or not Path(cfg["library"]).is_absolute():
        raise ValueError("FuukoCompose/profile.json 的 library 需要资料目录的绝对路径。")
    documents = []
    for name in names:
        path = Path(cfg["library"]) / name
        if path.is_file():
            with path.open(encoding="utf-8-sig") as stream:
                content = stream.read(12001)
            documents.append({"name":name, "path":str(path), "text":content[:12000],
                              "truncated":len(content)>12000})
    return documents


def guide(topic="schema"):
    if topic == "preferences":
        cfg = profile()
        if not cfg.get("library"):
            return {"topic":topic, "available":False,
                    "detail":"尚未指定个人曲风库。在本机 FuukoCompose/profile.json 的 library 字段填写资料目录的绝对路径。"}
        documents = library_documents(cfg, ("INDEX.md", "偏好.md", "参考曲.md"))
        folder = Path(cfg["library"])
        return {"topic":topic, "available":(folder/"INDEX.md").is_file(),
                "directory":str(folder), "documents":documents,
                "maintenance":"先读通用偏好与当前作品条目、创作进度。明确反馈当轮重读合并，附日期、原话/出处、作品/片段；不明范围先留单曲，通用化需用户明确表达或确认。用户反馈、候选改法、采纳依据和实际实现分别记录；写后读回、同步索引/进度并简短告知。分阶段创作见 craft，采纳当前阶段后再推进。"}
    if topic == "instruments":
        from music_patch_profile import instrument_guide
        return instrument_guide()
    if topic == "craft":
        path = Path(__file__).resolve().parents[2] / "skills" / "reaper-composition" / "SKILL.md"
        body = path.read_text(encoding="utf-8-sig")
        if body.startswith("---\n"):
            body = body.split("\n---\n", 1)[1]
        return {"topic": "craft", "guidance": body.strip()}
    if topic != "schema":
        raise ValueError("guide topic must be schema, craft, instruments or preferences")
    from music_scene_examples import SCENES
    return {"version":1,"time":"bar starts at 1; beat starts at 0; beat and length are quarter notes in every meter",
            "duration":"Each entry in sections[].chords is one bar. Use a symbol or an ordered list of chord changes beginning at beat 0. Explicit notes can cross bars.",
            "scenes":SCENES,
            "tempo_changes":[{"bar":4,"beat":0,"bpm":76},{"bar":4,"beat":3,"bpm":58,"transition":"linear"}],
            "tempo_transition":"linear 写在目标点，从前一个速度点向目标 BPM 渐变。若它是首个点，则从全曲起点的 bpm 开始。本例以原速 76 在第 4 小节第 0 拍设点，仅这小节的第 0–3 拍渐慢。",
            "meter_changes":[{"bar":3,"meter":[2,4]},{"bar":4,"meter":[4,4]}],
            "within_bar_chords":[{"beat":0,"chord":"Dm7"},{"beat":2,"chord":"G7"}],
            "controllers":{"piano":{"cc64":[{"bar":1,"beat":0,"value":127},{"bar":1,"beat":3.75,"value":0}]},
                           "strings":{"cc1":[{"bar":1,"beat":0,"value":45},{"bar":1,"beat":3,"value":73}]}},
            "controller_behavior":"CC1 and CC11 interpolate. CC64 switches at written positions. Patch response is instrument-specific. Choose one CC11 lane per role (controllers or expression_cc).",
            "pitch":"MIDI integer 0–127 or C4=60; b and # supported",
            "chords":{"roots":"A–G，可接 # 或 b。C/E 指定 E 低音；C6/9 是和弦种类，C6/9/E 另指定低音。N.C. 暂停自动织体。",
                      "suffixes":["(major)" if not q else q for q in QUALITIES]},
            "parts":{k:list(v) for k,v in PARTS.items()}, "explicit_note_roles":list(ROLES),
            "part_behavior":"6/8、9/8、12/8 时每三个八分音符构成一个大拍，arp 逐八分音符起音，backbeat 在大拍上交替。3/4 的 waltz 是低音、和弦、和弦；4/4 也可使用三拍分组，小节线处重新开始。钢琴 open_pad 分开低音与上方和声；吉他 open_strum 按标准六弦调弦选把位，扩展音过多时优先省纯五度。",
            "drum_notes_mt":sorted(MT),
            "harmonic_review":"fuuko-compose theory score.json --start-bar 4 --limit 2 compares sounding pitches with the chord labels for bars 4 and 5. Key candidates cover the entire score. Requires the optional music21 interpreter.",
            "notes":"自动织体和手写音叠加。同轨不同音高可以轻微重叠做连奏；同轨同音高的时间重叠默认报错。需要收短前音给重复起音留缝时，可在顶层 retrigger_gap 列出声部。",
            "groove":{"location":"sections[].groove，按声部设置。有自动织体时默认处理 parts，纯手写声部默认处理 notes；两者并用时 target 可选 notes 或 parts。",
                      "example":{"flute":{"target":"notes","seed":7,"timing_ticks":4,"velocity":3}},
                      "units":"timing_ticks 为最大时间偏移（每四分音符 480 tick），velocity 为最大力度偏移。downbeat 可给每小节第 0 拍的起音增减力度，默认 0。"},
            "section_expression":{
                "example":{"flute":{"velocity_curve":[[0,-10],[3,8],[7,-5]],"breath":0.25},
                           "strings":{"voice_leading":"nearest"}},
                "velocity_curve":"[quarter notes from this section's start, integer offset from each original velocity]. Interpolate at note attacks, hold endpoints, clamp to MIDI 1–127. Applies to written and generated notes.",
                "breath":"Reserve this many quarter notes of rest at section end for this role. Clips sounding notes at the break and omits attacks within the break.",
                "voice_leading":"nearest chooses inversions for the generated piano/guitar/strings harmony, retaining the chord tones and reducing movement from the previous consecutive bar. Written pitches are preserved."},
            "expression_cc":{"example":{"strings":[{"bar":1,"beat":0,"value":62},{"bar":2,"beat":0,"value":100}]},
                             "meaning":"Top-level expression_cc controls sustained dynamics with MIDI CC11 on the named track. Values 0–127. The audible response follows the selected instrument."},
            "articulations":"SINE keyswitches and Gearbox percussion pitches are patch-specific. No inferred mapping; use verified notes for the selected patch.",
            "midi":"Type 1, conductor with tempo, meter and section markers. GM instrument hints on pitched tracks; no GM equivalence for Gearbox. RPP uses the original local presets.",
            "audition":"render BUNDLE --tracks flute,piano --bars 4-5 ; compare A.wav B.wav --out comparison.png",
            "limits":"512 bars and 32000 notes maximum; note timing uses a 1/480 quarter-note grid"}


def _fail(where, reason):
    raise ValueError(f"{where}: {reason}")


def _obj(x, fields, where):
    if not isinstance(x, dict) or any(k not in fields for k in x):
        _fail(where, f"expected object; allowed keys: {', '.join(fields)}")
    return x


def _text(x, where):
    if not isinstance(x, str) or not 1 <= len(x.strip()) <= 80 or not x.isprintable():
        _fail(where, "expected 1–80 printable characters")
    try:
        x.encode("utf-8")
    except UnicodeError:
        _fail(where, "invalid Unicode")
    return x.strip()


def _num(x, lo, hi, where, integer=False):
    if type(x) not in ((int,) if integer else (int, float)) or not lo <= x <= hi:
        _fail(where, f"expected {'integer' if integer else 'number'} between {lo} and {hi}")
    return x


def _grid(x, lo, hi, where):
    val = _num(x, lo, hi, where) * PPQ
    if not math.isclose(val, round(val), abs_tol=1e-7, rel_tol=0):
        _fail(where, "time must fit a 1/480 quarter-note grid")
    return round(val)


def _pc(s):
    return NAT[s[0]] + {"b":-1, "#":1, "":0}[s[1:]]


def _chord(s, where):
    if s == "N.C.":
        return None
    m = re.fullmatch(r"([A-G][b#]?)(6/9|[a-z0-9]*)(?:/([A-G][b#]?))?", s) if isinstance(s,str) else None
    if not m or m[2] not in QUALITIES:
        _fail(where, "unknown chord; use e.g. C, Am7, Bbmaj7/D, Fsus4 or N.C.")
    return _pc(m[1]) % 12, QUALITIES[m[2]], _pc(m[3] or m[1]) % 12


def _pitch(s, where):
    if isinstance(s, str):
        m = re.fullmatch(r"([A-G][b#]?)(-1|[0-9])", s)
        if not m:
            _fail(where, "use MIDI 0–127 or note name, e.g. C4 = 60")
        s = (int(m[2])+1)*12 + _pc(m[1])
    return _num(s, 0, 127, where, True)


def _chord_tones(role, chord):
    root, intervals, bass = chord
    if role == "bass":
        return [36 + bass]
    base = root + (48 if role in ("piano", "guitar") else 60)
    return [base+i for i in intervals]


def _compound_meter(numerator, denominator):
    return denominator >= 8 and numerator >= 6 and numerator % 3 == 0


def _pattern(role, pattern, tones, start, span, unit, bar_offset=0, *, subdivision=None, legacy_patterns=False):
    if pattern in ("pad", "sustain"):
        return [(start, start + max(1, span-1), p, 58 if role == "strings" else 70) for p in tones]
    step = (subdivision or unit//2) if pattern == "arp" else unit
    notes = []
    first = 0 if legacy_patterns and pattern != "backbeat" else -bar_offset % step
    offsets = range(first, span, step)
    if first and pattern != "backbeat":
        offsets = [0, *offsets]  # A new harmony can enter just before the next grid attack.
    for i, t in enumerate(offsets):
        slot = i if legacy_patterns else (bar_offset + t) // step
        if pattern == "arp":
            pitches = [tones[slot % len(tones)]]
        elif pattern == "backbeat":
            pitches = [42, 36 if ((bar_offset + t) // step) % 2 == 0 else 38]
        elif role == "bass" and slot % 2 and t:
            continue
        else:
            pitches = tones
        length = step//3 if role == "drums" else round(step*.84)
        if t == 0 and first:
            length = min(first, length)
        accented = i == 0 if legacy_patterns else bar_offset + t == 0
        for p in pitches:
            notes.append((start+t, start+min(t+length, span), p,
                          (58 if role == "strings" or (role == "drums" and p == 42) else 73) + (4 if accented else 0)))
    return notes


def chord_segments(bar_value, span, where):
    """Yield (offset, duration, chord label) measured in ticks inside one bar."""
    if isinstance(bar_value, str):
        return [(0, span, bar_value)]
    if not isinstance(bar_value, list) or not 1 <= len(bar_value) <= 64:
        _fail(where, "use one chord symbol or 1–64 {beat, chord} changes")
    positions = []
    for i, point in enumerate(bar_value):
        loc = f"{where}[{i}]"
        _obj(point, ("beat", "chord"), loc)
        offset = _grid(point.get("beat"), 0, (span - 1) / PPQ, loc + ".beat")
        if (not i and offset != 0) or (i and offset <= positions[-1][0]):
            _fail(loc, "first chord starts at zero; later changes must be in strictly increasing order")
        positions.append((offset, point.get("chord")))
    return [(start, end - start, symbol) for (start, symbol), (end, _) in
            zip(positions, positions[1:] + [(span, None)])]


def _compile(score, *, controllers=None, timeline=None, legacy_patterns=False, compiler_revision=COMPILER_REVISION):
    if legacy_patterns:
        compiler_revision = 1
    if type(compiler_revision) is not int or compiler_revision not in (1, 2, COMPILER_REVISION):
        raise ValueError(f"Unsupported score compiler revision: {compiler_revision}")
    legacy_patterns = compiler_revision == 1
    _obj(score, ("version","title","bpm","meter","sections","notes","expression_cc","controllers",
                 "tempo_changes","meter_changes","retrigger_gap"), "score")
    _num(score.get("version"), 1, 1, "version", True)
    title = _text(score.get("title"), "title")
    timeline = timeline or Timeline.from_score(score)
    sections = score["sections"]
    tracks = {r:[] for r in ROLES}
    markers = []
    phrasing = []
    written_grooves = {}
    previous_voicings = {}
    bars = 0
    count = 0
    for i, s in enumerate(sections):
        loc = f"sections[{i}]"
        _obj(s, ("name","chords","parts","expression","groove"), loc)
        section_start = timeline.bar_ticks[bars]
        markers.append((section_start, _text(s.get("name"), loc+".name")))
        chords = s["chords"]
        parts = _obj(s.get("parts",{}), PARTS, loc+".parts")
        for role, pattern in parts.items():
            if pattern not in PARTS[role]:
                _fail(loc+".parts."+role, "choose " + "/".join(PARTS[role]))
        section = music_expression.read_section(s, section_start, timeline.bar_ticks[bars+len(chords)],
                                                PPQ, ROLES, loc, _grid)
        phrasing.append(section)
        grooves, written = music_groove.read_section(s, loc, ROLES)
        for j, bar_value in enumerate(chords):
            where = f"{loc}.chords[{j}]"
            bar_start, bar_end = timeline.bar_ticks[bars:bars + 2]
            numerator, denominator = timeline.meters[bars]
            unit = PPQ * 4 // denominator
            compound = compiler_revision >= 3 and _compound_meter(numerator, denominator)
            subdivision = unit if compound else unit // 2
            if compound:
                unit *= 3
            segments = chord_segments(bar_value, bar_end - bar_start, where)
            for role, settings in written.items():
                anchors = {bar_start + offset for offset, _, _ in segments} | {bar_end}
                controls = section.roles.get(role)
                if controls and bar_start < section.end - controls.breath_ticks < bar_end:
                    anchors.add(section.end - controls.breath_ticks)
                written_grooves.setdefault(role, {})[bars] = (settings, anchors, section.end)
            drum_spans = {}
            if "drums" in parts and not legacy_patterns:
                # A new pitched chord cannot shorten an already struck drum
                # or reseed its groove. N.C. still rests all automatic parts.
                for rest, run in groupby(segments, key=lambda item: item[2] == "N.C."):
                    if not rest:
                        offset, span, _ = next(run)
                        drum_spans[offset] = span + sum(segment[1] for segment in run)
            for offset, span, symbol in segments:
                chord = _chord(symbol, where)
                if chord is None:
                    previous_voicings = {}
                    continue
                start = bar_start + offset
                current_voicings = {}
                for role, pattern in parts.items():
                    part_span = span
                    if role == "drums" and not legacy_patterns:
                        part_span = drum_spans.get(offset)
                        if part_span is None:
                            continue
                    tones = _chord_tones(role, chord)
                    controls = section.roles.get(role)
                    if controls and controls.nearest:
                        register = 60 if role == "strings" else 48
                        tones = music_expression.nearest_voicing(tones, previous_voicings.get(role), register)
                    # Keep the upper voices free to move, with the written inversion underneath.
                    if compiler_revision >= 3 and role in ("piano", "guitar") and pattern != "waltz":
                        tones = music_groove.voice_chord(role, pattern, chord, tones, previous_voicings.get(role)
                                                         if controls and controls.nearest else None)
                    if not controls or start < section.end - controls.breath_ticks:
                        current_voicings[role] = tones
                    if pattern in music_groove.PATTERNS.get(role, ()):
                        phrases = music_groove.pattern(pattern, tones, start, part_span, unit, bar_offset=offset,
                                                       bass_pitch=None if legacy_patterns else 36 + chord[2],
                                                       subdivision=subdivision, compound=compound,
                                                       preserve_bass=compiler_revision >= 3)
                    else:
                        phrases = _pattern(role, pattern, tones, start, part_span, unit, bar_offset=offset,
                                           subdivision=subdivision, legacy_patterns=legacy_patterns)
                    if role in grooves:
                        phrases = music_groove.apply(phrases, grooves[role], start, part_span, offset, role, PPQ)
                    tracks[role].extend(phrases)
                    count += len(phrases)
                previous_voicings = current_voicings
            bars += 1
            if count > 32000:
                _fail("score","limit 32000 notes")
    for role, rows in _obj(score.get("notes",{}), ROLES, "notes").items():
        if not isinstance(rows,list) or len(rows)+count>32000:
            _fail("notes."+role, "expected note list; limit 32000 notes")
        count += len(rows)
        written_notes = []
        for i, row in enumerate(rows):
            loc = f"notes.{role}[{i}]"
            _obj(row, ("bar","beat","pitch","length","velocity"), loc)
            start = timeline.position(row.get("bar"), row.get("beat"), loc)
            dur = _grid(row.get("length"), 1/PPQ, (timeline.total_ticks-start)/PPQ, loc+".length")
            pitch = _pitch(row.get("pitch"), loc+".pitch")
            if role == "drums" and pitch not in MT:
                _fail(loc+".pitch", "outside the MT drum map")
            vel = _num(row.get("velocity",76), 1, 127, loc+".velocity", True)
            written_notes.append((start,start+dur,pitch,vel))
        if role in written_grooves:
            written_notes = music_groove.apply_written(written_notes, tracks[role], written_grooves[role],
                                                      role, timeline, PPQ)
        tracks[role].extend(written_notes)
    if any(section.roles for section in phrasing):
        music_expression.apply_phrasing(tracks, phrasing)
    if "retrigger_gap" in score:
        music_groove.fix_retriggers(tracks, score["retrigger_gap"], ROLES)
    tracks = {r:sorted(v) for r,v in tracks.items() if v}
    if not tracks:
        _fail("score","no sounding notes")
    if "expression_cc" in score or "controllers" in score:
        validated = _controllers(score, timeline, tracks)
        if controllers is not None:
            controllers.update(validated)
    for role, evs in tracks.items():
        last = {}
        for start,end,pitch,vel in evs:
            if last.get(pitch,0)>start:
                _fail("notes."+role, f"overlap at bar {timeline.bar_at(start)}, MIDI {pitch}; shorten the note or change the part")
            last[pitch] = end
    summary = {"ok":True, "title":title, "bpm":score["bpm"], "meter":score["meter"], "bars":bars,
               "duration_seconds":round(timeline.seconds_at(timeline.total_ticks),6),
               "note_counts":{r:len(v) for r,v in tracks.items()},
               "warnings":(["MT drum may require START after reopening."] if "drums" in tracks else [])+
                          (["Gearbox percussion pitches must match the selected patch."] if "percussion" in tracks else [])}
    return summary, tracks, markers, timeline.total_ticks


def validate(score):
    return _compile(score)[0]


def _controllers(score, timeline, tracks):
    from music_controllers import compile_controllers
    events = compile_controllers(score, timeline)
    for role in events:
        if role not in tracks:
            _fail("controllers."+role, "the controlled track needs at least one sounding note")
    return events


def _vlq(n):
    data = [n & 127]
    while n >= 128:
        n >>= 7
        data.insert(0, 128 | (n & 127))
    return bytes(data)


def _meta(kind, payload):
    return bytes((255,kind)) + _vlq(len(payload)) + payload


def _chunk(events, total):
    out = bytearray()
    last = 0
    for tick, _, msg in sorted(events, key=lambda e:e[:2]):
        out.extend(_vlq(tick-last)+msg)
        last = tick
    out.extend(_vlq(total-last)+b"\xff\x2f\x00")
    return b"MTrk"+struct.pack(">I",len(out))+out


def _midi(summary, tracks, markers, total, controllers=None, timeline=None, *, compiler_revision=COMPILER_REVISION):
    def signature(n, d):
        clocks = 24
        if compiler_revision >= 3:
            clocks = (96 // d) * (3 if _compound_meter(n, d) else 1)
        return _meta(88, bytes((n, d.bit_length() - 1, clocks, 8)))

    conductor = [(0,0,_meta(3,summary["title"].encode())),(0,1,_meta(81,round(60e6/summary["bpm"]).to_bytes(3,"big"))),
                 (0,2,signature(*summary["meter"]))]
    if timeline:
        conductor.extend((t, 1, _meta(81, us.to_bytes(3, "big"))) for t, us in timeline.tempos.items() if t)
        conductor.extend((t, 2, signature(num, den))
                         for t, (num, den) in timeline.signatures.items() if t)
    chunks = [_chunk(conductor+[(t,3,_meta(6,s.encode())) for t,s in markers],total)]
    for role, notes in tracks.items():
        ch = CHANNEL[role]
        events = [(0,-2,_meta(3,role.encode()))]
        if role in GM:
            events.append((0,-1,bytes((192+ch,GM[role]))))
        lane = (controllers or {}).get(role, ())
        # The old CC11 stream has stable byte ordering. Where pedal/modulation
        # are in use, release a key before changing the pedal, then retrigger.
        expressive_controls = any(control != 11 for _, control, _ in lane)
        cc_order = 1 if expressive_controls else 0
        attack_order = cc_order + 1
        for tick, control, value in lane:
            events.append((tick,cc_order,bytes((176+ch,control,value))))
        for t,end,p,v in notes:
            events.extend([(t,attack_order,bytes((144+ch,p,v))), (end,0,bytes((128+ch,p,0)))])
        chunks.append(_chunk(events,total))
    return b"MThd"+struct.pack(">IHHH",6,1,len(chunks),PPQ)+b"".join(chunks)


def _json_bytes(value):
    return (json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+"\n").encode("utf-8")


def _read(path):
    if path.stat().st_size > 4_000_000:
        raise ValueError("input JSON exceeds 4 MB")
    return json.loads(path.read_text("utf-8-sig"))


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(score, out_dir, *, reaper=True, legacy_patterns=False, compiler_revision=COMPILER_REVISION):
    import music_reaper
    controllers = {}
    timeline = Timeline.from_score(score)
    if legacy_patterns:
        compiler_revision = 1
    summary, tracks, markers, total = _compile(score, controllers=controllers, timeline=timeline,
                                               compiler_revision=compiler_revision)
    target = Path(out_dir).absolute()
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"output must be a new directory: {target}")
    cfg = profile() if reaper else {}
    if reaper and not cfg:
        raise ValueError("local template not configured; see doctor or use --midi-only")
    if not target.parent.is_dir():
        raise ValueError("output parent must already exist")
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".compose-") as tmp:
        stage = Path(tmp)
        # Render and CLI readers share the 4 MB on-disk budget. A dense valid
        # score may fit as compact JSON while its indentation exceeds that size.
        source = _json_bytes(score)
        if len(source) > 4_000_000:
            source = json.dumps(score, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
            if len(source) > 4_000_000:
                _fail("score", "compact JSON exceeds the 4 MB score file limit")
        (stage/"score.json").write_bytes(source)
        (stage/"song.mid").write_bytes(_midi(summary, tracks, markers, total, controllers, timeline,
                                            compiler_revision=compiler_revision))
        if reaper:
            music_reaper.write_project(Path(cfg["template"]), stage/"song.rpp", bpm=summary["bpm"],
              meter=tuple(summary["meter"]), total_ticks=total, ppq=PPQ, tracks=tracks, sections=markers,
              **({"controllers": controllers} if controllers else {}), **({"timeline": timeline} if timeline.changed else {}))
        manifest = dict(summary, format_version=1, compiler_revision=compiler_revision,
                        sha256={p.name:_sha(p) for p in stage.iterdir() if p.is_file()})
        (stage/"manifest.json").write_bytes(_json_bytes(manifest))
        target.mkdir()  # Exclusive reservation, even when a competing caller uses the same target.
        published = []
        try:
            for p in stage.iterdir():
                dest = target/p.name
                # Exclusive creation also works on drives without hard links.
                if not p.is_file():
                    raise ValueError(f"unexpected generated path: {p.name}")
                with dest.open("xb") as stream:
                    published.append(dest)
                    stream.write(p.read_bytes())
        except BaseException:
            for p in published:
                p.unlink(missing_ok=True)
            if not any(target.iterdir()):
                target.rmdir()
            raise
    return dict(manifest, out_dir=str(target), files=list(manifest["sha256"])+["manifest.json"])


def main(argv=None):
    ap = argparse.ArgumentParser(prog="fuuko-compose", description="编写分轨谱面，或通过 TwelveTake 编辑当前 REAPER 工程。")
    sub = ap.add_subparsers(dest="cmd",required=True)
    sub.add_parser("doctor", help="查看本机 REAPER 配置、模板与音色")
    guide_parser = sub.add_parser("guide", help="查看谱面格式或编曲指导")
    guide_parser.add_argument("--topic", choices=("schema","craft","instruments","preferences"), default="schema",
                              help="schema 查谱面，craft 查写法，instruments 查音色，preferences 查个人曲风与偏好记录")
    import music_live_cli
    music_live_cli.add_parser(sub)
    sample = sub.add_parser("example",help="获取可编辑谱例")
    sample.add_argument("--out",type=Path)
    from music_scene_examples import SCENES
    variants = sample.add_mutually_exclusive_group()
    variants.add_argument("--expressive",action="store_true",help="选择八小节问答谱例")
    variants.add_argument("--scene", choices=SCENES, help="选择场景谱例")
    sub.add_parser("validate",help="检查谱面能否编译").add_argument("score",type=Path)
    review_parser = sub.add_parser("review",help="查看力度、声部重叠与段落衔接")
    review_parser.add_argument("score",type=Path)
    review_parser.add_argument("--start-section",type=int,default=1)
    review_parser.add_argument("--limit",type=int,default=8)
    theory = sub.add_parser("theory", help="用 music21 核对和声与调性候选")
    theory.add_argument("score", type=Path)
    theory.add_argument("--start-bar", type=int, default=1)
    theory.add_argument("--limit", type=int, default=8)
    b = sub.add_parser("build",help="将谱面导出为 MIDI 和 REAPER 工程")
    b.add_argument("score",type=Path)
    b.add_argument("--out",type=Path,required=True)
    b.add_argument("--midi-only",action="store_true")
    r = sub.add_parser("render",help="按轨道或小节将生成的工程渲染为 WAV")
    r.add_argument("bundle",type=Path)
    r.add_argument("--tracks", help="选取声部，例如 flute,piano")
    r.add_argument("--bars", help="单个小节或含两端的范围，例如 4-6")
    comparison = sub.add_parser("compare", help="用同一刻度对照两个 WAV 的频谱")
    comparison.add_argument("first", type=Path)
    comparison.add_argument("second", type=Path)
    comparison.add_argument("--out", type=Path, required=True, help="新 PNG 文件路径")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "doctor":
            result = doctor()
        elif args.cmd == "guide":
            result = guide(topic=args.topic)
        elif args.cmd == "live":
            result = music_live_cli.run(args)
        elif args.cmd == "example":
            result = example(expressive=args.expressive, scene=args.scene)
            if args.out:
                with args.out.open("xb") as f:
                    f.write(_json_bytes(result))
                result = {"score":str(args.out.absolute())}
        elif args.cmd == "validate":
            result = validate(_read(args.score))
        elif args.cmd == "review":
            from music_review import review
            result = review(_read(args.score), start_section=args.start_section, limit=args.limit)
        elif args.cmd == "theory":
            from music_theory import analyze
            result = analyze(_read(args.score), start_bar=args.start_bar, limit=args.limit)
        elif args.cmd == "build":
            result = build(_read(args.score),args.out,reaper=not args.midi_only)
        elif args.cmd == "compare":
            from music_compare import compare
            result = compare(args.first, args.second, args.out)
        else:
            import music_render
            cfg = profile()
            if not cfg:
                raise ValueError("no local REAPER profile")
            result = music_render.render(args.bundle, Path(cfg["reaper_exe"]), tracks=args.tracks, bars=args.bars)
        print(_json_bytes(result).decode().rstrip())
        return 0
    except (KeyError, ValueError, OSError, RuntimeError) as exc:
        print(json.dumps({"error":str(exc)},ensure_ascii=False),file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
