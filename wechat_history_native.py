"""Read WeChat's own accessibility labels and calibrate them to its client frame."""
from collections import Counter
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess


def snapshot(hwnd, title, pid):
    if os.name != 'nt':
        return None
    exe = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    try:
        script = Path(__file__).with_suffix('.ps1').read_text(encoding='utf-8-sig')
        response = subprocess.run([str(exe), '-NoProfile', '-NonInteractive', '-Command', script],
                                  input=json.dumps(dict(hwnd=hwnd, title=title, pid=pid)).encode('utf-8'),
                                  capture_output=True, timeout=6, creationflags=subprocess.CREATE_NO_WINDOW)
        if not response.returncode:
            return json.loads(response.stdout.decode('utf-8-sig'))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return None


def _box(rect, root, width, height):
    x, y, w, h = rect
    rx, ry, rw, rh = root
    return [round((x-rx)*width/rw), round((y-ry)*height/rh), round(w*width/rw), round(h*height/rh)]


def controls(native, bmp, width, height):
    if native['empty'] is False:
        return False
    # All seven ordinary direct-chat controls must have the stock neutral
    # label and the same link-colored foreground on the unmarked header.
    expected = {'文件','图片与视频','链接','音乐','小程序','视频号','日期'}
    tabs = native['tabs']
    if native['empty'] is not True or {t['name'] for t in tabs} not in (expected, expected | {'群成员'}):
        return None
    pixels = memoryview(bmp)[54:]
    for tab in tabs:
        if not re.search(r'\.record_type_(?:pagetab_\d+|datetime)$',tab['id']):
            return None
        x,y,w,h = _box(tab['rect'], native['bounds'], width, height)
        if min(w,h) < 6 or x <= 0 or y <= 0 or x+w >= width or y+h >= height:
            return None
        colors = Counter()
        for yy in range(y,y+h):
            offset = 4*(yy*width+x)
            row = bytes(pixels[offset:offset+4*w])
            colors.update(zip(row[2::4],row[1::4],row[::4]))
        if len(colors) < 2:
            return None
        (bg,n),(fg,m) = colors.most_common(2)
        if n <= w*h*.52 or min(bg) < 224 or max(bg)-min(bg)>8:
            return None
        if not m >= 4 or not (30 <= fg[0] <= 80 and 48 <= fg[1] <= 101 and 101 <= fg[2] <= 165
                               and fg[2]-fg[0]>=50):
            return None
        # The colors may match even if a filtered tab has a bottom underline.
        for yy in range(y+h-2, min(height, y+h+2)):
            start = 4*(yy*width+x)
            band = bytes(pixels[start:start+4*w])
            if sum(min(rgb)<180 for rgb in zip(band[::4],band[1::4],band[2::4])) >= w*.65:
                return None
    return True


_STAMP = re.compile(r'(?:^|\s+)((?:(?:\d{4}年\d{1,2}月\d{1,2}日|\d{4}[./-]\d{1,2}[./-]\d{1,2}|今天|昨天|前天)\s*)?'
                    r'(?:上午|下午)?\s*\d{1,2}[:：]\d{2}(?::\d{2})?)\s*$')
_KINDS = {'Text':'text','Image':'image','File':'file','Voice':'voice','Quote':'quote','System':'system'}


def sender_headers(native, bmp, width, height, today, parse_label, recognize, positioned):
    """Read only row headers and require the OCR clock to match the provider's own time."""
    from PIL import Image, ImageOps
    root = native['bounds']
    _, top, _, lh = _box(native['list'],root,width,height)
    controls = [_box(t['rect'],root,width,height)[3] for t in native['tabs']]
    if not controls or not 12 <= min(controls) <= 60:
        return {}
    unit = min(controls)/24
    left,right = round(62*unit),width-round(12*unit)
    if right-left<120:
        return {}
    strips = []
    for item in native['rows']:
        _,y,_,h = _box(item['rect'],root,width,height)
        match = _STAMP.search(item['label'])
        if not match or not (stamp := parse_label(match[1],today)):
            continue
        a,b = y+round(8*unit), y+round(33*unit)
        if top <= a < b <= min(height,top+lh,y+h):
            strips.append((y,a,b,stamp))
    if not strips:
        return {}
    img = Image.frombytes('RGB',(width,height),memoryview(bmp)[54:],'raw','BGRX')
    stride = max(b-a for _,a,b,_ in strips) + round(12*unit)
    canvas = Image.new('L',(right-left,stride*len(strips)),255)
    for index,(_,a,b,_) in enumerate(strips):
        band = ImageOps.autocontrast(img.crop((left,a,right,b)).convert('L'))
        canvas.paste(band,(0,index*stride))
    factor = min(3,3600//max(canvas.size))
    if factor < 1:
        return {}
    out=BytesIO()
    canvas.resize((canvas.width*factor,canvas.height*factor), Image.Resampling.LANCZOS).save(out,format='BMP')
    lines = positioned(recognize(out.getvalue())['lines'],canvas.width*factor)
    senders = {}
    for index,(y,a,b,stamp) in enumerate(strips):
        group=[]
        for r in lines:
            lx,ly,lw,hh = [round(v/factor) for v in r['bbox']]
            if index*stride <= ly and ly+hh<=index*stride+b-a+1:
                group.append((r['text'],left+lx,a+ly-index*stride,lw,hh))
        dates = [v for v in group if v[1]>width*.45 and parse_label(v[0],today)==stamp]
        if len(dates)!=1:
            continue
        _,dx,dy,dw,dh = dates[0]
        # The centered column puts the sender one avatar-plus-gap in from
        # its left edge. This excludes letters accidentally read in avatars.
        sx = width-(dx+dw)+42*unit
        names = [v for v in group if abs(v[1]-sx)<=max(7,10*unit) and v[1]+v[3]<dx and
                 abs(v[2]+v[4]/2-dy-dh/2)<=max(3,dh*.55)]
        if len(names)==1:
            name,nx,ny,_,nh = names[0]
            senders[y] = {'name':name, 'left':nx, 'top':max(ny+nh,dy+dh), 'right':dx+dw, 'height':dh}
    return senders


def messages(native, width, height, ocr, today, parse_label, senders=None, preview=None, report=None):
    """Keep the provider's complete item label even when only part of a long item is painted."""
    root = native['bounds']
    _, top, _, lh = _box(native['list'],root,width,height)
    rows = []
    for item in native['rows']:
        x,y,w,h = _box(item['rect'],root,width,height)
        if w<=0 or h<=0 or y+h<=top or y>=top+lh:
            continue
        label = item['label']
        kind = re.fullmatch(r'mmui::Chat([A-Za-z]+)ItemView', item['kind'])
        match = _STAMP.search(label)
        if not kind or not match or not (parsed := parse_label(match[1],today)):
            if report is not None:
                report['unparsed_native_items'] = True
                if item['kind'] == 'mmui::ChatSystemInfoItemView' and not match and (
                        '撤回了一条消息' in label or '撤回了一條消息' in label):
                    report['untimed_recall_seen'] = True
            continue
        stamp, visible_label = parsed
        category = _KINDS.get(kind[1],'other')
        body = label[:match.start()].strip()
        anchors = [r for r in ocr if y <= r['bbox'][1] < min(y+h, y+max(32, .07*width)) and
                   (r.get('time') == stamp if stamp else r.get('time_label') == visible_label)]
        row = dict(anchors[0]) if len(anchors)==1 else {}
        if category != 'image':
            row.pop('preview_png',None)
            row.pop('preview_bbox',None)
        header = (senders or {}).get(y)
        sender = header['name'] if header else row.get('sender_display')
        row.update(time=stamp, time_label=visible_label, category=category, text=body,
                   sender_display=sender, possibly_cut_off=False, native_label=True, bbox=[x,y,w,h])
        if not row.get('preview_png'):
            row['presentation']='微信客户端历史条目'
            if category == 'image' and header and preview:
                body_rect = (header['left'],header['top'],header['right'],min(height,y+h))
                result = preview(body_rect,header['height'])
                if result:
                    row.update(preview_png=result[0],preview_bbox=result[1],presentation='微信客户端显示预览')
        rows.append((y,y+h,row))
    if not rows:
        return ocr
    merged = [r for r in ocr if not any(y<=r['bbox'][1]<bottom for y,bottom,_ in rows)]
    return sorted(merged+[r for _,_,r in rows], key=lambda r:r['bbox'][1])
