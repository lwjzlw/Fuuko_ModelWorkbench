"""Shared bar grid and tempo events for score compilation, project timing and audition."""
from __future__ import annotations

from bisect import bisect_right

PPQ = 480


def _meter(value, where):
    from music_compose import _num
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError(f"{where}: use [numerator, denominator]")
    _num(value[0], 1, 16, where + "[0]", True)
    if type(value[1]) is not int or value[1] not in (2, 4, 8, 16):
        raise ValueError(f"{where}[1]: expected 2, 4, 8 or 16")
    return tuple(value)


class Timeline:
    """Ticks refer to quarter notes across all time signatures."""

    @classmethod
    def from_score(cls, score):
        from music_compose import _num
        if not isinstance(score, dict):
            raise ValueError("score: expected object")
        sections = score.get("sections")
        if not isinstance(sections, list) or not 1 <= len(sections) <= 128:
            raise ValueError("sections: expected 1–128 sections")
        bars = 0
        for i, section in enumerate(sections):
            chords = section.get("chords") if isinstance(section, dict) else None
            if not isinstance(chords, list) or not chords or bars + len(chords) > 512:
                raise ValueError(f"sections[{i}].chords: expected at least one bar, up to 512 bars total")
            bars += len(chords)
        return cls(bars, _meter(score.get("meter"), "meter"), _num(score.get("bpm"), 20, 300, "bpm"),
                   score.get("meter_changes", []), score.get("tempo_changes", []))

    def __init__(self, bars, initial_meter, bpm, meter_changes, tempo_changes):
        from music_compose import _num, _obj
        if not isinstance(meter_changes, list) or len(meter_changes) >= bars:
            raise ValueError("meter_changes: expected changes after the first bar")
        changes = {1: initial_meter}
        last_bar = 1
        for i, change in enumerate(meter_changes):
            loc = f"meter_changes[{i}]"
            _obj(change, ("bar", "meter"), loc)
            bar = _num(change.get("bar"), last_bar + 1, bars, loc + ".bar", True)
            changes[bar] = _meter(change.get("meter"), loc + ".meter")
            last_bar = bar
        self.meters, self.bar_ticks, self.signatures = [], [0], {}
        meter = initial_meter
        for bar in range(1, bars + 1):
            if bar in changes:
                meter = changes[bar]
                self.signatures[self.bar_ticks[-1]] = meter
            self.meters.append(meter)
            self.bar_ticks.append(self.bar_ticks[-1] + meter[0] * PPQ * 4 // meter[1])
        self.total_ticks = self.bar_ticks[-1]
        if not isinstance(tempo_changes, list) or len(tempo_changes) > 1024:
            raise ValueError("tempo_changes: expected up to 1024 control points")
        # MIDI tempo events store integer microseconds per quarter. REAPER follows
        # the same event sequence for a mapped score, including gradual changes.
        self.changed = bool(tempo_changes or meter_changes)
        tempos = {0: round(60_000_000 / bpm)}
        previous_tick, previous_bpm = 0, bpm
        for i, change in enumerate(tempo_changes):
            loc = f"tempo_changes[{i}]"
            _obj(change, ("bar", "beat", "bpm", "transition"), loc)
            tick = self.position(change.get("bar"), change.get("beat"), loc, allow_score_end=True)
            target = _num(change.get("bpm"), 20, 300, loc + ".bpm")
            transition = change.get("transition", "step")
            if transition not in ("linear", "step"):
                raise ValueError(f"{loc}: expected step or linear")
            if i == 0 and tick == 0 and target == bpm:
                continue
            if tick <= previous_tick:
                raise ValueError(f"{loc}: use step or linear and strictly increasing positions after the initial bpm")
            if transition == "linear" and target != previous_bpm:
                for at in range(previous_tick + PPQ // 8, tick, PPQ // 8):
                    frac = (at - previous_tick) / (tick - previous_tick)
                    tempos[at] = round(60_000_000 / (previous_bpm + frac * (target - previous_bpm)))
            tempos[tick] = round(60_000_000 / target)
            previous_tick, previous_bpm = tick, target
        self.tempos = tempos
        self._tempo_ticks = list(tempos)
        self._seconds = [0.0]
        self._initial_bpm = bpm
        for left, right in zip(self._tempo_ticks, self._tempo_ticks[1:]):
            self._seconds.append(self._seconds[-1] + (right - left) * tempos[left] / (PPQ * 1_000_000))

    def position(self, bar, beat, where, *, allow_score_end=False):
        from music_compose import _grid, _num
        _num(bar, 1, len(self.meters), where + ".bar", True)
        start, end = self.bar_ticks[bar - 1:bar + 1]
        last_tick = end if allow_score_end and end == self.total_ticks else end - 1
        return start + _grid(beat, 0, (last_tick - start) / PPQ, where + ".beat")

    def bar_at(self, tick):
        """One-based bar containing tick; the exclusive end returns the following bar."""
        return bisect_right(self.bar_ticks, tick)

    def tempo_us_at(self, tick):
        return self.tempos[self._tempo_ticks[bisect_right(self._tempo_ticks, tick) - 1]]

    def seconds_at(self, tick):
        if not self.changed:
            return tick / PPQ * 60 / self._initial_bpm
        index = bisect_right(self._tempo_ticks, tick) - 1
        start = self._tempo_ticks[index]
        return self._seconds[index] + (tick - start) * self.tempos[start] / (PPQ * 1_000_000)
