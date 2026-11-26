"""Reusable file operations with explicit host-owned path and backup policies.

This module never imports an application, opens a database, reads configuration,
starts a shell, or makes network requests. Search may invoke ripgrep with fixed
arguments and --no-config. Authorization and rule visibility belong to the host.
"""
from __future__ import annotations
import codecs
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import uuid

from ai_platform.contracts.tools import ToolError

NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0
MAX_FILE = 1024 * 1024
MAX_READ_RESULT_CHARS = 140000
MAX_VERSIONED_FILE = 20 * 1024 * 1024

class FileTools:
    def __init__(self, resolve_path, walk, backup_root, run_id, write_limit=MAX_FILE):
        """No I/O at construction. backup_root excludes run_id and may be a callback.

        resolve_path(value, write=False) and walk(root, scan_state=None) are
        supplied by the host. A backup callback is reevaluated before each
        overwrite so a host can reject newly introduced links.
        """
        if not callable(resolve_path) or not callable(walk):
            raise TypeError('FileTools requires explicit path and traversal policies.')
        if not isinstance(run_id, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}', run_id):
            raise ValueError('run_id 格式无效。')
        if type(write_limit) is not int or write_limit < 1:
            raise ValueError('write_limit 必须是正整数。')
        if not callable(backup_root) and not isinstance(backup_root, (str, os.PathLike)):
            raise TypeError('backup_root must be a path or a zero-argument policy callback.')
        self.path, self._walk = resolve_path, walk
        self.backup_root, self.run_id, self.write_limit = backup_root, run_id, write_limit

    def _backup_directory(self):
        root = self.backup_root() if callable(self.backup_root) else self.backup_root
        return Path(root) / self.run_id

    def read_file(self, path, encoding='utf-8-sig', offset=0, max_bytes=262144):
        selected = self.path(path)
        if offset < 0 or not 1 <= max_bytes <= MAX_FILE:
            raise ToolError('range', '读取偏移或大小无效。')
        file_sha256 = None
        file_size = selected.stat().st_size
        with selected.open('rb') as handle:
            if file_size <= MAX_VERSIONED_FILE:
                # Page and version come from the same bytes, so a later
                # expected_sha256 refers exactly to what this page showed.
                whole = handle.read(MAX_VERSIONED_FILE+1)
                if len(whole) <= MAX_VERSIONED_FILE:
                    file_size, file_sha256 = len(whole), hashlib.sha256(whole).hexdigest()
                raw = whole[offset:offset+max_bytes+1]
            else:
                handle.seek(offset)
                raw = handle.read(max_bytes+1)
        limit = max_bytes
        while True:
            truncated = len(raw) > limit
            data, skipped = raw[:limit], 0
            if encoding.lower().replace('_','-') in ('utf-8','utf-8-sig','utf8'):
                # Offsets remain byte offsets even when the JSON budget shrinks a page.
                if offset > 0:
                    while skipped < 3 and skipped < len(data) and 0x80 <= data[skipped] <= 0xBF:
                        skipped += 1
                end = len(data)
                if truncated:
                    lead = end - 1
                    while lead > skipped and end - lead < 4 and 0x80 <= data[lead] <= 0xBF:
                        lead -= 1
                    if lead >= skipped and data[lead] >= 0xC0:
                        need = 2 if data[lead] < 0xE0 else 3 if data[lead] < 0xF0 else 4
                        if end - lead < need:
                            end = lead
                data = data[skipped:end]
            if truncated and not data:
                raise ToolError('range', '当前页不足以容纳下一个完整字符；请增大 max_bytes（UTF-8 建议至少 4 字节）。')
            # Keep trailing partial characters buffered for other multibyte text
            # encodings too; the next byte offset must point before that fragment.
            decoder = codecs.getincrementaldecoder(encoding)(errors='replace')
            content = decoder.decode(data, final=not truncated)
            pending = decoder.getstate()[0]
            if truncated and pending:
                data = data[:-len(pending)]
            if truncated and not data:
                raise ToolError('range', '当前页不足以容纳下一个完整字符；请增大 max_bytes。')
            if '\x00' in content:
                raise ToolError('binary_file', '该文件似乎不是文本；请使用适当的专用工具。')
            result = {'path':str(selected),'content':content,'offset':offset+skipped,'bytes_read':len(data),
                      'truncated':truncated,'next_offset':offset+skipped+len(data) if truncated else None,
                      'file_size':file_size,'file_sha256':file_sha256,'replacement_characters':content.count('\ufffd'),
                      'requested_max_bytes':max_bytes,'page_limited':limit < max_bytes}
            rendered_size = len(json.dumps({'ok':True,'result':result},ensure_ascii=False))
            if rendered_size <= MAX_READ_RESULT_CHARS:
                return result
            if limit <= 1:
                raise ToolError('result_size', '文件路径或结果元数据超过单页限制。')
            limit = max(1, min(limit-1, int(limit * MAX_READ_RESULT_CHARS / rendered_size)-1024))


    def list_directory(self, path='.', limit=500):
        selected = self.path(path)
        if not 1 <= limit <= 1000:
            raise ToolError('range', '目录结果上限必须为 1 到 1000。')
        items, skipped = [], 0
        for child in selected.iterdir():
            try:
                safe = self.path(str(child))
            except ToolError:
                skipped += 1
                continue
            entry = {'name':child.name,'directory':safe.is_dir()}
            try:
                info = child.stat()
                entry['modified'] = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(info.st_mtime))
                if not entry['directory']:
                    entry['size'] = info.st_size
            except OSError:
                pass
            items.append(entry)
            if len(items) > limit:
                break
        return {'path':str(selected),'items':items[:limit],'truncated':len(items)>limit,
                'truncation_reason':'result_limit' if len(items)>limit else None,'protected_items_skipped':skipped}


    def search_text(self, path, text, glob='*', max_results=100):
        import fnmatch
        selected = self.path(path)
        if not text or len(text)>2000 or not 1<=max_results<=200:
            raise ToolError('range','查询或结果上限无效。')
        matches, scanned, skipped = [], 0, 0
        rg = shutil.which('rg')
        deadline = time.monotonic()+20
        truncation_reason = None
        scan_state = {}
        candidates = [selected] if selected.is_file() else self._walk(selected,scan_state=scan_state)
        def result():
            reason = truncation_reason or scan_state.get('truncation_reason')
            return {'matches':matches,'files_scanned':scanned,'files_skipped':skipped,
                    'truncated':reason is not None,'truncation_reason':reason,'engine':'rg' if rg else 'python'}
        for file in candidates:
            if time.monotonic()>=deadline:
                truncation_reason = 'time_limit'
                break
            if not fnmatch.fnmatch(file.name,glob):
                continue
            try:
                safe = self.path(str(file))
                if safe.stat().st_size > MAX_FILE:
                    skipped += 1
                    continue
                if rg:
                    # External rg config can add --pre commands. This native
                    # search is read-only and must keep its fixed arguments.
                    found = subprocess.run([rg,'--no-config','--json','--fixed-strings','--max-count',str(max_results-len(matches)),
                        '--max-columns','2000','--',text,str(safe)],stdin=subprocess.DEVNULL,capture_output=True,
                        timeout=max(.1,deadline-time.monotonic()),creationflags=NO_WINDOW)
                    if found.returncode not in (0,1):
                        skipped += 1
                        continue
                    rows = []
                    for line in found.stdout.decode('utf-8',errors='replace').splitlines():
                        event = json.loads(line)
                        if event.get('type')=='match':
                            entry = event['data']
                            rows.append((entry['line_number'],entry['lines'].get('text','').rstrip('\r\n')))
                else:
                    data = safe.read_text(encoding='utf-8-sig',errors='replace')
                    if '\x00' in data:
                        continue
                    rows = [(number,line) for number,line in enumerate(data.splitlines(),1) if text in line]
            except subprocess.TimeoutExpired:
                truncation_reason = 'time_limit'
                break
            except (ToolError,OSError):
                skipped += 1
                continue
            scanned += 1
            for line_number,line in rows:
                matches.append({'path':str(safe),'line':line_number,'text':line[:2000]})
                if len(matches)>=max_results:
                    truncation_reason = 'result_limit'
                    return result()
            if scanned>=1000 or time.monotonic()>=deadline:
                truncation_reason = 'scan_limit' if scanned>=1000 else 'time_limit'
                break
        return result()


    def _write(self, selected, raw, expected_sha=None, create_only=False):
        if len(raw)>self.write_limit:
            raise ToolError('size','单次写入超过 '+str(self.write_limit//MAX_FILE)+' MiB 限制。')
        if create_only:
            return self._create(selected, raw)
        old_hash, backup = None, None
        if expected_sha is not None and not selected.exists():
            raise ToolError('conflict','文件在读取后已被删除或移动，已拒绝写入；请重新读取或改用 create_only 新建。')
        if selected.exists():
            if not selected.is_file() or selected.stat().st_size>20*MAX_FILE:
                raise ToolError('backup','只支持备份并覆盖不超过 20 MiB 的普通文件。')
            original = selected.read_bytes()
            old_hash = hashlib.sha256(original).hexdigest()
            if expected_sha is not None and old_hash!=expected_sha:
                raise ToolError('conflict','文件在读取后发生变化，已拒绝写入；请重新 read_file 查看当前内容后再改。')
            directory = self._backup_directory()
            directory.mkdir(parents=True,exist_ok=True)
            backup = directory/(uuid.uuid4().hex + '-' + selected.name)
            backup.write_bytes(original)
            backup.with_name(backup.name+'.json').write_text(json.dumps({'original_path':str(selected),'sha256':old_hash,'run_id':self.run_id},ensure_ascii=False),encoding='utf-8')
        selected.parent.mkdir(parents=True,exist_ok=True)
        temporary = selected.with_name('.'+selected.name+'.workbench-'+uuid.uuid4().hex+'.tmp')
        try:
            with temporary.open('xb') as handle:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
            if selected.exists() and hashlib.sha256(selected.read_bytes()).hexdigest()!=old_hash:
                raise ToolError('conflict','文件在备份后发生变化，已拒绝覆盖。')
            os.replace(temporary,selected)
        finally:
            if temporary.exists():
                temporary.unlink()
        return {'path':str(selected),'bytes_written':len(raw),'sha256':hashlib.sha256(raw).hexdigest(),
                'previous_sha256':old_hash,'backup':str(backup) if backup else None}


    @staticmethod
    def _create(selected, raw):
        """Create-if-absent: exclusive open, so a concurrent creator always wins."""
        selected.parent.mkdir(parents=True,exist_ok=True)
        try:
            handle = selected.open('xb')
        except FileExistsError:
            raise ToolError('exists','文件已存在，create_only 已拒绝覆盖；如需修改请先 read_file 再带 expected_sha256 写入。') from None
        try:
            with handle:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            # Only this call created the file; never leave a partial new file.
            try:
                selected.unlink()
            except OSError:
                pass
            raise
        return {'path':str(selected),'bytes_written':len(raw),'sha256':hashlib.sha256(raw).hexdigest(),
                'previous_sha256':None,'backup':None,'created':True}


    @staticmethod
    def _expected_sha(value):
        if value is None:
            return None
        digest = value.strip().lower()
        if not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise ToolError('arguments','expected_sha256 必须是 64 位十六进制 SHA256（read_file 返回的 file_sha256）。')
        return digest


    @staticmethod
    def _python_check(selected, raw, result):
        """Report (not block) syntax errors right after writing a Python file."""
        if selected.suffix.lower() not in ('.py', '.pyw'):
            return result
        import warnings
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')
                compile(raw, str(selected), 'exec', dont_inherit=True)
        except SyntaxError as error:
            result['syntax_check'] = 'failed'
            result['warning'] = ('文件已写入，但 Python 语法检查失败：第 ' + str(error.lineno) + ' 行，' + str(error.msg) +
                                 '。请核对语法并修复，或使用 backup 恢复；未执行此文件。')
        except ValueError:
            result['syntax_check'] = 'failed'
            result['warning'] = '文件已写入，但内容含空字节，不是有效的 Python 源码。'
        else:
            result['syntax_check'] = 'ok'
        return result


    def write_file(self, path, content, encoding='utf-8', expected_sha256=None, create_only=False):
        expected = self._expected_sha(expected_sha256)
        if create_only and expected is not None:
            raise ToolError('arguments','create_only 与 expected_sha256 不能同时使用。')
        selected = self.path(path,write=True)
        raw = content.encode(encoding)
        return self._python_check(selected, raw, self._write(selected,raw,expected,create_only=create_only))


    def edit_file(self, path, old_text, new_text, expected_count=1, encoding='utf-8', expected_sha256=None):
        expected = self._expected_sha(expected_sha256)
        selected = self.path(path,write=True)
        if not old_text or not 1<=expected_count<=10000 or selected.stat().st_size>self.write_limit:
            raise ToolError('edit','编辑原文不能为空，文件不得超过 '+str(self.write_limit//MAX_FILE)+' MiB。')
        original = selected.read_bytes()
        if expected is not None and hashlib.sha256(original).hexdigest()!=expected:
            raise ToolError('conflict','文件在读取后发生变化，已拒绝编辑；请重新 read_file 查看当前内容后再改。')
        old = original.decode(encoding)
        # read_file/model strings commonly use LF even when the file uses CRLF.
        # Match logical newlines but splice original character ranges; never
        # normalize the whole document, especially a deliberately mixed-EOL file.
        logical_old = old_text.replace('\r\n', '\n').replace('\r', '\n')
        pattern = re.compile(r'(?:\r\n|\r|\n)'.join(re.escape(part) for part in logical_old.split('\n')))
        matches = list(pattern.finditer(old))
        if len(matches)!=expected_count:
            raise ToolError('conflict','原文出现次数不符，已拒绝编辑；请重新读取文件。')
        logical_new = new_text.replace('\r\n', '\n').replace('\r', '\n')
        pieces, cursor = [], 0
        for match in matches:
            if '\n' not in logical_new:
                pieces.extend((old[cursor:match.start()], logical_new))
                cursor = match.end()
                continue
            eols = re.findall(r'\r\n|\r|\n', match.group())
            following = re.search(r'\r\n|\r|\n', old[match.end():])
            preceding = re.findall(r'\r\n|\r|\n', old[:match.start()])
            default_eol = eols[-1] if eols else (following.group() if following else (preceding[-1] if preceding else '\n'))
            lines = logical_new.split('\n')
            replacement = lines[0]
            for index, line in enumerate(lines[1:]):
                replacement += (eols[index] if index < len(eols) else default_eol) + line
            pieces.extend((old[cursor:match.start()], replacement))
            cursor = match.end()
        pieces.append(old[cursor:])
        raw = ''.join(pieces).encode(encoding)
        return self._python_check(selected, raw, self._write(selected,raw,hashlib.sha256(original).hexdigest()))


