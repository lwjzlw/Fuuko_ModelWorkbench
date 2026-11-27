"""Map compiled MIDI events to specific places to audition in an arrangement."""
from bisect import bisect_left, bisect_right
from itertools import groupby
from statistics import median

import music_compose


def _velocity(values):
    if not values:
        return None
    return {"min": min(values), "median": median(values), "max": max(values)}


def _section(tracks, start, end, timeline, index, name):
    first_bar, last_bar = timeline.bar_at(start), timeline.bar_at(end - 1)
    bars = last_bar - first_bar + 1
    velocities_by_bar = {}
    parts = {}
    for role, events in tracks.items():
        sounding = [event for event in events if event[0] < end and event[1] > start]
        if not sounding:
            continue
        attacks = [velocity for onset, _, _, velocity in sounding if onset >= start]
        pitches = [event[2] for event in sounding]
        parts[role] = {
            "attacks": len(attacks), "velocity": _velocity(attacks),
            "pitch_range": [min(pitches), max(pitches)],
        }
        for onset, _, _, velocity in sounding:
            if onset >= start:
                velocities_by_bar.setdefault(timeline.bar_at(onset), []).append(velocity)
    velocities = [value for row in velocities_by_bar.values() for value in row]
    medians = [(bar, median(row)) for bar, row in sorted(velocities_by_bar.items())]
    contour = None
    if medians:
        contour = {label: {"bar": bar, "median": value} for label, (bar, value) in
                   (("first", medians[0]), ("peak", max(medians, key=lambda pair: pair[1])),
                    ("last", medians[-1]))}
    return {
        "section": index + 1, "name": name,
        "bars": [first_bar, last_bar],
        "parts": parts, "attacks": len(velocities),
        "attacks_per_bar": round(len(velocities) / bars, 2),
        "velocity": _velocity(velocities),
        "bar_velocity": contour,
    }


def _pitch_sample(pitches):
    """An arbitrary MIDI chord may contain up to 128 simultaneous pitches."""
    return {"count": len(pitches), "pitches": sorted(pitches)[:8]}


def _controller_span(events, start, end):
    # Output events are in ascending time; the latest CC stays active until
    # the next event. A change on the first tick belongs to the new section.
    left = bisect_right(events, start, key=lambda event: event[0])
    right = bisect_left(events, end, key=lambda event: event[0])
    start_value = events[left - 1][1] if left else None
    end_value = events[right - 1][1] if right else None
    observed = [value for _, value in events[left:right]]
    if start_value is not None:
        observed.append(start_value)
    return {"start": start_value, "end": end_value,
            "min": min(observed, default=None), "max": max(observed, default=None)}


def _boundary(tracks, tick, timeline):
    bar = timeline.bar_at(tick)
    before_bar, after_bar = timeline.bar_ticks[bar - 2], timeline.bar_ticks[bar]
    parts = {}
    for role, events in tracks.items():
        before = [note for note in events if note[0] < tick and note[1] > before_bar]
        after = [note for note in events if note[0] < after_bar and note[1] > tick]
        if not before and not after:
            continue
        release = min(tick, max(note[1] for note in before)) if before else None
        attack = max(tick, min(note[0] for note in after)) if after else None
        held = {pitch for onset, end, pitch, _ in before if onset < tick < end}
        edge_chord = {note[2] for note in before if note[1] == release}
        next_chord = {note[2] for note in after if note[0] == attack}
        repeated = edge_chord & next_chord
        entry = {"status": "continues" if before and after else "enters" if after else "exits"}
        if release is not None:
            entry["rest_before_qn"] = (tick - release) / music_compose.PPQ
        if attack is not None:
            entry["rest_after_qn"] = (attack - tick) / music_compose.PPQ
        if held:
            entry["held"] = _pitch_sample(held)
        if repeated:
            entry["shared_edge_pitches"] = _pitch_sample(repeated)
        parts[role] = entry
    return {"bars": [bar - 1, bar], "at_bar": bar, "parts": parts}


def _boundary_cue(boundary):
    bars = boundary["bars"]
    parts = boundary["parts"]
    entering = [role for role, part in parts.items() if part["status"] == "enters"]
    exiting = [role for role, part in parts.items() if part["status"] == "exits"]
    changes = []
    if entering:
        changes.append("、".join(entering) + " 进入")
    if exiting:
        changes.append("、".join(exiting) + " 退出")
    if changes:
        if entering and exiting:
            question = "连听这两小节，比较齐奏切换与错开半拍交接，看哪种符合场景。"
        elif entering:
            question = "听新声部第一次起音和原有重拍的关系，比较当前入口与弱拍提前进入。"
        else:
            question = "听声部撤去后留下的空间，比较当前收束与多保留半拍的余音。"
        return {"bars": bars, "cue": "，".join(changes) + "。" + question}
    for role, part in parts.items():
        if part.get("held"):
            return {"bars": bars, "cue": f"{role} 有音跨过段线。听保持音越过段线的连贯程度，再决定延长、收短或重新起奏。"}
    for role, part in parts.items():
        if part.get("shared_edge_pitches"):
            return {"bars": bars, "cue": f"{role} 两句交接处重新奏出共同音。比较再次起音的清晰感与手写延音的连贯感。"}
    continuing = {role: part["rest_before_qn"] + part["rest_after_qn"]
                  for role, part in parts.items() if part["status"] == "continues"}
    if continuing:
        role = max(continuing, key=continuing.get)
        gap = continuing[role]
        if gap > 0:
            return {"bars": bars, "cue": f"{role} 两句间有 {gap:.3g} 个四分音符的空隙。听换气后新句的起拍，按需要提前或推迟进入。"}
    if not parts:
        return {"bars": bars, "cue": "段界两侧各一小节没有 MIDI 音符。试听音源尾响与下一次起音之间的留白。"}
    return {"bars": bars, "cue": "段线两侧连续奏音。连听两小节，留意新句的第一拍和主声部是否清楚。"}


def _pedal_cue(events, start, end, timeline, sounding):
    left = bisect_left(events, start, key=lambda event: event[0])
    right = bisect_left(events, end, key=lambda event: event[0])
    if end == timeline.total_ticks:
        right = len(events)  # The compiler may lift the pedal at the end of the piece.
    down = left > 0 and events[left - 1][1] >= 64
    changes = []
    for tick, value in events[left:right]:
        if down == (value >= 64):
            continue
        down = value >= 64
        if tick == timeline.total_ticks:
            position = "曲末"
        else:
            bar = timeline.bar_at(tick)
            beat = (tick - timeline.bar_ticks[bar-1]) / music_compose.PPQ
            position = f"第 {bar} 小节拍位 {beat:g} "
        changes.append(position + ("踩下" if down else "释放"))
        if len(changes) == 2:
            break
    if changes:
        return "、".join(changes) + "，听换和弦时前一和弦的余音。"
    if down and sounding:
        return "踏板持续踩下，听后续起音与前一音的叠加。"
    return None


def _section_cue(section, tracks, timeline, continuous):
    first_bar, last_bar = section["bars"]
    start, end = timeline.bar_ticks[first_bar-1], timeline.bar_ticks[last_bar]
    cues = []
    for role, lanes in section.get("controllers", {}).items():
        if role in section["parts"]:
            for key, question in (("cc1", "听持续音的音色怎样变化"), ("cc11", "听延音和音尾的强弱")):
                span = lanes.get(key)
                if span and span["min"] is not None and span["max"] > span["min"]:
                    cues.append(f"{role} 的 {key.upper()} 经过 {span['min']}–{span['max']}，{question}。")
        if "cc64" in lanes:
            pedal = _pedal_cue(continuous[role][64], start, end, timeline, role in section["parts"])
            if pedal:
                cues.append(f"{role} 的 CC64 {pedal}")
    if cues:
        return {"bars": [first_bar, last_bar], "cue": "".join(cues)}
    # A flat line can be appropriate for an ostinato. Offer a local comparison
    # that is meaningful on a pitched role with enough separate attack times.
    for role in ("flute", "piano", "strings", "guitar", "bass"):
        part = section["parts"].get(role)
        velocity = part["velocity"] if part else None
        if not velocity or velocity["max"] - velocity["min"] > 2:
            continue
        times = {event[0] for event in tracks[role]
                 if timeline.bar_ticks[first_bar-1] <= event[0] < timeline.bar_ticks[last_bar]}
        if len(times) >= 4:
            bar = timeline.bar_at(min(times))
            return {"bars": [bar, min(bar + 1, last_bar)],
                    "cue": f"{role} 此段起音力度集中在 {velocity['min']}–{velocity['max']}。若要突出句重音，可单独加强目标音，对照原有的均匀脉动。"}
    if not section["parts"]:
        return {"bars": [first_bar, last_bar], "cue": "本段全休。听上一段尾响消失以后，余下的空白是否符合场景时长。"}
    return None


def _even_attacks(pitched, start, end, record):
    for role, events in pitched.items():
        # Check a monophonic run of nine attacks with identical lengths and
        # spacings. Chord members sharing one onset don't inflate the count.
        window = []
        for onset, group in groupby(events, key=lambda note: note[0]):
            if onset >= end:
                break
            voices = list(group)
            if len(voices) != 1:
                window.clear()
                continue
            window.append(voices[0])
            window = window[-9:]
            if len(window) < 9 or window[-1][1] <= start:
                continue
            durations = {off - attack for attack, off, _, _ in window}
            spacings = {b[0] - a[0] for a, b in zip(window, window[1:])}
            velocities = [note[3] for note in window]
            if len(durations) == len(spacings) == 1 and max(velocities) - min(velocities) <= 2:
                record("even_attacks", window[0][0], window[-1][1], [role],
                       "连续九个音的时值、起音间隔相同，力度差至多 2。若是固定音型，可保留；若是叙事主句，试听目标拍的重音。",
                       velocity_range=[min(velocities), max(velocities)])


def _flute_phrases(flute, timeline, record):
    ppq = music_compose.PPQ
    phrase_start = phrase_end = None

    def check_breath():
        if phrase_start is None:
            return
        first, last = timeline.bar_at(phrase_start), timeline.bar_at(phrase_end - 1)
        # Measure the span in actual notated bars, including fractional ends
        # when the meter changes or a phrase starts halfway through a bar.
        def bar_fraction(tick, bar):
            left, right = timeline.bar_ticks[bar - 1:bar + 1]
            return bar - 1 + (tick - left) / (right - left)
        if bar_fraction(phrase_end, last) - bar_fraction(phrase_start, first) >= 3:
            record("flute_breath", phrase_start, phrase_end, ["flute"],
                   "长笛连续至少三小节未留出四分之一拍气口。试听分句处能否缩短一音，或把尾音交给另一轨。")

    for onset, off, pitch, _ in flute:
        if phrase_end is None or onset - phrase_end >= ppq // 4:
            check_breath()
            phrase_start, phrase_end = onset, off
        else:
            phrase_end = max(phrase_end, off)
        if pitch < 60 or pitch > 96:
            record("flute_register", onset, off, ["flute"],
                   "音高超出普通 C 调长笛常用的 C4–C7 范围。查当前音色映射并单独试听。", pitch=pitch)
    check_breath()


def _shared_register(pitched, start, end, record):
    minimum = music_compose.PPQ // 4
    # Include enough context to qualify a quarter-beat overlap split across pages.
    # The page boundaries also mark when to collect the roles audible on this page.
    changes = {start: [], end: []}
    for role, events in pitched.items():
        for onset, off, pitch, _ in events:
            if 48 <= pitch <= 72 and onset < end + minimum and off > start - minimum:
                changes.setdefault(max(onset, start - minimum), []).append((role, 1))
                changes.setdefault(min(off, end + minimum), []).append((role, -1))
    counts = {role: 0 for role in pitched}
    since = None
    involved = set()
    for tick, at_tick in sorted(changes.items()):
        for role, delta in at_tick:
            counts[role] += delta
        active = [role for role, count in counts.items() if count]
        if len(active) >= 4:
            if since is None:
                since = tick
            if start <= tick < end:
                involved.update(active)
        elif since is not None:
            if involved and tick - since >= minimum:
                record("shared_register", since, tick, [role for role in pitched if role in involved],
                       "这段时间持续有至少四个声部占用 C3–C5。单听主旋律，再与相关声部合听，比较错开节奏或抬高内声部的效果。")
            since = None
            involved.clear()


def _close_intervals(pitched, start, end, record):
    ppq = music_compose.PPQ
    # Intersect sorted, non-overlapping intervals for each pitch and role.
    # Looking up only the two target intervals avoids all note-pair products.
    by_pitch = {}
    for role, events in pitched.items():
        for onset, off, pitch, _ in events:
            if onset < end and off > start:
                by_pitch.setdefault(pitch, {}).setdefault(role, []).append((onset, off))
    for pitch, low_tracks in by_pitch.items():
        for interval in (1, 13):
            for high_role, highs in by_pitch.get(pitch + interval, {}).items():
                for low_role, lows in low_tracks.items():
                    if high_role == low_role:
                        continue
                    i = j = 0
                    while i < len(lows) and j < len(highs):
                        onset = max(lows[i][0], highs[j][0])
                        lo_end, hi_end = lows[i][1], highs[j][1]
                        stop = min(lo_end, hi_end)
                        if stop - onset >= ppq // 4:
                            record("close_interval", onset, stop, [low_role, high_role],
                                   "两个声部的小二度或小九度实际重叠至少四分之一拍。连听其准备与解决，再决定是否错开。",
                                   midi=[pitch, pitch + interval], semitones=interval)
                        if lo_end <= hi_end:
                            i += 1
                        if hi_end <= lo_end:
                            j += 1


def _arrangement_cues(tracks, timeline, start, end):
    ppq = music_compose.PPQ
    pitched = {role: events for role, events in tracks.items() if role not in ("drums", "percussion")}
    placements = {}

    def record(kind, tick, stop, roles, prompt, **details):
        if stop <= start or tick >= end:
            return
        tick, stop = max(tick, start), min(stop, end)
        bar = timeline.bar_at(tick)
        key = (kind, bar)
        if key in placements and tick >= placements[key][0]:
            return
        beat = (tick - timeline.bar_ticks[bar - 1]) / ppq
        placements[key] = tick, {"kind": kind, "bar": bar, "beat": beat,
                                 "duration_qn": (stop - tick) / ppq,
                                 "roles": roles, "cue": prompt, **details}

    _even_attacks(pitched, start, end, record)
    _flute_phrases(pitched.get("flute", []), timeline, record)
    _shared_register(pitched, start, end, record)
    _close_intervals(pitched, start, end, record)

    seen = {}
    cues = []
    for _, item in sorted(placements.values(), key=lambda placement: (placement[0], placement[1]["kind"])):
        kind = item["kind"]
        if seen.get(kind, 0) < 3:
            cues.append(item)
            seen[kind] = seen.get(kind, 0) + 1
    return cues


def review(score, *, start_section=1, limit=8):
    """Review up to eight sections. Page 2 starts with its incoming boundary."""
    if type(start_section) is not int or start_section < 1:
        raise ValueError("start_section must be a positive one-based section number")
    if type(limit) is not int or not 1 <= limit <= 8:
        raise ValueError("limit must be between 1 and 8 sections")
    from music_timing import Timeline
    timeline = Timeline.from_score(score)
    controllers = {}
    summary, tracks, markers, total = music_compose._compile(score, controllers=controllers, timeline=timeline)
    if start_section > len(markers):
        raise ValueError(f"start_section exceeds the score's {len(markers)} sections")
    continuous = {}
    for role, events in controllers.items():
        for tick, cc, value in events:
            continuous.setdefault(role, {}).setdefault(cc, []).append((tick, value))
    end_section = min(start_section - 1 + limit, len(markers))
    sections, boundaries, listen_at = [], [], []
    for index in range(start_section - 1, end_section):
        start, name = markers[index]
        end = markers[index + 1][0] if index + 1 < len(markers) else total
        section = _section(tracks, start, end, timeline, index, name)
        if continuous:
            section["controllers"] = {role: {f"cc{cc}": _controller_span(rows, start, end)
                                             for cc, rows in lanes.items()}
                                      for role, lanes in continuous.items()}
            expression = {role: lanes["cc11"] for role, lanes in section["controllers"].items() if "cc11" in lanes}
            if expression:
                section["expression_cc"] = expression
        sections.append(section)
        if index:
            boundary = _boundary(tracks, start, timeline)
            boundaries.append(boundary)
            listen_at.append(_boundary_cue(boundary))
        cue = _section_cue(section, tracks, timeline, continuous)
        if cue:
            listen_at.append(cue)
    if not listen_at:
        listen_at.append({"bars": sections[0]["bars"], "cue": "试听这一段的开头、乐句落点和句尾，比较主声部与伴奏的起音关系。"})
    return {
        "title": summary["title"], "total_sections": len(markers),
        "next_section": end_section + 1 if end_section < len(markers) else None,
        "sections": sections, "boundaries": boundaries, "listen_at": listen_at,
        "arrangement_cues": _arrangement_cues(tracks, timeline, markers[start_section-1][0], end),
        "reading": ("力度统计使用 MIDI 起音值。bar_velocity 给出有起音小节的首、峰、末三个小节和各自中位力度。"
                    "密度按每小节起音个数计，和弦按音符计数。controllers 记录 CC1、CC11、CC64 在段首、段末及本段的最低和最高已知值，null 表示此前尚未发出。"
                    "边界比较相邻两小节，空隙单位为四分音符。held 表示跨线保持，shared_edge_pitches 表示共同音重新起奏。"
                    "pitches 最多列 8 个，count 给出全部数量。arrangement_cues 每类最多给出本页三个小节位置，"
                    "依据记谱音长和声部音区定位，未计入踏板延音、音色与混响。请按场景试听。"),
    }
