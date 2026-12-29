"""Split an append-only STATUS.md into a short current file plus monthly archives.

Usage (dry run by default; prints the plan as JSON):
    python status_archive.py <project_dir> [--keep 5]
    python status_archive.py <project_dir> --keep 5 --apply --backup-dir <backup_directory>

Rules:
- A section is a level-2 heading ("## ...") up to the next one. Preserve text, rebasing relative Markdown links one level.
- The first --keep dated sections (file order; the convention is newest on top) stay.
- Sections without a YYYY-MM-DD date in the heading never move; they are reported as undated.
  An undated heading after the kept range stops archiving: it and everything below stay
  (they may be subsections of a dated entry); the plan reports stopped_at_undated.
- Archived sections go to <project>/status/YYYY-MM.md. Re-running merges, never duplicates.
- STATUS.md ends with a generated "## 归档索引" section listing each archive month and titles.
- --apply refuses to write unless every original section survives exactly once.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import sys

INDEX_HEADING = '## 归档索引'
DATE = re.compile(r'(\d{4})-(\d{2})-(\d{2})')


def split_sections(text):
    """Return (preamble, [section_text, ...]); each section keeps its trailing newlines."""
    parts = [[]]
    for line, prose in markdown_lines(text):
        if prose and line.startswith('## '):
            parts.append([])
        parts[-1].append(line)
    sections = (''.join(lines) for lines in parts[1:])
    return ''.join(parts[0]), [part if part.endswith('\n') else part + '\n' for part in sections]


def heading(section):
    return section.split('\n', 1)[0][3:].strip()


def month_of(section):
    match = DATE.search(heading(section))
    return f'{match.group(1)}-{match.group(2)}' if match else None


def read(path):
    return path.read_text(encoding='utf-8-sig').replace('\r\n', '\n')


# Rebase only conventional inline link destinations. Leave literal examples,
# URL schemes, drive paths, root paths, queries and same-document anchors alone.
_INLINE = re.compile(
    r'(?P<code>(?P<ticks>`+).*?(?P=ticks))|'
    r'(?<!\\)(?P<prefix>\[[^\]\n]*\]\(\s*(?P<angle><)?)'
    r'(?P<target>(?![a-zA-Z][\w+.-]*:|[/\\#?])'
    r'(?(angle)[^<>\n]+(?=>)|(?:[^()\s<>]|\([^()\s]*\))+(?=[\s)])))')
_FENCE = re.compile(r'^ {0,3}(`{3,}|~{3,})')


def markdown_lines(text):
    """Yield original lines with a flag excluding fences and indented code."""
    fence = ''
    for line in text.splitlines(keepends=True):
        marker = _FENCE.match(line)
        if fence:
            if marker and marker[1].startswith(fence) and not line[marker.end():].strip():
                fence = ''
        elif marker:
            fence = marker[1]
        yield line, not (fence or marker or line.startswith(('    ', '\t')))


def archive_links(text):
    """Move Markdown one directory deeper without reading any link target."""
    def rebase(m):
        return m[0] if m['code'] else m['prefix'] + '../' + m['target']
    return ''.join(_INLINE.sub(rebase, line) if prose else line for line, prose in markdown_lines(text))


def plan(project, keep=5):
    project = Path(project)
    status = project / 'STATUS.md'
    original = read(status)
    preamble, sections = split_sections(original)
    sections = [s for s in sections if heading(s) != INDEX_HEADING[3:]]
    kept, moved, undated, dated_seen, stopped_at = [], {}, [], 0, None
    for section in sections:
        month = month_of(section)
        if stopped_at is not None:
            kept.append(section)
        elif month is None:
            kept.append(section); undated.append(heading(section))
            if dated_seen >= keep:
                # Undated headings inside the archive range may be subsections of a
                # dated entry. Stop here and leave the rest for a human to sort.
                stopped_at = heading(section)
        elif dated_seen < keep:
            kept.append(section); dated_seen += 1
        else:
            moved.setdefault(month, []).append(archive_links(section))
    archives = {}
    folder = project / 'status'
    months = set(moved) | ({p.stem for p in folder.glob('????-??.md')} if folder.is_dir() else set())
    for month in sorted(months, reverse=True):
        path = folder / f'{month}.md'
        old = split_sections(read(path))[1] if path.exists() else []
        merged = old + [s for s in moved.get(month, []) if s not in old]
        # Newest first, stable for equal dates.
        merged.sort(key=lambda s: (DATE.search(heading(s)) or DATE.search('0000-00-00')).group(0), reverse=True)
        archives[month] = merged
    title = (preamble.strip().splitlines() or ['# 项目'])[0].lstrip('# ').strip() or '项目'
    index = [INDEX_HEADING, '', '旧条目按月归档，正文保留，相对链接按目录调整。本节由 status_archive.py 生成。', '']
    for month, items in archives.items():
        names = '；'.join(heading(s)[11:].strip()[:40] or heading(s)[:40] for s in items[:12])
        more = f'；另 {len(items) - 12} 条' if len(items) > 12 else ''
        index.append(f'- [{month}](status/{month}.md)（{len(items)} 条）：{names}{more}')
    body = (preamble if preamble.endswith('\n') or not preamble else preamble + '\n') + ''.join(kept)
    # Never strip the last kept section: its trailing newlines are part of the verbatim text.
    gap = '' if body.endswith('\n\n') else ('\n' if body.endswith('\n') else '\n\n')
    new_status = body + gap + '\n'.join(index) + '\n' if archives else body
    rendered = {month: f'# {title} 归档 {month}\n\n' + ''.join(items) for month, items in archives.items()}
    # Verify: every original section appears exactly once across outputs.
    pool = [new_status] + list(rendered.values())
    expected = kept + [s for batch in moved.values() for s in batch]
    lost = [heading(s) for s in expected if sum(text.count(s) for text in pool) != 1]
    return {'status': status, 'new_status': new_status, 'archives': rendered, 'lost': lost,
            'summary': {'status_chars_before': len(original), 'status_chars_after': len(new_status),
                        'kept': [heading(s) for s in kept], 'undated_kept': undated,
                        'stopped_at_undated': stopped_at,
                        'moved': {m: [heading(s) for s in items] for m, items in moved.items()},
                        'archive_files': [f'status/{m}.md' for m in rendered], 'lost': lost}}


def apply(result, backup_dir):
    if result['lost']:
        raise SystemExit('校验失败，未写入：' + '；'.join(result['lost']))
    status = result['status']
    backup = Path(backup_dir); backup.mkdir(parents=True, exist_ok=True)
    shutil.copy2(status, backup / 'STATUS.md')
    folder = status.parent / 'status'
    if folder.is_dir():
        shutil.copytree(folder, backup / 'status', dirs_exist_ok=True)
    folder.mkdir(exist_ok=True)
    for month, text in result['archives'].items():
        (folder / f'{month}.md').write_text(text, encoding='utf-8', newline='\n')
    status.write_text(result['new_status'], encoding='utf-8', newline='\n')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('project'); parser.add_argument('--keep', type=int, default=5)
    parser.add_argument('--apply', action='store_true'); parser.add_argument('--backup-dir')
    args = parser.parse_args(argv)
    if args.keep < 1: parser.error('--keep 至少为 1')
    if args.apply and not args.backup_dir: parser.error('--apply 必须同时给 --backup-dir')
    result = plan(args.project, args.keep)
    if args.apply:
        apply(result, args.backup_dir)
    sys.stdout.reconfigure(encoding='utf-8')
    print(json.dumps({'applied': args.apply, **result['summary']}, ensure_ascii=False, indent=1))
    return 1 if result['lost'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
