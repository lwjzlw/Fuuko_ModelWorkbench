"""STATUS.md 维护工具：单张状态卡、日期条目、旧卡折叠、助手日志归档和工作项索引。

所有写入命令默认只预览（打印 JSON 计划），加 --apply 才写，且 --apply 必须给 --backup-dir。

    python status_tool.py check <项目目录>
    python status_tool.py normalize <项目目录> [--apply --backup-dir D]   # 去掉批次标记、把多余“当前状态”卡折成日期快照
    python status_tool.py card <项目目录> --file card.md [--fold-old] [--apply ...]  # 整张替换唯一的“## 当前状态”卡
    python status_tool.py entry <项目目录> --file entry.md [--work-item MW-WI-001] [--apply ...]
    python status_tool.py archive-log <日志文件> [--keep 8] [--apply ...]  # 追加在底部的日志按月归档
    python status_tool.py index <项目目录> [--apply]                     # 生成 status/INDEX.md

约定：状态卡是唯一以“## 当前状态”开头的二级标题，放在标题和日期条目之间，就地替换；
条目标题写成“## YYYY-MM-DD 主题”，新的在上；条目里可写一行“工作项：MW-WI-xxx”。
按月归档仍用 status_archive.py（本工具的 normalize 会先解除它遇到多张卡时的停顿）。
归档时按目录调整相对链接。状态卡正文逐字保留：除批次标记行（<!-- name:start/end -->）和折叠时补的日期标题外不改写内容，
写入前核对“非空行多重集合”不丢不增。
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import shutil
import sys

import status_archive as sa

CARD = '当前状态'
MARKER = re.compile(r'^<!-- [\w.-]+:(?:start|end) -->\s*$')
DATE = re.compile(r'(\d{4})-(\d{2})-(\d{2})')
WORK_ITEM_LINE = re.compile(r'^工作项[：:]\s*(.+)$', re.M)
WORK_ITEM_ID = re.compile(r'MW-WI-\d{3}')
INDEX_FILE = 'status/INDEX.md'
CLASSIFICATION_FILE = 'status/work_items.json'


def read(path):
    return Path(path).read_text(encoding='utf-8-sig').replace('\r\n', '\n')


def content_lines(*texts):
    """Non-blank, non-marker lines; the verbatim-preservation fingerprint."""
    counter = Counter()
    for text in texts:
        counter.update(line.rstrip() for line in text.split('\n') if line.strip() and not MARKER.match(line))
    return counter


def is_card(section):
    return sa.heading(section).startswith(CARD)


def card_date(section):
    match = DATE.search(sa.heading(section))
    if match: return match.group(0)
    for line in [l for l in section.split('\n')[1:] if l.strip()][:3]:
        if line.startswith(('更新', '更新时间')) and DATE.search(line):
            return DATE.search(line).group(0)
    return None


def join(preamble, sections):
    body = preamble if not preamble or preamble.endswith('\n') else preamble + '\n'
    return body + ''.join(s if s.endswith('\n') else s + '\n' for s in sections)


def normalize_text(text):
    """Strip batch markers, reattach orphan lines to their card, fold extra cards into dated snapshots."""
    preamble, sections = sa.split_sections(text)
    # A start marker near the end of a section owns the following lines up to the next heading.
    carried, fixed = '', []
    for section in sections:
        lines = section.split('\n')
        head, rest = lines[0], lines[1:]
        rest = ([''] + [l for l in carried.split('\n') if l.strip()] if carried.strip() else []) + rest
        carried = ''
        start = next((i for i, l in enumerate(rest) if MARKER.match(l) and l.rstrip().endswith(':start -->')), None)
        if start is not None:
            carried = '\n'.join(rest[start + 1:])
            rest = rest[:start]
        rest = [l for l in rest if not MARKER.match(l)]
        fixed.append('\n'.join([head] + rest).rstrip('\n') + '\n\n')
    pre_lines = preamble.split('\n')
    start = next((i for i, l in enumerate(pre_lines) if MARKER.match(l) and l.rstrip().endswith(':start -->')), None)
    if start is not None and fixed:
        moved = [l for l in pre_lines[start + 1:] if l.strip() and not MARKER.match(l)]
        pre_lines = pre_lines[:start]
        if moved:
            head, _, rest = fixed[0].partition('\n')
            fixed[0] = head + '\n\n' + '\n'.join(moved) + '\n' + rest
    preamble = '\n'.join(l for l in pre_lines if not MARKER.match(l)).rstrip('\n') + '\n\n' if preamble.strip() else ''
    # The first card stays the card; later cards become dated snapshot entries.
    folded, undated_cards, rebuilt, seen_card = [], [], [], False
    for section in fixed:
        if is_card(section):
            if seen_card:
                date = card_date(section)
                if date is None:
                    undated_cards.append(sa.heading(section))
                else:
                    title = sa.heading(section)[len(CARD):].lstrip('：: ') or '（无标题）'
                    section = f'## {date} 状态快照：{title}\n' + section.partition('\n')[2]
                    folded.append(sa.heading(section))
            seen_card = True
        rebuilt.append(section)
    new = join(preamble, rebuilt)
    return new, {'folded_cards': folded, 'undated_cards': undated_cards,
                 'markers_removed': sum(1 for l in text.split('\n') if MARKER.match(l))}


def verify_same_content(before_texts, after_texts, allowed_new=()):
    before, after = content_lines(*before_texts), content_lines(*after_texts)
    for line in allowed_new:
        if after[line]: after[line] -= 1
    before_only, after_only = before - after, after - before
    return {'missing': list(before_only.elements())[:20], 'added': list(after_only.elements())[:20]}


def check(project, max_card=3500, max_status=20000):
    text = read(Path(project) / 'STATUS.md')
    preamble, sections = sa.split_sections(text)
    cards = [s for s in sections if is_card(s)]
    dated = [s for s in sections if sa.month_of(s)]
    undated = [sa.heading(s) for s in sections if not sa.month_of(s) and not is_card(s)
               and sa.heading(s) != sa.INDEX_HEADING[3:]]
    problems = []
    if len(cards) != 1: problems.append(f'“当前状态”卡应为 1 张，现有 {len(cards)} 张')
    if cards and len(cards[0]) > max_card: problems.append(f'状态卡 {len(cards[0])} 字符，超过 {max_card}')
    if cards and sections.index(cards[0]) != 0: problems.append('状态卡不在第一个二级标题位置')
    if len(text) > max_status: problems.append(f'STATUS.md {len(text)} 字符，超过 {max_status}，可运行 status_archive.py')
    if any(MARKER.match(l) for l in text.split('\n')): problems.append('含批次标记行，可运行 normalize')
    if undated: problems.append('有无日期标题：' + '；'.join(undated[:5]))
    return {'status_chars': len(text), 'cards': [sa.heading(s) for s in cards],
            'card_chars': len(cards[0]) if cards else 0, 'dated_entries': len(dated),
            'undated': undated, 'problems': problems, 'ok': not problems}


def replace_card(text, body, title='', fold_old=False):
    preamble, sections = sa.split_sections(text)
    cards = [i for i, s in enumerate(sections) if is_card(s)]
    if len(cards) > 1: raise SystemExit('有多张“当前状态”卡，先运行 normalize')
    body = body.replace('\r\n', '\n').strip('\n')
    if body.startswith('## '):
        first, _, rest = body.partition('\n')
        if not first[3:].strip().startswith(CARD): raise SystemExit('卡片文件的标题必须以“## 当前状态”开头')
        section = first + '\n' + rest.rstrip('\n') + '\n\n'
    else:
        section = f'## {CARD}' + (f'：{title}' if title else '') + '\n\n' + body + '\n\n'
    old = sections[cards[0]] if cards else None
    if cards: sections[cards[0]] = section
    else: sections.insert(0, section)
    if fold_old and old:
        # Keep the replaced card as a dated snapshot entry right below the new card.
        date = card_date(old)
        if date is None: raise SystemExit('旧卡没有日期，无法折成快照；去掉 --fold-old 或先补“更新：YYYY-MM-DD”行')
        name = sa.heading(old)[len(CARD):].lstrip('：: ') or '（无标题）'
        sections.insert(cards[0] + 1, f'## {date} 状态快照：{name}\n' + old.partition('\n')[2])
    return join(preamble, sections), old


def insert_entry(text, entry, work_item=''):
    entry = entry.replace('\r\n', '\n').strip('\n')
    if not re.match(r'## \d{4}-\d{2}-\d{2} ', entry): raise SystemExit('条目必须以“## YYYY-MM-DD 主题”开头')
    if work_item:
        if not WORK_ITEM_ID.fullmatch(work_item): raise SystemExit('工作项 ID 形如 MW-WI-001')
        if not WORK_ITEM_LINE.search(entry):
            head, _, rest = entry.partition('\n')
            entry = head + '\n\n工作项：' + work_item + '\n' + rest
    preamble, sections = sa.split_sections(text)
    position = next((i + 1 for i, s in enumerate(sections) if is_card(s)), 0)
    sections.insert(position, entry + '\n\n')
    return join(preamble, sections)


def archive_log(path, keep=8):
    """Bottom-appended logs: keep the newest `keep` dated sections in place, move older ones by month."""
    path = Path(path)
    original = read(path)
    preamble, sections = sa.split_sections(original)
    dated = sorted(((sa.DATE.search(sa.heading(s)).group(0), i) for i, s in enumerate(sections) if sa.month_of(s)), reverse=True)
    keep_ids = {i for _, i in dated[:keep]}
    folder = path.parent / 'archive'
    moved, kept = {}, []
    for i, section in enumerate(sections):
        if sa.month_of(section) and i not in keep_ids:
            moved.setdefault(sa.month_of(section), []).append(sa.archive_links(section))
        else:
            kept.append(section)
    archives = {}
    for month, items in moved.items():
        target = folder / f'{path.stem}-{month}.md'
        old = sa.split_sections(read(target))[1] if target.exists() else []
        merged = old + [s for s in items if s not in old]
        merged.sort(key=lambda s: sa.DATE.search(sa.heading(s)).group(0))
        archives[target] = f'# {path.stem} 归档 {month}\n\n' + ''.join(merged)
    note = (f'> 较早条目按月归档在 archive/{path.stem}-YYYY-MM.md（status_tool.py archive-log 生成）。\n\n'
            if archives else '')
    if note and f'archive/{path.stem}-YYYY-MM.md（status_tool.py archive-log 生成）' not in preamble:
        preamble = preamble.rstrip('\n') + '\n\n' + note
    new = join(preamble, kept)
    pool = [new] + list(archives.values())
    expected = kept + [s for batch in moved.values() for s in batch]
    lost = [sa.heading(s) for s in expected if sum(t.count(s) for t in pool) != 1]
    return {'path': path, 'new': new, 'archives': archives, 'lost': lost,
            'summary': {'chars_before': len(original), 'chars_after': len(new),
                        'kept': [sa.heading(s) for s in kept],
                        'moved': {m: len(v) for m, v in moved.items()},
                        'archive_files': [str(p) for p in archives], 'lost': lost}}


def _entries(project):
    """(source, file, heading, work_items_from_tags) for STATUS, monthly archives and agent logs."""
    project = Path(project)
    files = [('status', project / 'STATUS.md')] + [('status', p) for p in sorted((project / 'status').glob('????-??.md'))]
    records = project / 'agent_records'
    if records.is_dir():
        for log in sorted(records.glob('工作日志_*.md')):
            files.append((log.stem, log))
            files += [(log.stem, p) for p in sorted((records / 'archive').glob(log.stem + '-????-??.md'))]
    for source, path in files:
        if not path.exists(): continue
        content = ''.join(line for line, prose in sa.markdown_lines(read(path)) if prose)
        if source != 'status':
            # Some append-only logs used dated H3 entries. Index them without
            # promoting every subheading or changing the archival boundary.
            content = re.sub(r'(?m)^### (?=\d{4}-\d{2}-\d{2}(?:\s|$))', '## ', content)
        for section in sa.split_sections(content)[1]:
            tags = WORK_ITEM_LINE.search(section)
            yield source, path, sa.heading(section), WORK_ITEM_ID.findall(tags.group(1)) if tags else []


def build_index(project):
    project = Path(project)
    data = json.loads(read(project / CLASSIFICATION_FILE)) if (project / CLASSIFICATION_FILE).exists() else {}
    items = {w['id']: w for w in data.get('work_items', [])}
    assigned = {(e['source'], e['heading']): e['work_items'] for e in data.get('entries', [])}
    groups, unassigned = {}, []
    for source, path, heading, tags in _entries(project):
        if heading == sa.INDEX_HEADING[3:] or heading.startswith(CARD): continue
        ids = tags or assigned.get((source, heading), [])
        rel = path.relative_to(project).as_posix()
        if not ids: unassigned.append((rel, heading)); continue
        for primary, wid in enumerate(ids[:3]):
            groups.setdefault(wid, []).append((heading, rel, primary == 0))
    lines = ['# 工作项索引', '',
             '按工作项查 STATUS、月度归档和助手日志里的条目；由 `python status_tool.py index . --apply` 生成，'
             f'旧条目归属来自 `{CLASSIFICATION_FILE}`，新条目用正文里的“工作项：MW-WI-xxx”行。★ 为主要归属。', '']
    order = sorted(groups, key=lambda wid: (wid not in items, wid))
    for wid in order:
        item = items.get(wid, {'title': '（未登记的工作项）'})
        entries = sorted(groups[wid], key=lambda e: (DATE.search(e[0]) or DATE.search('0000-00-00')).group(0), reverse=True)
        lines += [f'## {wid} {item["title"]}' + ('（已退役，仅作批次标签）' if item.get('retired') else ''), '']
        if item.get('renamed_from'): lines += [f'原名：{item["renamed_from"]}', '']
        if item.get('note'): lines += [item['note'], '']
        if item.get('progress'): lines += [item['progress'], '']
        for heading, rel, primary in entries:
            lines.append(f'- {"★ " if primary else ""}{heading} · [{rel}](../{rel})')
        lines.append('')
    if unassigned:
        lines += ['## 未归类', '']
        lines += [f'- {heading} · [{rel}](../{rel})' for rel, heading in unassigned]
        lines.append('')
    return '\n'.join(lines), {'work_items': len(groups), 'unassigned': len(unassigned)}


def _write(path, text, backup_dir, root):
    path = Path(path)
    if path.exists():
        target = Path(backup_dir) / path.resolve().relative_to(Path(root).resolve())
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists(): shutil.copy2(path, target)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8', newline='\n')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('check', 'normalize', 'card', 'entry', 'archive-log', 'index'):
        p = sub.add_parser(name)
        p.add_argument('target')
        p.add_argument('--apply', action='store_true')
        p.add_argument('--backup-dir')
        if name in ('card', 'entry'): p.add_argument('--file', required=True)
        if name == 'card':
            p.add_argument('--title', default='')
            p.add_argument('--fold-old', action='store_true', help='把被替换的旧卡保留为卡下方的日期快照条目')
        if name == 'entry': p.add_argument('--work-item', default='')
        if name == 'archive-log': p.add_argument('--keep', type=int, default=8)
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding='utf-8')
    if args.apply and args.command != 'index' and not args.backup_dir:
        parser.error('--apply 必须同时给 --backup-dir')
    target = Path(args.target)
    report = {'command': args.command, 'applied': args.apply}
    if args.command == 'check':
        report.update(check(target)); print(json.dumps(report, ensure_ascii=False, indent=1))
        return 0 if report['ok'] else 1
    if args.command == 'archive-log':
        result = archive_log(target, args.keep)
        if result['lost']: raise SystemExit('校验失败，未写入：' + '；'.join(result['lost']))
        if args.apply:
            for path, text in result['archives'].items(): _write(path, text, args.backup_dir, target.parent)
            _write(target, result['new'], args.backup_dir, target.parent)
        report.update(result['summary'])
        print(json.dumps(report, ensure_ascii=False, indent=1)); return 0
    if args.command == 'index':
        text, summary = build_index(target)
        if args.apply: (target / INDEX_FILE).parent.mkdir(exist_ok=True); (target / INDEX_FILE).write_text(text, encoding='utf-8', newline='\n')
        report.update(summary); print(json.dumps(report, ensure_ascii=False, indent=1)); return 0
    status = target / 'STATUS.md'
    original = read(status)
    if args.command == 'normalize':
        new, summary = normalize_text(original)
        allowed = [f'## {h}' for h in summary['folded_cards']]
        diff = verify_same_content([original], [new], allowed)
        # Folded headings replace the old card headings; account for that one-for-one swap.
        old_heads = Counter(l for l in diff['missing'] if l.startswith(f'## {CARD}'))
        diff['missing'] = [l for l in diff['missing'] if not l.startswith(f'## {CARD}')]
        if sum(old_heads.values()) != len(summary['folded_cards']) or diff['missing'] or diff['added']:
            raise SystemExit('逐字校验失败，未写入：' + json.dumps(diff, ensure_ascii=False))
        report.update(summary)
    elif args.command == 'card':
        new, old = replace_card(original, read(args.file), args.title, args.fold_old)
        report['old_card_chars'] = len(old or '')
        report['new_card_chars'] = len(sa.split_sections(new)[1][0])
    else:
        new = insert_entry(original, read(args.file), args.work_item)
    report.update({'status_chars_before': len(original), 'status_chars_after': len(new)})
    if args.apply: _write(status, new, args.backup_dir, target)
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
