"""Compile modulation, expression and sustain pedal lanes for MIDI and REAPER."""


def _ramp(left_tick, left_value, right_tick, right_value):
    """Emit the first tick at each new 7-bit value. No sampling-rate dependence."""
    distance = right_tick - left_tick
    steps = abs(right_value - left_value)
    sign = 1 if right_value > left_value else -1
    # When two steps fall on one MIDI tick, only its final value is observable.
    by_tick = {}
    for step in range(1, steps + 1):
        denominator = 2 * steps
        position = ((2 * step - 1) * distance + denominator - 1) // denominator
        by_tick[left_tick + position] = left_value + sign * step
    return by_tick.items()


def _lane(points, name, control, timeline):
    from music_compose import _num, _obj
    if not isinstance(points, list) or not 1 <= len(points) <= 256:
        raise ValueError(f"{name}: expected 1–256 control points")
    previous = None
    for index, point in enumerate(points):
        where = f"{name}[{index}]"
        _obj(point, ("bar", "beat", "value"), where)
        tick = timeline.position(point.get("bar"), point.get("beat"), where)
        value = _num(point.get("value"), 0, 127, where + ".value", True)
        if previous is not None and tick <= previous[0]:
            raise ValueError(f"{where}: expected distinct control points in time order")
        if previous is None or control == 64:
            yield tick, control, value
        else:
            for at, val in _ramp(*previous, tick, value):
                yield at, control, val
        previous = tick, value
    if control == 64 and previous[1] >= 64:
        yield timeline.total_ticks, 64, 0


def compile_controllers(score, timeline):
    from music_compose import ROLES, _obj
    aliases = _obj(score.get("expression_cc", {}), ROLES, "expression_cc")
    mapped = _obj(score.get("controllers", {}), ROLES, "controllers")
    supported = {"cc1": 1, "cc11": 11, "cc64": 64}
    result = {}
    for role in ROLES:
        lanes = dict(_obj(mapped.get(role, {}), supported, f"controllers.{role}"))
        if role in aliases:
            if "cc11" in lanes:
                raise ValueError(f"controllers.{role}.cc11: also specified by expression_cc")
            lanes["cc11"] = aliases[role]
        if lanes:
            result[role] = sorted(event for name, points in lanes.items() for event in
                                  _lane(points, f"controllers.{role}.{name}", supported[name], timeline))
    return result


def compile_cc(score, bars, ppq):
    """Legacy CC11-only view used by callers comparing expression envelopes."""
    from music_timing import PPQ, Timeline
    timeline = Timeline.from_score(score)
    if len(timeline.meters) != bars or ppq != PPQ:
        raise ValueError("CC11 grid must match the score")
    return {role: [(t, v) for t, cc, v in events if cc == 11]
            for role, events in compile_controllers(score, timeline).items() if any(cc == 11 for _, cc, _ in events)}
