"""Read the compiled score and ask an optional local music21 interpreter for harmonic evidence."""
from __future__ import annotations
if __name__ == '__main__':  # run by path: the other module folders (see mw_paths.py) become importable
    import sys as _sys, pathlib as _pathlib; _sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
    import mw_paths  # noqa: E402,F401

from collections import Counter, defaultdict
from importlib import metadata
import json
import os
from pathlib import Path
import subprocess
import sys


MUSIC21_VERSION = '10.5.2'
ENV_PYTHON = 'FUUKO_MUSIC21_PYTHON'
PITCH_NAMES = ('C', 'Db', 'D', 'Eb', 'E', 'F', 'F#', 'G', 'Ab', 'A', 'Bb', 'B')


def _interpreter():
    override = os.environ.get(ENV_PYTHON)
    if override:
        executable = Path(override)
        if executable.is_absolute() and executable.is_file():
            return executable
        raise ValueError(f'{ENV_PYTHON} 需要指向已安装 music21 的 Python 可执行文件的绝对路径。')
    try:
        if metadata.version('music21') == MUSIC21_VERSION:
            return Path(sys.executable)
    except metadata.PackageNotFoundError:
        pass
    # A separate interpreter with music21, configured per machine in local_settings.json.
    import local_settings
    path = local_settings.interpreter('music21_python')
    if path is not None and path.is_absolute() and path.is_file():
        return path
    raise ValueError(f'请在独立 Python 环境安装 music21=={MUSIC21_VERSION}，再用 {ENV_PYTHON} 指定解释器。')


def _bar_evidence(notes, first, end):
    distribution = Counter()
    changes = defaultdict(Counter)
    for start, stop, pitch, _ in notes:
        left, right = max(first, start), min(end, stop)
        if right <= left:
            continue
        distribution[pitch % 12] += right - left
        changes[left][pitch] += 1
        changes[right][pitch] -= 1
    active = Counter()
    longest = (0, (), 0)
    first_bass = None
    previous_start, previous_pitches = first, ()
    # Record the longest uninterrupted sounding set. Unisons from different
    # roles must both end before their pitch disappears from the set.
    for tick in sorted(changes):
        active.update(changes[tick])
        pitches = tuple(sorted(p for p, count in active.items() if count > 0))
        if pitches == previous_pitches:
            continue
        duration = tick - previous_start
        if previous_pitches and duration > longest[0]:
            longest = duration, previous_pitches, previous_start - first
        if pitches and first_bass is None:
            first_bass = pitches[0]
        previous_start, previous_pitches = tick, pitches
    return distribution, longest, first_bass


def _evidence(score, start_bar, limit):
    import music_compose

    timeline = music_compose.Timeline.from_score(score)
    summary, tracks, _, _ = music_compose._compile(score, timeline=timeline)
    bars = summary['bars']
    if type(start_bar) is not int or not 1 <= start_bar <= bars:
        raise ValueError(f'start_bar 应在 1 到 {bars} 之间。')
    if type(limit) is not int or not 1 <= limit <= 16:
        raise ValueError('limit 应在 1 到 16 之间。')
    excluded = {'drums', 'percussion'}
    notes = [note for role, events in tracks.items() if role not in excluded for note in events]
    distribution = [0] * 12
    for start, end, pitch, _ in notes:
        distribution[pitch % 12] += end - start
    chord_symbols = [symbol for section in score['sections'] for symbol in section['chords']]
    end_bar = min(start_bar + limit - 1, bars)
    rows = []

    def describe(notes_in_bar, first, end, symbol):
        weights, (duration, pitches, onset), bass = _bar_evidence(notes_in_bar, first, end)
        declared = music_compose._chord(symbol, 'harmony') if symbol is not None else None
        observed = set(weights)
        expected = None
        if declared:
            root, intervals, bass_class = declared
            expected = {(root + interval) % 12 for interval in intervals} | {bass_class}
        return {
            'score_symbol': symbol,
            'sounding_pitch_classes': [PITCH_NAMES[i] for i in sorted(observed)],
            'missing_declared_pitches': None if expected is None else [PITCH_NAMES[i] for i in sorted(expected - observed)],
            'additional_pitches': None if expected is None else [PITCH_NAMES[i] for i in sorted(observed - expected)],
            'lowest_at_first_sound_midi': bass,
            'longest_sonority': {'offset_quarters': onset / music_compose.PPQ,
                                 'duration_quarters': duration / music_compose.PPQ,
                                 'midi': list(pitches)} if pitches else None,
        }

    for bar in range(start_bar, end_bar + 1):
        first, end = timeline.bar_ticks[bar - 1:bar + 1]
        in_bar = [n for n in notes if n[0] < end and n[1] > first]
        segments = music_compose.chord_segments(chord_symbols[bar - 1], end - first, f'bar {bar}')
        row = describe(in_bar, first, end, segments[0][2] if len(segments) == 1 else None)
        row['bar'] = bar
        if len(segments) > 1:
            row['chord_segments'] = [
                {**describe(in_bar, first + offset, first + offset + duration, symbol),
                 'beat': offset / music_compose.PPQ, 'length': duration / music_compose.PPQ}
                for offset, duration, symbol in segments]
        rows.append(row)
    return {'title': summary['title'], 'total_bars': bars, 'next_bar': end_bar + 1 if end_bar < bars else None,
            'pitched_roles': [role for role in tracks if role not in excluded],
            'excluded_roles': [role for role in tracks if role in excluded],
            'pitched_notes': len(notes), 'distribution': distribution, 'bars': rows}


def _interpret(data):
    from music21 import analysis, chord, note, pitch as m21_pitch, stream

    installed = metadata.version('music21')
    if installed != MUSIC21_VERSION:
        raise ValueError(f'需要 music21=={MUSIC21_VERSION}，当前环境是 {installed}。')
    weights = data.pop('distribution')
    distinct = sum(weight > 0 for weight in weights)
    candidates = []
    if distinct >= 3 and len(set(weights)) > 1:
        # Krumhansl-Schmuckler uses duration-weighted pitch-class counts. One
        # note per weighted class is equivalent to analyzing all of the events
        # for this algorithm, irrespective of transposition by octaves.
        aggregate = stream.Stream()
        for pc, weight in enumerate(weights):
            if weight:
                element = note.Note(60 + pc)
                element.quarterLength = weight
                aggregate.append(element)
        inferred = analysis.discrete.KrumhanslSchmuckler().getSolution(aggregate)
        for key in [inferred, *inferred.alternateInterpretations][:3]:
            candidates.append({'tonic': key.tonic.name.replace('-', 'b'), 'mode': key.mode,
                               'correlation': round(key.correlationCoefficient, 5)})
    names = {}
    for bar in data['bars']:
        for row in (bar, *bar.get('chord_segments', [])):
            sonority = row['longest_sonority']
            if sonority:
                pitches = sonority['midi']
                # Chord() tries enharmonic spellings of every integer note.
                # Octave doublings can turn a dense, valid MIDI chord into a
                # 40-second timeout. Retain each class's lowest note for naming.
                lowest = {}
                for pitch in pitches:
                    lowest.setdefault(pitch % 12, pitch)
                representatives = tuple(lowest.values())
                if representatives not in names:
                    name = None
                    if len(representatives) >= 3:
                        # Integer inputs below 12 mean pitch classes to music21
                        # and would be moved up into octave 4. Preserve MIDI bass.
                        harmony = chord.Chord([m21_pitch.Pitch(midi=p) for p in representatives])
                        harmony.simplifyEnharmonics(inPlace=True)
                        name = harmony.pitchedCommonName
                    names[representatives] = name
                sonority['name'] = names[representatives]
                if len(pitches) > 24:
                    sonority.pop('midi')
                    sonority.update(midi_count=len(pitches), midi_range=[pitches[0], pitches[-1]],
                                    lowest_midi_per_pitch_class=list(representatives))
    data.update(music21_version=installed, key_method='Krumhansl-Schmuckler', key_scope='whole_score',
                distinct_pitch_classes=distinct, key_candidates=candidates,
                interpretation=('调性候选按所有有音高声部的音符时值计算，相关系数描述轮廓相似度。少于三个音级或十二音级等时不列候选。'
                                '每小节的音级集合含旋律、经过音与跨小节延音。与标注的差异可作复听线索。'
                                'longest_sonority 是本小节保持最久的一组同时发声音，持平时取较早者。'
                                '有三个不同音级时才命名。音名采用 MIDI 推断的等音拼写。'
                                '时值依据 MIDI 音符，踏板及音源释放尾音请另行试听。多和弦小节按 chord_segments 比对。'
                                '同时超过 24 个音高时给出完整音高数量、范围及每个音级的最低音。'))
    # Keep even a page of many small chord changes readable by all hosts.
    # next_bar always names the first undisplayed bar, including on the last page.
    while len(data['bars']) > 1 and len(json.dumps(data, ensure_ascii=False)) > 55_000:
        data['next_bar'] = data['bars'].pop()['bar']
    return data


def analyze(score, *, start_bar=1, limit=8):
    """Public read-only API. Results page by bar; the key always covers the full score."""
    evidence = _evidence(score, start_bar, limit)
    executable = _interpreter()
    try:
        result = subprocess.run([str(executable), '-I', '-B', '-X', 'utf8', str(Path(__file__).resolve()), '--worker'],
                                input=json.dumps(evidence, ensure_ascii=True), capture_output=True, encoding='utf-8',
                                timeout=40, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError('music21 本机分析超过 40 秒。') from exc
    if result.returncode:
        raise RuntimeError((result.stderr or 'music21 子进程未完成。').strip()[-600:])
    return json.loads(result.stdout)


if __name__ == '__main__' and sys.argv[1:] == ['--worker']:
    try:
        print(json.dumps(_interpret(json.load(sys.stdin)), ensure_ascii=True, allow_nan=False))
    except (ImportError, ValueError, metadata.PackageNotFoundError) as failure:
        print(f'music21: {failure}', file=sys.stderr)
        sys.exit(1)
