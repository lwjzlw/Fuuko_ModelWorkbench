"""Phrase velocity, planned rests and voicing for symbolic score compilation."""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass


@dataclass(frozen=True)
class RoleExpression:
    ticks: tuple[int, ...]
    offsets: tuple[int, ...]
    breath_ticks: int
    nearest: bool

    def velocity(self, tick, original):
        """Interpolate MIDI velocity offsets at the note attack."""
        if not self.ticks:
            return original
        right = bisect_right(self.ticks, tick)
        if right == 0:
            offset = self.offsets[0]
        elif right == len(self.ticks):
            offset = self.offsets[-1]
        else:
            left = right - 1
            fraction = (tick - self.ticks[left]) / (self.ticks[right] - self.ticks[left])
            offset = self.offsets[left] + fraction * (self.offsets[right] - self.offsets[left])
        return max(1, min(127, original + round(offset)))


@dataclass(frozen=True)
class SectionExpression:
    start: int
    end: int
    roles: dict[str, RoleExpression]


def read_section(section, start, end, ppq, roles, location, grid):
    """Convert section-relative quarter notes to validated absolute ticks."""
    settings = section.get("expression", {})
    if not isinstance(settings, dict) or any(role not in roles for role in settings):
        raise ValueError(f"{location}.expression: expected an object keyed by instrument role")
    result = {}
    duration = (end - start) / ppq
    for role, controls in settings.items():
        where = f"{location}.expression.{role}"
        if not isinstance(controls, dict) or set(controls) - {"velocity_curve", "breath", "voice_leading"}:
            raise ValueError(f"{where}: use velocity_curve, breath or voice_leading")
        ticks, offsets = [], []
        if "velocity_curve" in controls:
            points = controls["velocity_curve"]
            if not isinstance(points, list) or not 1 <= len(points) <= 128:
                raise ValueError(f"{where}.velocity_curve: expected 1–128 [quarter note, offset] points")
            for index, point in enumerate(points):
                pos = f"{where}.velocity_curve[{index}]"
                if not isinstance(point, list) or len(point) != 2:
                    raise ValueError(f"{pos}: expected [quarter note, velocity offset]")
                tick = start + grid(point[0], 0, duration, pos)
                if ticks and tick <= ticks[-1]:
                    raise ValueError(f"{pos}: points must have strictly increasing times")
                offset = point[1]
                if type(offset) is not int or not -126 <= offset <= 126:
                    raise ValueError(f"{pos}: velocity offset must be an integer from -126 to 126")
                ticks.append(tick)
                offsets.append(offset)
        breath = grid(controls.get("breath", 0), 0, duration, where + ".breath")
        nearest = "voice_leading" in controls
        if nearest:
            if controls["voice_leading"] != "nearest":
                raise ValueError(f"{where}.voice_leading: expected 'nearest'")
            if role not in ("piano", "guitar", "strings") or role not in section.get("parts", {}):
                raise ValueError(f"{where}.voice_leading: choose an automatic piano, guitar or strings part")
        result[role] = RoleExpression(tuple(ticks), tuple(offsets), breath, nearest)
    return SectionExpression(start, end, result)


def nearest_voicing(tones, previous, register_base):
    """Choose a close inversion by voice movement, with common pitches retained on ties."""
    if not previous:
        return tones
    # A rotating close voicing supplies one candidate per inversion. Also retain
    # the original extended voicing so an added ninth can stay in its octave.
    pitch_classes = sorted({pitch % 12 for pitch in tones})
    candidates = {tuple(tones)}
    for index in range(len(pitch_classes)):
        shape = pitch_classes[index:] + [p + 12 for p in pitch_classes[:index]]
        for base in range(register_base - 12, register_base + 25, 12):
            pitches = tuple(base + pitch for pitch in shape)
            if pitches[0] >= register_base - 7 and pitches[-1] <= register_base + 28:
                candidates.add(pitches)

    def movement(candidate):
        if len(candidate) == len(previous):
            # Pair ordered voices so an apparent short move cannot use one old
            # voice twice. Changing chord size permits voice entry or exit.
            cost = sum(abs(old - new) for old, new in zip(previous, candidate))
        else:
            cost = (sum(min(abs(old - new) for old in previous) for new in candidate)
                    + sum(min(abs(old - new) for new in candidate) for old in previous))
        common = len(set(previous).intersection(candidate))
        center_shift = abs(sum(tones) - sum(candidate))
        return cost, -common, center_shift, candidate

    return min(candidates, key=movement)


def apply_phrasing(tracks, sections):
    """Apply note-on velocity and section-end breaks to written and generated notes."""
    starts = [s.start for s in sections]
    for role, notes in tracks.items():
        if not notes or not any(role in section.roles for section in sections):
            continue
        rests = [(section.end - setting.breath_ticks, section.end) for section in sections
                 if (setting := section.roles.get(role)) and setting.breath_ticks]
        rest_ends = [end for _, end in rests]
        phrased = []
        for start, end, pitch, velocity in notes:
            rest = bisect_right(rest_ends, start)
            if rest < len(rests):
                release, _ = rests[rest]
                if start >= release:
                    continue
                end = min(end, release)
            section = sections[bisect_right(starts, start) - 1]
            setting = section.roles.get(role)
            if setting:
                velocity = setting.velocity(start, velocity)
            phrased.append((start, end, pitch, velocity))
        tracks[role] = phrased
