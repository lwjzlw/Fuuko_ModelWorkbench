"""Local work reviews. Match immutable evidence, leave the original editable fields intact."""
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path

# Optional, machine-local data. Never load a file from a chat's working directory.
REVIEW_FILE = Path(__file__).resolve().parents[2] / 'work' / 'local-work-reviews' / 'current.json'
OUTCOMES = {
    'expired': ('已过期', None), 'idle': ('长期未更新', None), 'past': ('已过窗口', None),
    'declined': ('旧方案未采用', None), 'observe': ('复现时再查', None),
    'record': ('有成果', None), 'answer': ('已有答复', None), 'later': ('已有后续', None),
    'limited': ('成果有局限', None), 'stage': ('阶段成果', None), 'stopped': ('已叫停', None),
    'old': ('旧稿', None), 'sample': ('历史记录', None),
    'resume': ('接续中断', 'you'), 'todo': ('待跟进', 'you'), 'trial': ('待实测', 'verify'),
    'review': ('待审阅', 'review'), 'permission': ('待授权', 'user'), 'choice': ('待决定', 'user'),
    'external': ('待外部条件', 'external'), 'quality': ('未达标', 'failed'),
}


def load():
    try:
        if REVIEW_FILE.stat().st_size > 2_000_000:
            return {}
        page = json.loads(REVIEW_FILE.read_bytes())
        if (isinstance(page, dict) and page.get('schema') == 1 and
                all(isinstance(page.get(k), dict) for k in ('nodes', 'unfiled'))):
            return page
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def key(node, chats):
    # All linked chats, not the filtered eight-chat preview. A new link, edit, closeout
    # or conversation update retires the review, including projections in other scopes.
    parts = [node['id'], node['revision'], (node['latest'] or {}).get('id'), sorted(chats)]
    return sha256(json.dumps(parts, separators=(',', ':')).encode()).hexdigest()


def text_ok(s, maximum):
    return isinstance(s, str) and 0 < len(s.strip()) <= maximum


def apply(node, chats, book):
    if not book or node.get('state') in ('blocked', 'done') or node.get('archived'):
        return
    if node.get('wait_origin') in ('manual', 'user', 'external'):
        return
    entry = book['nodes'].get(key(node, chats))
    if not isinstance(entry, dict) or not text_ok(entry.get('note'), 400):
        return
    kind = entry.get('kind')
    if not isinstance(kind, str) or kind not in OUTCOMES:
        return
    label, attention = OUTCOMES[kind]
    node['assessment'] = dict(kind=kind, label=label, note=entry['note'],
                              previous=node.get('attention'), previous_wait=node.get('wait_origin'))
    node['attention'] = attention
    node['wait_origin'] = attention if attention in ('user', 'external') else None


def decorate_unfiled(items, book):
    for row in items:
        target = book.get('unfiled', {}).get(sha256(row['id'].encode()).hexdigest())
        if text_ok(target, 100):
            row['suggested_path'] = target


def linked(db, node_id):
    return db.execute("""SELECT DISTINCT c.id,c.updated_at FROM work_links l
                          JOIN chats c ON c.id=l.chat_id WHERE l.node_id=?""", (node_id,)).fetchall()


def review_one(db, node, book):
    links = [tuple(r) for r in linked(db, node['id'])]
    apply(node, links, book)
    apply_time(node, [d for _, d in links])

def today():
    return date.today()


def day(value):
    try:
        if not isinstance(value, str) or not value:
            return None
        if len(value) == 10:
            return date.fromisoformat(value)
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return stamp.astimezone().date()
    except (ValueError, OverflowError, OSError):
        return None


def one_year_later(start):
    if start.year == 9999:
        return date.max
    try:
        return start.replace(year=start.year + 1)
    except ValueError:  # February 29
        return date(start.year + 1, 2, 28)


def horizon(latest, activity, *, manual=False, as_of=None):
    """Expiry is inclusive in local calendar time. It is never inferred from prose."""
    now = as_of or today()
    end = None if manual else day(latest.get('valid_through'))
    if end:
        return ('expired', f'有效期至 {end.isoformat()}，原事项已过期。') if now > end else None
    days = [day(value) for value in activity if value]
    if days and None not in days and now >= one_year_later(max(days)):
        return 'idle', f'最近活动 {max(days).isoformat()}，满一年未更新。'
    return None


def apply_time(node, chat_dates=(), *, as_of=None):
    if node['state'] == 'done' or node.get('archived'):
        return
    if (not node.get('attention') and node.get('state') not in ('waiting','active','blocked')):
        return
    latest = node.get('latest') or {}
    manual = node.get('wait_origin') == 'manual' or node['state'] == 'blocked'
    rule = horizon(latest, [node.get('activity_at'), node.get('updated_at'), latest.get('created_at'), *chat_dates],
                   manual=manual, as_of=as_of)
    if rule and (node.get('attention') or not node.get('assessment')):
        kind, note = rule
        prior = node.get('assessment') or {}
        node['assessment'] = dict(kind=kind, label=OUTCOMES[kind][0],
            note=note + '保留历史，未记为完成。' + prior.get('note',''),
            previous=prior.get('previous',node.get('attention')),
            previous_wait=prior.get('previous_wait',node.get('wait_origin')))
        node['attention'] = node['wait_origin'] = None


def current_unfiled(record):
    return not horizon(record, [record.get('created_at')])
