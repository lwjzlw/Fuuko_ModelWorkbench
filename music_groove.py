"""Alternate accompaniments and repeatable performance timing on the MIDI tick grid."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from itertools import product
from random import Random


PATTERNS = {"piano": ("flow", "waltz", "open_pad"), "guitar": ("strum", "open_strum"), "drums": ("soft_pop",)}


@lru_cache(maxsize=256)
def _guitar_shapes(root, intervals, bass):
    """Choose one wide, playable shape per hand position on E2 A2 D3 G3 B3 E4."""
    strings = (40, 45, 50, 55, 59, 64)
    classes = {(root + interval) % 12 for interval in intervals}
    shapes = {}
    allowed = classes | {bass}
    fifth = (root + 7) % 12
    for position in range(1, 13):
        frets = (0, *range(position, position + 4))
        options = [[None] + [fret for fret in frets if (string + fret) % 12 in allowed]
                   for string in strings]
        best = None
        for fingering in product(*options):
            pitches = tuple(string + fret for string, fret in zip(strings, fingering) if fret is not None)
            if not pitches or pitches[0] % 12 != bass or any(a >= b for a, b in zip(pitches, pitches[1:])):
                continue
            pressed = [fret for fret in fingering if fret]
            if len(pressed) > 4:
                # A barre at the lowest fretted position can replace several fingers.
                low = min(pressed)
                first = fingering.index(low)
                last = len(fingering) - 1 - fingering[::-1].index(low)
                if 0 in fingering[first:last+1] or len(pressed) - pressed.count(low) + 1 > 4:
                    continue
            missing = classes - {p % 12 for p in pitches}
            cost = (max(pressed, default=0), -len(pitches), sum(pressed))
            # In a six-string chord keep the third, seventh and color tones
            # ahead of the perfect fifth when the full voicing needs more reach.
            key = (len(missing), len(missing - {fifth}), pitches[0], cost, pitches)
            if best is None or key < best:
                best = key
        if best is not None:
            _, _, _, cost, pitches = best
            shapes[pitches] = min(shapes.get(pitches, cost), cost)
    return tuple(shapes.items())


def voice_chord(role, pattern_name, chord, tones, previous):
    root, intervals, bass = chord
    if pattern_name == "open_strum":
        shapes = _guitar_shapes(root, intervals, bass)
        classes = {(root + interval) % 12 for interval in intervals}
        def rank(shape):
            pitches, fret_cost = shape
            missing = classes - {p % 12 for p in pitches}
            movement = sum(min(abs(p - old) for old in previous) for p in pitches) if previous else 0
            return len(missing), len(missing - {(root + 7) % 12}), movement, pitches[0], fret_cost, pitches
        return min(shapes, key=rank)[0]
    if pattern_name == "open_pad":
        low = 36 + bass
        classes = {(root + i) % 12 for i in intervals}
        support = low + next((gap for gap in (7, 15, 16) if (bass + gap) % 12 in classes), 12)
        upper = [p if p >= 55 else p + 12 for p in tones]
        return sorted({low, support, *upper})
    if bass != root:
        # Close accompaniments get a separate low slash note without losing chord members.
        low = 36 + bass if role == "piano" else 40 + (bass - 40) % 12
        return sorted({low, *(p if p > low else p + 12 for p in tones)})
    return tones


def pattern(name, tones, start, span, unit, bar_offset=0, *, bass_pitch=None,
            subdivision=None, compound=False, preserve_bass=False):
    """Write one harmonic segment, keeping the rhythmic phase of its parent bar."""
    if name == "open_pad":
        return [(start, start + max(1, span - 1), pitch, 65 if i < 2 else 70)
                for i, pitch in enumerate(tones)]
    step = (subdivision or unit // 2) if name in ("flow", "soft_pop") else unit
    end = start + span
    notes = []

    def add(offset, duration, pitch, velocity):
        onset = start + offset
        if onset < end:
            notes.append((onset, min(end, onset + max(1, duration)), pitch, velocity))

    # On a change between grid positions, enter the new harmony immediately.
    # Percussion follows the meter and needn't retrigger when the harmony changes.
    first = (-bar_offset) % step
    offsets = range(first, span, step)
    if name != "soft_pop" and first:
        offsets = [0, *offsets]
    for offset in offsets:
        slot = (bar_offset + offset) // step
        until_next = step - ((bar_offset + offset) % step)
        if name == "flow":
            fifth = tones[min(2, len(tones) - 1)]
            shape = (tones[0], fifth, tones[0] + 12, tones[-1], tones[1], fifth)
            add(offset, min(until_next, round(step * .9)), shape[slot % len(shape)], (75, 64, 71, 67, 60, 66)[slot % 6])
        elif name == "waltz":
            cycle = 2 if compound else 3
            if slot % cycle == 0:
                add(offset, min(until_next, round(unit * .85)),
                    tones[0] - 12 if bass_pitch is None else bass_pitch, 73)
            else:
                upper = [p for p in tones if p % 12 != bass_pitch % 12] if preserve_bass else tones[1:]
                if preserve_bass and offset == 0 and bar_offset:
                    add(offset, min(until_next, round(unit * .85)), bass_pitch, 69)
                for pitch in upper:
                    add(offset, min(until_next, round(unit * .62)), pitch, 65 if slot % cycle == 1 else 59)
        elif name in ("strum", "open_strum"):
            pitches = tones if slot % 2 == 0 else tuple(reversed(tones))
            stroke = min(until_next, round(unit * .78))
            spread = min(max(1, unit // 40), max(0, (stroke - 1) // max(1, len(tones) - 1)))
            for finger, pitch in enumerate(pitches):
                delay = finger * spread
                add(offset + delay, stroke - delay, pitch, (75 if slot % 2 == 0 else 65) - finger)
        elif name == "soft_pop":
            division = 3 if compound else 2
            add(offset, step // 3, 42, 56 if slot % division == 0 else 44)
            if slot % (2 * division) == 0:
                add(offset, step // 2, 36, 77 if slot % (4 * division) == 0 else 66)
            elif slot % (2 * division) == division:
                add(offset, step // 2, 38, 68)
            elif slot % (4 * division) == 4 * division - 1:
                add(offset, step // 4, 38, 39)
        else:
            raise ValueError(f"Unknown arrangement pattern: {name}")
    return notes


@dataclass(frozen=True)
class Groove:
    swing: float
    timing_ticks: int
    velocity: int
    seed: int
    downbeat: int = 0


def read_section(section, location, roles):
    data = section.get("groove", {})
    if not isinstance(data, dict):
        raise ValueError(f"{location}.groove: expected an object keyed by instrument role")
    generated, written = {}, {}
    for role, settings in data.items():
        where = f"{location}.groove.{role}"
        if role not in roles:
            raise ValueError(f"{where}: unknown instrument role")
        if not isinstance(settings, dict) or settings.keys() - Groove.__dataclass_fields__.keys() - {"target"}:
            raise ValueError(f"{where}: use target, swing, timing_ticks, velocity, downbeat or seed")
        has_part = role in section.get("parts", {})
        target = settings.get("target", "parts" if has_part else "notes")
        if target not in ("parts", "notes") or (target == "parts" and not has_part):
            raise ValueError(f"{where}.target: use notes, or parts for an automatic part in this section")
        swing = settings.get("swing", .5)
        if type(swing) not in (int, float) or not .5 <= swing <= .75:
            raise ValueError(f"{where}.swing: expected a fraction from 0.5 to 0.75")
        values = {}
        for field, minimum, maximum in (("timing_ticks", 0, 24), ("velocity", 0, 12),
                                        ("seed", 0, 2**31 - 1), ("downbeat", -12, 12)):
            value = settings.get(field, 0)
            if type(value) is not int or not minimum <= value <= maximum:
                raise ValueError(f"{where}.{field}: expected an integer from {minimum} to {maximum}")
            values[field] = value
        destination = generated if target == "parts" else written
        destination[role] = Groove(swing=swing, **values)
    return generated, written


def _swing(tick, ppq, fraction):
    quarters, within = divmod(tick, ppq)
    half = ppq // 2
    offbeat = round(fraction * ppq)
    if within <= half:
        return quarters * ppq + round(within / half * offbeat)
    return quarters * ppq + offbeat + round((within - half) / half * (ppq - offbeat))


def _warp_ticks(ticks, anchors, bar_start, settings, rng, ppq):
    """Give each distinct boundary its own tick between adjacent fixed anchors."""
    ordered = sorted(ticks | anchors)
    warped = {tick: tick for tick in anchors}
    fixed = [i for i, tick in enumerate(ordered) if tick in anchors]
    for left, right in zip(fixed, fixed[1:]):
        for i in range(left + 1, right):
            tick = ordered[i]
            desired = bar_start + _swing(tick - bar_start, ppq, settings.swing)
            desired += rng.randint(-settings.timing_ticks, settings.timing_ticks)
            # Leave a distinct tick for every remaining boundary up to the next anchor.
            latest = ordered[right] - (right - i)
            warped[tick] = max(warped[ordered[i - 1]] + 1, min(desired, latest))
    return warped


def apply(notes, settings, start, span, bar_offset, role, ppq):
    """Move note boundaries together; keep simultaneous attacks and chord boundaries intact."""
    ticks = {tick for onset, off, _, _ in notes for tick in (onset, off)}
    rng = Random(f"{settings.seed}:{role}:{start}")
    warped = _warp_ticks(ticks, {start, start + span}, start - bar_offset, settings, rng, ppq)
    adjusted = []
    chord_offsets = {}
    for onset, off, pitch, velocity in sorted(notes):
        if onset not in chord_offsets:
            chord_offsets[onset] = rng.randint(-settings.velocity, settings.velocity)
        accent = settings.downbeat if onset == start - bar_offset else 0
        velocity = max(1, min(127, velocity + chord_offsets[onset] + accent))
        onset, off = warped[onset], warped[off]
        adjusted.append((onset, off, pitch, velocity))
    return adjusted


def apply_written(notes, generated, bars, role, timeline, ppq):
    """Warp written notes within their section, preserving ties across MIDI event boundaries."""
    movable = defaultdict(set)
    fixed = defaultdict(set)
    attacks = defaultdict(set)
    active_pitches = set()
    for onset, off, pitch, _ in notes:
        bar = timeline.bar_at(onset) - 1
        if bar in bars:
            _, _, section_end = bars[bar]
            movable[bar].add(onset)
            attacks[bar].add(onset)
            active_pitches.add(pitch)
            if off < section_end:
                movable[timeline.bar_at(off) - 1].add(off)
            else:
                fixed[timeline.bar_at(off) - 1].add(off)
        else:
            fixed[timeline.bar_at(off) - 1].add(off)
    # Preserve the order of a written note and an adjacent same-pitch generated note.
    for onset, off, pitch, _ in generated:
        if pitch in active_pitches:
            fixed[timeline.bar_at(onset) - 1].add(onset)
            fixed[timeline.bar_at(off) - 1].add(off)

    warped, dynamics = {}, {}
    for bar, ticks in movable.items():
        settings, anchors, _ = bars[bar]
        start = timeline.bar_ticks[bar]
        rng = Random(f"{settings.seed}:notes:{role}:{start}")
        warped.update(_warp_ticks(ticks, anchors | fixed[bar], start, settings, rng, ppq))
        for tick in sorted(attacks[bar]):
            dynamics[tick] = rng.randint(-settings.velocity, settings.velocity)
            if tick == start:
                dynamics[tick] += settings.downbeat
    return [(warped.get(onset, onset), warped.get(off, off), pitch,
             max(1, min(127, velocity + dynamics.get(onset, 0))))
            for onset, off, pitch, velocity in notes]


def fix_retriggers(tracks, selected, roles):
    if not isinstance(selected, list) or any(not isinstance(x, str) or x not in roles for x in selected):
        raise ValueError("retrigger_gap: use a list of instrument roles")
    if len(set(selected)) != len(selected):
        raise ValueError("retrigger_gap: each role may occur once")
    for role in selected:
        events = sorted(tracks.get(role, ()))
        last_for_pitch = {}
        for index, (onset, _, pitch, _) in enumerate(events):
            if pitch in last_for_pitch:
                previous = last_for_pitch[pitch]
                start, stop, _, velocity = events[previous]
                if stop >= onset:
                    if onset - start < 2:
                        raise ValueError(f"retrigger_gap.{role}: MIDI {pitch} needs two ticks between attacks for a one-tick gap")
                    events[previous] = (start, onset - 1, pitch, velocity)
            last_for_pitch[pitch] = index
        tracks[role] = events
