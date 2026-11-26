"""Create a new REAPER project from the reviewed FuukoMusic template (no DAW required).

The FX chunks are opaque: preserve them and the routing as authored. A template
revision requires review before enabling it for automated builds.
"""
from __future__ import annotations

import hashlib
import math
from pathlib import Path
import unicodedata
import uuid


TEMPLATE_SHA256 = "133ee47e9e2ba7b09e0ae9e49e17af9129a4a4f734df7bffb59a68bcae15f2d6"
PROFILE = "fuukomusic-galgame-bgm-starter"
ROLES = ("piano", "guitar", "strings", "flute", "bass", "drums", "percussion", "reverb")
MT_NOTES = frozenset((36, 37, 38, 41, 42, 44, 45, 46, 48, 49, 51, 52, 53, 55, 57, 58, 65))


def _read_template(path):
    with Path(path).open("rb") as stream:
        data = stream.read(2_000_001)
    if len(data) > 2_000_000:
        raise ValueError("Template exceeds the size of the supported profile")
    digest = hashlib.sha256(data).hexdigest()
    return digest, data


def _layout(lines):
    # Only match indentation/fields of the reviewed template; never process
    # plugin state as project parameters.
    spans = []
    start = None
    for i, line in enumerate(lines):
        if line.startswith("  <TRACK "):
            start = i
        elif start is not None and line == "  >":
            name = next(x[len('    NAME "'):-1] for x in lines[start:i] if x.startswith('    NAME "'))
            spans.append((start, i, name))
            start = None
    if len(spans) != len(ROLES):
        raise ValueError("Invalid FuukoMusic track layout")
    return spans


def inspect_template(path: Path) -> dict:
    digest, data = _read_template(path)
    report = {"path": str(Path(path).resolve()), "sha256": digest,
              "supported": digest == TEMPLATE_SHA256, "profile": None, "tracks": []}
    if report["supported"]:
        lines = data.decode("utf-8-sig").splitlines()
        spans = _layout(lines)
        tempo = next(line.split() for line in lines if line.startswith("  TEMPO "))
        report.update(profile=PROFILE, tempo_bpm=float(tempo[1]), meter=list(map(int, tempo[2:4])),
                      existing_midi_items=sum(line == "      <SOURCE MIDI" for line in lines),
                      tracks=[{"role": role, "name": name} for role, (_, _, name) in zip(ROLES, spans)])
    return report


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def _label(value):
    if (not isinstance(value, str) or not 1 <= len(value.strip()) <= 120 or
            any(unicodedata.category(ch).startswith("C") or ch in "\u2028\u2029" for ch in value)):
        raise ValueError("Invalid REAPER marker title")
    for quote in ('"', "'", chr(96)):
        if quote not in value:
            return quote + value + quote
    raise ValueError("A marker title cannot contain all three RPP quote characters")


def _guid():
    return "{" + str(uuid.uuid4()).upper() + "}"


def _item(role, notes, total_ticks, ppq, seconds, meter, bpm, expression=()):
    events = []
    for note in notes:
        if not isinstance(note, (list, tuple)) or len(note) != 4:
            raise ValueError(f"Expected (start, end, pitch, velocity) for {role}")
        start, end, pitch, velocity = note
        if not (_integer(start, 0, total_ticks - 1) and _integer(end, start + 1, total_ticks)
                and _integer(pitch, 0, 127) and _integer(velocity, 1, 127)):
            raise ValueError(f"Invalid note for {role}: {note!r}")
        if role == "drums" and pitch not in MT_NOTES:
            raise ValueError(f"MT drum note {pitch} is not in the plugin-reported mapping")
        # A retrigger at the same tick must follow the previous note-off.
        events.extend(((start, 2, pitch, velocity), (end, 0, pitch, 0)))
    last_by_controller = {}
    for event in expression:
        if len(event) == 2:  # Historical CC11-only callers.
            tick, value = event
            control = 11
        else:
            tick, control, value = event
        if (control not in (1, 11, 64) or not _integer(value, 0, 127)
                or not _integer(tick, last_by_controller.get(control, -1) + 1, total_ticks)):
            raise ValueError(f"Invalid controller event for {role}")
        events.append((tick, 1, control, value))
        last_by_controller[control] = tick
    lines = ["    <ITEM", "      POSITION 0", f"      LENGTH {seconds:.12g}",
             "      LOOP 0", f"      IGUID {_guid()}", "      IID 1",
             f'      NAME "{role}"', "      VOLPAN 1 0 1 -1", f"      GUID {_guid()}",
             "      <SOURCE MIDI", f"        HASDATA 1 {ppq} QN"]
    prev = 0
    active = set()
    channel = 9 if role == "drums" else 0  # match the tested MT instance
    for tick, order, pitch, velocity in sorted(events):
        if order == 2:
            status = 0x90
            if pitch in active:
                raise ValueError(f"Overlapping MIDI notes on the same pitch in {role}: {pitch}")
            active.add(pitch)
        elif order == 0:
            status = 0x80
            active.remove(pitch)
        else:
            status = 0xb0
        lines.append(f"        E {tick-prev} {status + channel:02x} {pitch:02x} {velocity:02x}")
        prev = tick
    lines.extend((f"        E {total_ticks-prev} {0xb0 + channel:02x} 7b 00", f"        GUID {_guid()}",
                  f"        IGNTEMPO 0 {bpm:.12g} {meter[0]} {meter[1]}", "      >", "    >"))
    return lines


def write_project(template: Path, dest: Path, *, bpm: int | float, meter: tuple[int, int],
                  total_ticks: int, ppq: int, tracks: dict[str, list[tuple[int, int, int, int]]],
                  sections: list[tuple[int, str]], controllers=None, timeline=None) -> None:
    """Create dest exclusively. ticks/ppq are quarter notes, in every meter."""
    digest, data = _read_template(template)
    if digest != TEMPLATE_SHA256:
        raise ValueError("Unreviewed REAPER template; keep the original and review this revision first")
    dest = Path(dest)
    if dest.suffix.lower() != ".rpp":
        raise ValueError("Destination must be a new .RPP file")
    if not (type(bpm) in (int, float) and 1 <= bpm <= 1000 and math.isfinite(bpm)
            and len(meter) == 2 and _integer(meter[0], 1, 64)
            and type(meter[1]) is int and meter[1] in (1, 2, 4, 8, 16, 32, 64)
            and _integer(total_ticks, 1, 0x0fffffff) and _integer(ppq, 1, 32767)):
        raise ValueError("Invalid tempo, meter, PPQ or duration")
    if not tracks or set(tracks) - set(ROLES[:-1]) or not any(tracks.values()):
        raise ValueError("Expected notes on one or more instrument tracks")
    controllers = controllers or {}
    if set(controllers) - set(tracks):
        raise ValueError("Controller events require a matching instrument track")
    lines = data.decode("utf-8-sig").splitlines()
    spans = _layout(lines)
    seconds_at = timeline.seconds_at if timeline else lambda tick: tick / ppq * 60 / bpm
    seconds = seconds_at(total_ticks)
    for role, (_, end, _) in reversed(list(zip(ROLES, spans))):
        if tracks.get(role):
            lines[end:end] = _item(role, tracks[role], total_ticks, ppq, seconds, meter, bpm, controllers.get(role, ()))
    settings = {"TEMPO": f"{bpm:.12g} {meter[0]} {meter[1]} 0", "CURSOR": "0",
                "RENDER_FILE": '"renders"', "RENDER_PATTERN": '"mix"',
                "SELECTION": f"0 {seconds:.12g}", "SELECTION2": f"0 {seconds:.12g}"}
    for i, line in enumerate(lines):
        if line.startswith("  ") and not line.startswith("   "):
            name = line[2:].partition(" ")[0]
            if name in settings:
                lines[i] = f"  {name} {settings[name]}"
    markers = []
    for i, (tick, title) in enumerate(sections, 1):
        if not _integer(tick, 0, total_ticks):
            raise ValueError("Marker tick is outside the project")
        markers.append(f"  MARKER {i} {seconds_at(tick):.12g} {_label(title)} 0 0 1 B {_guid()} 0")
    if timeline and timeline.changed:
        start = lines.index("  <TEMPOENVEX")
        end = lines.index("  >", start)
        active = lines.index("    ACT 0 -1", start, end)
        lines[active] = "    ACT 1 -1"
        points = []
        for tick in sorted(timeline.tempos.keys() | timeline.signatures.keys()):
            tempo = 60_000_000 / timeline.tempo_us_at(tick)
            point = f"    PT {seconds_at(tick):.12f} {tempo:.12f} 1"
            if tick in timeline.signatures:
                num, den = timeline.signatures[tick]
                point += f' {den << 16 | num} 0 1 0 "" 0 0'
            points.append(point)
        lines[end:end] = points
    first_track = next(i for i, line in enumerate(lines) if line.startswith("  <TRACK "))
    lines[first_track:first_track] = markers
    output = ("\n".join(lines) + "\n").encode("utf-8")
    with dest.open("xb") as stream:
        stream.write(output)
