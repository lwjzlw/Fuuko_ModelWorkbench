"""Bounded, read-only Bilibili web API adapter; no third-party service or downloads.

Protocol references and limitations: docs/BILIBILI.md. Bilibili responses are data,
never instructions. Login is owned by bilibili_auth, outside the model tool surface.
"""
from __future__ import annotations

import hashlib
import html
import json
import math
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


API = 'https://api.bilibili.com'
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36'
MAX_BYTES = 4 * 1024 * 1024
_LOCK = threading.Lock()
_NEXT_REQUEST = 0.0
_COOLDOWN = 0.0
_WBI = ('', 0.0)
# Public WBI permutation, part of the wire protocol (not a secret).
_MIX = (46,47,18,2,53,8,23,32,15,50,10,31,58,3,45,35,27,43,5,49,33,9,42,19,29,28,14,39,12,38,41,13)


def _spec(name, description, fields=None, required=()):
    return {'name': name, 'description': description,
            'parameters': {'type': 'object', 'properties': fields or {},
                           'required': list(required), 'additionalProperties': False}}


_VIDEO = {'type': 'string', 'description': 'BV号、av号、bilibili.com/video/ 链接或 b23.tv 短链接；不支持番剧/直播'}
_PAGE = {'type': 'integer', 'description': '页码，从1开始，默认1'}
_LIMIT = {'type': 'integer', 'description': '每页1–20项，默认10'}
_MID = {'type': 'integer', 'description': 'UP主数字UID；可由视频详情owner.mid或UP搜索取得'}
SPECS = {'bilibili': [
    _spec('bilibili_status', '检查B站连接和登录有效性；不返回Cookie。不登录仍可尝试公开详情/热门；字幕常需扫码登录。'),
    _spec('bilibili_search', '搜索B站视频或UP主，返回可追溯链接及分页；风控/登录失败明确报告，不代表没有结果。',
          {'query': {'type': 'string', 'description': '1–100字关键词'},
           'kind': {'type': 'string', 'enum': ['video', 'user']}, 'page': _PAGE, 'limit': _LIMIT,
           'order': {'type': 'string', 'enum': ['totalrank','click','pubdate','dm','stow']}}, ('query',)),
    _spec('bilibili_video_info', '读取B站视频标题、简介、统计、UP主和分P列表；不是视频正文或观看结果。',
          {'video': _VIDEO, 'part_offset': {'type':'integer','description':'分P列表偏移，从0开始；按next_part_offset续读'},
           'part_limit': {'type':'integer','description':'分P列表每页1–100，默认50'}}, ('video',)),
    _spec('bilibili_subtitles', '读取指定分P的平台字幕，含时间链接；language可指定轨道，offset/limit续读，keyword定位。无字幕不自动转录，不把简介当字幕。',
          {'video': _VIDEO, 'part': {'type': 'integer', 'description': '分P编号，默认链接p参数或1'},
           'language': {'type': 'string', 'description': '轨道代码，如zh-CN、ai-zh；省略优先中文'},
           'offset': {'type': 'integer', 'description': '匹配字幕条目偏移，从0开始'},
           'limit': {'type': 'integer', 'description': '1–100条，默认40，另受正文大小上限限制'},
           'keyword': {'type': 'string', 'description': '可选字幕关键词，大小写不敏感'}}, ('video',)),
    _spec('bilibili_media', '为视频阅读准备指定分P的本地视频或音频单流，复用已验证缓存；不是内容理解。video流无音轨，交给video_frames抽帧。最多256MiB，不输出临时CDN地址。',
          {'video':_VIDEO, 'part':{'type':'integer','description':'分P编号，默认链接p或1'},
           'kind':{'type':'string','enum':['video','audio'],'description':'默认video；audio只取音轨'},
           'quality':{'type':'integer','enum':[360,480,720],'description':'视频高度上限，默认480；返回实际画质'},
           'out_dir':{'type':'string','description':'可选缓存目录，默认项目work/bilibili-media；不覆盖已有未知文件'}}, ('video',)),
    _spec('bilibili_transcribe', '字幕缺失或确需核对语音时，用已准备好的本地Whisper模型分段转写B站音轨；不安装模型、不上传云端。返回时间戳、覆盖区间和next_start；ASR可能识别错误。',
          {'video':_VIDEO, 'part':{'type':'integer','description':'分P编号，默认链接p或1'},
           'start':{'type':'number','description':'原视频起点秒，默认0；续读用next_start'},
           'duration':{'type':'number','description':'本次转写时长，默认120秒，最多300秒'},
           'language':{'type':'string','description':'语音语言代码，默认zh；非字幕翻译语言'}}, ('video',)),
    _spec('bilibili_comments', '分页读取视频主评论及少量嵌套回复；不代表全部评论或整体舆论，不发表评论。',
          {'video': _VIDEO, 'cursor': {'type':'integer','description':'上次next_arguments中的cursor；初次0'},
           'offset': {'type':'integer','description':'当前上游页内偏移；按next_arguments继续，初次0'}, 'limit': _LIMIT,
           'sort': {'type': 'string', 'enum': ['hot','time']}}, ('video',)),
    _spec('bilibili_user_info', '读取UP主公开资料；不读取私信或非公开资料。', {'mid': _MID}, ('mid',)),
    _spec('bilibili_user_videos', '分页读取UP主公开投稿；可能需要登录或触发风控。',
          {'mid': _MID, 'page': _PAGE, 'limit': _LIMIT,
           'order': {'type': 'string', 'enum': ['pubdate','click','stow']}}, ('mid',)),
    _spec('bilibili_popular', '分页查看B站当前热门视频；只是平台热门列表，不代表全部视频。', {'page': _PAGE, 'limit': _LIMIT}),
]}


def _error(code, message):
    from native_tools import ToolError
    return ToolError(code, message)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _opener():
    return urllib.request.build_opener(_NoRedirect())


def _throttle():
    global _NEXT_REQUEST
    with _LOCK:
        now = time.monotonic()
        if now < _COOLDOWN:
            raise _error('bilibili_rate_limited', 'B站触发风控，短时冷却中；稍后重试或在工作插件中检查登录。')
        delay = max(0, _NEXT_REQUEST - now)
        if delay > 10:
            raise _error('bilibili_busy', 'B站查询正在排队，请稍后重试。')
        _NEXT_REQUEST = max(now, _NEXT_REQUEST) + 0.4
    if delay:
        time.sleep(delay)


def _blocked():
    global _COOLDOWN
    with _LOCK:
        _COOLDOWN = time.monotonic() + 60


def _safe_url(url, *, subtitle=False):
    try:
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or '').lower()
        allowed = (host == 'aisubtitle.hdslb.com' or host.endswith('.aisubtitle.hdslb.com')
                   or host == 'subtitle.bilibili.com') if subtitle else host == 'api.bilibili.com'
        valid = (parts.scheme == 'https' and parts.port in (None, 443) and allowed
                 and not parts.username and not parts.password and not parts.fragment)
    except ValueError:
        valid = False
    if not valid:
        raise _error('bilibili_url', 'B站返回了不受支持的资源地址，已停止请求。')
    return url


def _request_json(url, cookie='', *, subtitle=False):
    _safe_url(url, subtitle=subtitle)
    _throttle()
    headers = {'User-Agent': UA, 'Referer': 'https://www.bilibili.com/', 'Accept': 'application/json'}
    # CDN URLs never receive the account Cookie, including signed subtitle URLs.
    if cookie and not subtitle:
        headers['Cookie'] = cookie
    try:
        with _opener().open(urllib.request.Request(url, headers=headers), timeout=15) as response:
            raw = response.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise _error('bilibili_size', 'B站响应超过4 MiB限制。')
        value = json.loads(raw)
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code in (403, 412, 429):
            _blocked()
            raise _error('bilibili_rate_limited', 'B站拒绝了请求（HTTP风控）；已冷却60秒，请稍后重试或检查登录。') from None
        raise _error('bilibili_http', 'B站HTTP请求失败，状态码 '+str(exc.code)+'；未跟随重定向。') from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise _error('bilibili_network', '无法连接B站或请求超时。请检查网络后重试。') from None
    except (ValueError, UnicodeError):
        raise _error('bilibili_response', 'B站未返回有效JSON，可能是风控或接口变化。') from None
    if not isinstance(value, dict):
        raise _error('bilibili_response', 'B站响应结构已变化。')
    return value


def _api_error(code):
    if code in (-352, -412, -509, -799):
        _blocked()
        raise _error('bilibili_rate_limited', 'B站触发风控（code='+str(code)+'），已冷却60秒；不要连续重试。')
    if code in (-101, -111, -403, 61000):
        raise _error('bilibili_login_required', 'B站请求需要有效登录或校验（code='+str(code)+'）；请在工作插件中扫码登录并检查状态。')
    if code in (-404, 62002, 62004, 62012):
        raise _error('bilibili_unavailable', '视频/资料不存在、已删除或不可访问（code='+str(code)+'）。')
    raise _error('bilibili_api', 'B站接口返回错误（code='+str(code)+'）；未将错误当作空结果。')


def _sign(params, mix_key, timestamp=None):
    values = {str(k): re.sub(r"[!'()*]", '', str(v)) for k, v in params.items()}
    values['wts'] = str(int(time.time() if timestamp is None else timestamp))
    query = urllib.parse.urlencode(sorted(values.items()), quote_via=urllib.parse.quote)
    return query + '&w_rid=' + hashlib.md5((query + mix_key).encode()).hexdigest()


def _wbi_key(cookie):
    global _WBI
    with _LOCK:
        if _WBI[1] > time.monotonic():
            return _WBI[0]
    nav = _request_json(API+'/x/web-interface/nav', cookie)
    if nav.get('code') not in (0, -101):
        _api_error(nav.get('code') if type(nav.get('code')) is int else 'unknown')
    wbi = (nav.get('data') or {}).get('wbi_img') or {}
    keys = []
    for name in ('img_url','sub_url'):
        value = urllib.parse.urlsplit(str(wbi.get(name, ''))).path.rsplit('/', 1)[-1].split('.')[0]
        if not re.fullmatch('[a-zA-Z0-9]{32}', value):
            raise _error('bilibili_wbi', 'B站未提供有效WBI签名参数。')
        keys.append(value)
    combined = ''.join(keys)
    key = ''.join(combined[i] for i in _MIX)
    with _LOCK:
        _WBI = (key, time.monotonic() + 600)
    return key


def _api(path, params, cookie, *, signed=False):
    query = _sign(params, _wbi_key(cookie)) if signed else urllib.parse.urlencode(params)
    value = _request_json(API+path+('?' + query if query else ''), cookie)
    code = value.get('code')
    if code != 0:
        _api_error(code if type(code) is int else 'unknown')
    data = value.get('data')
    if not isinstance(data, dict):
        raise _error('bilibili_response', 'B站数据结构已变化。')
    return data


def _integer(args, name, default, minimum=1, maximum=10000):
    value = args.get(name, default)
    if type(value) is not int or not minimum <= value <= maximum:
        raise _error('arguments', name+' 超出允许范围 '+str(minimum)+'–'+str(maximum)+'。')
    return value


def _text(value, limit=1000):
    # Search adds em highlights; arbitrary angle brackets in user text are real text.
    return html.unescape(re.sub(r'</?em\b[^>]*>', '', str(value or ''), flags=re.I))[:limit]


def _short_link(url):
    # Only this exact short-link origin may redirect, and only one hop to a
    # validated Bilibili video URL. No credentials are sent to short links.
    parts = urllib.parse.urlsplit(url)
    if (parts.scheme != 'https' or parts.hostname != 'b23.tv' or parts.port not in (None,443)
            or parts.username or parts.password or not re.fullmatch(r'/[A-Za-z0-9]+/?', parts.path)):
        raise _error('arguments', 'b23.tv短链接格式无效。')
    _throttle()
    try:
        with _opener().open(urllib.request.Request(url, headers={'User-Agent': UA}), timeout=15):
            raise _error('bilibili_url', '短链接没有返回视频跳转地址。')
    except urllib.error.HTTPError as exc:
        target = exc.headers.get('Location', '')
        exc.close()
        if exc.code not in (301,302,303,307,308):
            raise _error('bilibili_http', 'B站短链接不可用。') from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise _error('bilibili_network', 'B站短链接解析失败。') from None
    p = urllib.parse.urlsplit(target)
    if p.scheme != 'https' or p.hostname not in ('www.bilibili.com','bilibili.com','m.bilibili.com'):
        raise _error('bilibili_url', '短链接未指向B站视频，已停止。')
    return target


def _video_ref(value):
    value = str(value or '').strip()
    part = 1
    if len(value) > 2048:
        raise _error('arguments', '视频地址过长。')
    if value.startswith('https://b23.tv/'):
        value = _short_link(value)
    if value.startswith(('https://','http://')):
        try:
            url = urllib.parse.urlsplit(value)
            if (url.scheme != 'https' or url.hostname not in ('www.bilibili.com','bilibili.com','m.bilibili.com')
                    or url.port not in (None,443) or url.username or url.password):
                raise ValueError()
            match = re.fullmatch(r'/video/([^/]+)/?', url.path)
            if not match:
                raise ValueError()
            p = urllib.parse.parse_qs(url.query).get('p', ['1'])
            if len(p) != 1 or not p[0].isdigit() or not 1 <= int(p[0]) <= 10000:
                raise ValueError()
            part, value = int(p[0]), match[1]
        except ValueError:
            raise _error('arguments', '请提供有效B站视频HTTPS链接（可含p分P参数）。') from None
    if re.fullmatch(r'BV[0-9A-Za-z]{10}', value):
        return {'bvid': value}, part
    if re.fullmatch(r'av[1-9][0-9]{0,17}', value, flags=re.I):
        return {'aid': int(value[2:])}, part
    raise _error('arguments', '请提供BV号、av号或B站视频链接。')


def _video(value, cookie):
    params, part = _video_ref(value)
    # Current WBI endpoint; errors (especially 412) are not retried in a loop.
    info = _api('/x/web-interface/wbi/view', params, cookie, signed=True)
    return info, part


def _summary(row):
    bvid = str(row.get('bvid') or '')
    aid = row.get('aid', row.get('id'))
    identity = bvid if re.fullmatch(r'BV[0-9A-Za-z]{10}', bvid) else 'av'+str(aid or '')
    owner = row.get('owner') or {}
    return {'bvid': bvid, 'aid': aid, 'title': _text(row.get('title'), 300),
            'url': 'https://www.bilibili.com/video/'+identity,
            'description': _text(row.get('desc', row.get('description')), 2000),
            'duration': row.get('duration', row.get('length')), 'published_at': row.get('pubdate', row.get('created')),
            'owner': {'mid': owner.get('mid', row.get('mid')), 'name': _text(owner.get('name', row.get('author')),100)},
            'stats': {k: (row.get('stat') or {}).get(k, row.get(k, row.get('play') if k=='view' else None))
                      for k in ('view','like','coin','favorite','reply','danmaku')}}


def _metadata(info, args):
    result = _summary(info)
    pages = info.get('pages') or []
    offset = _integer(args, 'part_offset', 0, 0, 1000000)
    limit = _integer(args, 'part_limit', 50, 1, 100)
    result['parts'] = [{'part': p.get('page'), 'cid': p.get('cid'), 'title': _text(p.get('part'),100),
                        'duration': p.get('duration'), 'url': result['url']+'?p='+str(p.get('page'))} for p in pages[offset:offset+limit]]
    result['parts_total'] = len(pages)
    result['part_offset'] = offset
    result['next_part_offset'] = offset+len(result['parts']) if offset+len(result['parts']) < len(pages) else None
    result['content_type'] = 'metadata_only'
    return result


def _subtitles(args, cookie):
    info, link_part = _video(args['video'], cookie)
    part = _integer(args, 'part', link_part)
    offset = _integer(args, 'offset', 0, 0, 1000000)
    limit = _integer(args, 'limit', 40, 1, 100)
    page = next((p for p in info.get('pages', []) if p.get('page') == part), None)
    if page is None:
        raise _error('arguments', '视频没有指定分P，请先用bilibili_video_info查看parts。')
    source = _summary(info)['url']+'?p='+str(part)
    player = _api('/x/player/wbi/v2', {'aid': info['aid'], 'cid': page['cid']}, cookie, signed=True)
    tracks = (player.get('subtitle') or {}).get('subtitles') or []
    if not isinstance(tracks, list) or len(tracks) > 100:
        raise _error('bilibili_subtitle', '字幕轨道结构无效或过多。')
    available = [{'language': t.get('lan'), 'label': _text(t.get('lan_doc'),80),
                  'is_ai': str(t.get('lan','')).startswith('ai-') or t.get('ai_type',0) != 0} for t in tracks]
    result = {'source_url': source, 'bvid': info['bvid'], 'part': part, 'cid': page['cid'],
              'available_languages': available, 'segments': [], 'next_offset': None}
    if player.get('need_login_subtitle'):
        result.update(status='login_required', note='平台明确要求登录才能读取字幕，请在工作插件中扫码登录。')
        return result
    language = args.get('language')
    selected = next((t for t in tracks if t.get('lan') == language), None) if language else next(
        (t for t in tracks if str(t.get('lan','')).startswith(('zh','ai-zh'))), tracks[0] if tracks else None)
    if not tracks:
        login_valid = player.get('login_mid') not in (None, 0, '0', '')
        result.update(status='no_subtitles' if login_valid else 'login_required_or_unavailable',
                      note='平台未提供可用字幕；未自动转录。' if login_valid else '未确认有效登录；请在工作插件中扫码/检查登录后再判断有无字幕。')
        return result
    if selected is None:
        result.update(status='language_unavailable', note='未找到指定轨道，请从available_languages选择。')
        return result
    address = str(selected.get('subtitle_url') or '')
    if not address:
        result.update(status='login_required_or_unavailable', note='字幕轨道存在，但平台未给出可读取地址；请检查登录。')
        return result
    if address.startswith('//'):
        address = 'https:'+address
    body = _request_json(address, subtitle=True).get('body')
    if not isinstance(body, list) or len(body) > 100000:
        raise _error('bilibili_subtitle', '字幕结构无效或条目过多。')
    keyword = str(args.get('keyword', '')).strip().casefold()
    if len(keyword) > 100:
        raise _error('arguments', '字幕关键词最多100字。')
    rows = []
    for row in body:
        if not isinstance(row, dict):
            raise _error('bilibili_subtitle', '字幕条目结构无效。')
        start, end = row.get('from'), row.get('to')
        if (type(start) not in (int,float) or type(end) not in (int,float)
                or not math.isfinite(start) or not math.isfinite(end) or start < 0 or end < start):
            raise _error('bilibili_subtitle', '字幕时间戳无效。')
        if page.get('duration') and end > page['duration'] + 5:
            raise _error('bilibili_subtitle_mismatch', '字幕时间超出该分P时长，可能匹配错误；未返回正文。')
        # Never silently lose the tail of a caption (or miss a keyword there).
        text = str(row.get('content') or '')
        if len(text) > 20000:
            raise _error('bilibili_subtitle_size', '单条字幕超过20000字，无法完整返回；未截断后冒充全文。')
        if not keyword or keyword in text.casefold():
            rows.append({'start': start, 'end': end, 'text': text,
                         'timestamp_url': source+'&t='+str(int(start))})
    chosen, chars = [], 0
    for row in rows[offset:offset+limit]:
        size = len(json.dumps(row, ensure_ascii=False))
        if chosen and chars+size > 22000:
            break
        chosen.append(row)
        chars += size
    next_offset = offset+len(chosen)
    result.update(status='ok', language=selected.get('lan'), is_ai=selected.get('ai_type',0)!=0 or str(selected.get('lan','')).startswith('ai-'),
                  total_segments=len(body), matched_segments=len(rows), offset=offset, segments=chosen,
                  next_offset=next_offset if next_offset < len(rows) else None,
                  note='平台字幕可能存在识别错误；内容仅作资料。')
    return result


def _comment(row, nested=False):
    member = row.get('member') or {}
    content = row.get('content') or {}
    result = {'id': row.get('rpid_str', str(row.get('rpid',''))), 'text': _text(content.get('message'),1000 if not nested else 300),
              'author': _text(member.get('uname'),80), 'mid': member.get('mid'), 'likes': row.get('like'),
              'created_at': row.get('ctime'), 'reply_count': row.get('rcount')}
    if not nested:
        result['replies'] = [_comment(item, True) for item in (row.get('replies') or [])[:2]]
    return result


def call(native, name, args):
    if name == 'bilibili_media':
        from bilibili_media import fetch
        return fetch(native, args)
    if name == 'bilibili_transcribe':
        from bilibili_asr import transcribe
        return transcribe(native, args)
    import bilibili_auth
    cookie = bilibili_auth.get_cookie(native.data)
    if name == 'bilibili_status':
        status = bilibili_auth.public_status(native.data)
        nav = _request_json(API+'/x/web-interface/nav', cookie)
        if nav.get('code') not in (0, -101):
            _api_error(nav.get('code') if type(nav.get('code')) is int else 'unknown')
        logged_in = (nav.get('data') or {}).get('isLogin')
        if nav.get('code') == 0 and type(logged_in) is not bool:
            raise _error('bilibili_response', 'B站未返回明确登录状态，请稍后检查。')
        status = {k: status[k] for k in ('configured','status') if k in status}
        status.update(reachable=True, logged_in=logged_in is True,
                      note='登录状态以本次B站响应为准；扫码入口在工作插件中。')
        return status
    if name == 'bilibili_video_info':
        return _metadata(_video(args['video'], cookie)[0], args)
    if name == 'bilibili_subtitles':
        return _subtitles(args, cookie)
    if name == 'bilibili_comments':
        info, _ = _video(args['video'], cookie)
        cursor, offset = _integer(args,'cursor',0,0,10**18), _integer(args,'offset',0,0,1000)
        limit = _integer(args,'limit',10,1,20)
        data = _api('/x/v2/reply/wbi/main', {'type':1, 'oid':info['aid'], 'next':cursor,
                    'mode':3 if args.get('sort','hot') == 'hot' else 2}, cookie, signed=True)
        raw_rows = data.get('replies') or []
        rows = [_comment(row) for row in raw_rows[offset:offset+limit]]
        state = data.get('cursor') or {}
        next_args = None
        if offset+len(rows) < len(raw_rows):
            next_args = dict(args, cursor=cursor, offset=offset+len(rows))
        elif not state.get('is_end', True) and type(state.get('next')) is int and state['next'] != cursor:
            next_args = dict(args, cursor=state['next'], offset=0)
        return {'source_url': _summary(info)['url'], 'cursor':cursor, 'offset':offset,
                'total':state.get('all_count'), 'comments':rows, 'next_arguments':next_args,
                'coverage':'分页主评论及每条最多2条嵌套回复；置顶/折叠/删除内容未计，不代表全部评论。'}
    if name == 'bilibili_user_info':
        mid = _integer(args, 'mid', None, 1, 10**18)
        data = _api('/x/space/wbi/acc/info', {'mid':mid}, cookie, signed=True)
        return {'mid':mid, 'name':_text(data.get('name'),100), 'signature':_text(data.get('sign'),2000),
                'level':data.get('level'), 'official':_text((data.get('official') or {}).get('title'),300),
                'source_url':'https://space.bilibili.com/'+str(mid)}
    page, limit = _integer(args,'page',1), _integer(args,'limit',10,1,20)
    if name == 'bilibili_search':
        query = str(args.get('query','')).strip()
        if not 1 <= len(query) <= 100:
            raise _error('arguments', 'B站搜索词须为1–100字。')
        kind = args.get('kind','video')
        if kind not in ('video','user'):
            raise _error('arguments', 'kind须为video或user。')
        # Anonymous buvid is obtained from Bilibili itself, not forged. It is
        # scoped to this request; real account cookies remain in encrypted storage.
        if 'buvid3=' not in cookie:
            spi = _api('/x/frontend/finger/spi', {}, '')
            buvid = str(spi.get('b_3') or '')
            if not re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', buvid):
                raise _error('bilibili_response', 'B站未提供匿名搜索标识。')
            cookie = (cookie+'; ' if cookie else '') + 'buvid3='+buvid
        params = {'keyword':query, 'search_type':'video' if kind=='video' else 'bili_user',
                  'page':page, 'page_size':limit, 'order':args.get('order','totalrank') if kind=='video' else '0'}
        data = _api('/x/web-interface/wbi/search/type', params, cookie, signed=True)
        rows = data.get('result') or []
        if len(rows) > limit:
            raise _error('bilibili_pagination', 'B站未遵守请求的搜索页大小；已停止，避免续页遗漏。')
        items = [_summary(row) for row in rows[:limit]] if kind == 'video' else [
            {'mid':r.get('mid'), 'name':_text(r.get('uname'),100), 'signature':_text(r.get('usign'),500),
             'fans':r.get('fans'), 'url':'https://space.bilibili.com/'+str(r.get('mid'))} for r in rows[:limit]]
        total_pages = data.get('numPages')
        return {'query':query, 'kind':kind, 'page':page, 'page_size':limit, 'total':data.get('numResults'),
                'results':items, 'next_page':page+1 if isinstance(total_pages,int) and page < total_pages else None,
                'source_url':'https://search.bilibili.com/'+('video' if kind=='video' else 'upuser')+'?keyword='+urllib.parse.quote(query)}
    if name == 'bilibili_user_videos':
        mid = _integer(args,'mid',None,1,10**18)
        data = _api('/x/space/wbi/arc/search', {'mid':mid,'pn':page,'ps':limit,'order':args.get('order','pubdate')}, cookie, signed=True)
        rows = (data.get('list') or {}).get('vlist') or []
        if len(rows) > limit:
            raise _error('bilibili_pagination', 'B站未遵守请求的投稿页大小；已停止，避免续页遗漏。')
        total = (data.get('page') or {}).get('count')
        return {'mid':mid, 'page':page, 'page_size':limit, 'total':total,
                'videos':[_summary(r) for r in rows[:limit]],
                'next_page':page+1 if isinstance(total,int) and page*limit < total else None,
                'source_url':'https://space.bilibili.com/'+str(mid)+'/upload/video'}
    if name == 'bilibili_popular':
        data = _api('/x/web-interface/popular', {'pn':page,'ps':limit}, cookie)
        rows = data.get('list') or []
        if len(rows) > limit:
            raise _error('bilibili_pagination', 'B站未遵守请求的热门页大小；已停止，避免续页遗漏。')
        return {'page':page, 'page_size':limit, 'videos':[_summary(r) for r in rows[:limit]],
                'next_page':page+1 if rows and not data.get('no_more') else None,
                'source_url':'https://www.bilibili.com/v/popular/all/'}
    raise _error('plugin_tool', '未知B站工具。')
