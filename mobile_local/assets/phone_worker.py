"""MW's one-command Termux worker. The APK supplies this module via explicit RUN_COMMAND.
No daemon, no public port, and no project or model content in process arguments.
"""
import codecs
import contextlib
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import select
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time

MIB = 1024 * 1024
MAX_FILE = 4 * MIB
MAX_TRANSFER = 128 * MIB
MAX_OUTPUT = 131072


def frame(sock, raw):
    sock.sendall(struct.pack('>I', len(raw)) + raw)


def exact(sock, count):
    result = bytearray()
    while len(result) < count:
        chunk = sock.recv(count - len(result))
        if not chunk:
            raise EOFError('手机工作台连接已关闭')
        result.extend(chunk)
    return bytes(result)


def receive(sock, maximum):
    length, = struct.unpack('>I', exact(sock, 4))
    if length > maximum:
        raise ValueError('传输内容过大')
    return exact(sock, length)


def send(sock, **obj):
    frame(sock, json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf8'))


def cancelled(sock):
    return bool(select.select([sock], [], [], 0)[0])


def valid_path(name):
    if not isinstance(name, str) or name.startswith('/') or '\\' in name or '\x00' in name or '..' in name.split('/'):
        raise ValueError('仅限项目内的相对路径')
    return Path(name)


def under(root, name, create_dirs=False):
    current = root
    for part in valid_path(name).parts:
        current = current / part
        if create_dirs:
            current.mkdir(exist_ok=True, mode=0o700)
        if current.is_symlink():
            raise ValueError('文件工具不跟随符号链接')
        if current.exists() and not (current.is_file() or current.is_dir()):
            raise ValueError('不支持特殊文件')
    return current


def workspace(project_id):
    if not re.fullmatch('[a-zA-Z0-9_-]{1,64}', project_id):
        raise ValueError('项目 ID 无效')
    return under(Path.home(), 'MW/projects/'+project_id, True)


def reader(src, limit):
    fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError('文件不是普通文件或超过大小限制')
        return os.fdopen(fd, 'rb')
    except BaseException:
        os.close(fd)
        raise


def contents(src):
    with reader(src, MAX_FILE) as f:
        data = f.read(MAX_FILE+1)
    if len(data)>MAX_FILE or b'\0' in data:
        raise ValueError('仅支持不超过 4 MiB 的 UTF-8 文本')
    return data


def digest(data):
    return hashlib.sha256(data).hexdigest()


@contextlib.contextmanager
def save_file(root, dest, revision=None, stopped=lambda: False):
    if dest == root:
        raise ValueError('请输入文件名')
    def live():
        if stopped():
            raise EOFError('操作已取消')
    # Serialize MW writes within this project. External editors can still race us.
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        while True:
            live()
            try:
                fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(.05)
        live()
        under(root, str(dest.parent.relative_to(root)), True)
        if not revision and (dest.exists() or dest.is_symlink()):
            raise ValueError('文件已存在，请核对当前版本')
        with tempfile.NamedTemporaryFile(prefix='.mw-staging-',dir=dest.parent,delete=False) as tmp:
            name=Path(tmp.name)
            try:
                yield tmp
                tmp.flush()
                live()
                under(root,str(dest.relative_to(root)))
                if revision:
                    if digest(contents(dest)) != revision:
                        raise ValueError('文件已变更，请重新读取后再保存')
                    os.chmod(name, stat.S_IMODE(dest.stat().st_mode) & 0o777)
                    live()
                    os.replace(name,dest)
                    return
                # Use no-replace rename when available. Some Android SELinux
                # policies disallow hard links even inside the app's own files.
                try:
                    import ctypes
                    rename=ctypes.CDLL(None,use_errno=True).renameat2
                except (ImportError,AttributeError):
                    rename=None
                if rename is not None:
                    live()
                    if rename(-100,os.fsencode(name),-100,os.fsencode(dest),1)==0:
                        return
                    error=ctypes.get_errno()
                    if error not in (errno.ENOSYS,errno.EINVAL,errno.EOPNOTSUPP,errno.EPERM):
                        raise OSError(error,os.strerror(error))
                try:
                    live()
                    os.link(name,dest)
                except OSError as exc:
                    if exc.errno not in (errno.EPERM,errno.EACCES,errno.EOPNOTSUPP):raise
                    tmp.seek(0)
                    live()
                    with dest.open('xb') as f:
                        try:
                            while chunk:=tmp.read(65536):
                                live()
                                f.write(chunk)
                            f.flush()
                        except BaseException:
                            if dest.exists() and os.path.samestat(os.fstat(f.fileno()),dest.lstat()):
                                dest.unlink()
                            raise
            finally:
                name.unlink(missing_ok=True)
    finally:
        os.close(fd)


def utf16_page(text, offset, limit):
    data = text.encode('utf-16-le')
    if not (isinstance(offset,int) and 0 <= offset <= len(data)//2 and isinstance(limit,int) and 1 <= limit <= MIB):
        raise ValueError('无效的分段参数')
    start, end = offset*2, min(len(data),(offset+limit)*2)
    if end < len(data) and 0xdc <= data[end+1] <= 0xdf:
        end += 2 if limit == 1 else -2
    return dict(content=data[start:end].decode('utf-16-le'), offset=offset, limit=limit,
                nextOffset=end//2, truncated=end<len(data))


def search(root, folder, query, stopped):
    if not isinstance(query, str) or not 1<=len(query)<=256:
        raise ValueError('请提供 1 到 256 个字符的搜索词')
    matches, skipped, count, total = [], 0, 0, 0
    queue = [folder]
    while queue:
        with os.scandir(queue.pop()) as entries:
            for entry in entries:
                if entry.name.startswith('.mw-staging-') or re.search(r'[\udc80-\udcff]',entry.name):
                    continue
                count += 1
                if count > 2048 or stopped():
                    return dict(matches=matches, skipped=skipped, truncated=True)
                path = Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    if entry.name not in {'.git','node_modules','.venv'}:
                        queue.append(path)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                total += min(entry.stat().st_size, MAX_FILE)
                if total > 16*MIB:
                    return dict(matches=matches, skipped=skipped, truncated=True)
                try:
                    lines = contents(path).decode().splitlines()
                except (ValueError, OSError):
                    skipped+=1
                    continue
                for number, line in enumerate(lines,1):
                    pos = line.find(query)
                    if pos >= 0:
                        matches.append(dict(path=str(path.relative_to(root)),line=number,text=line[max(0,pos-100):pos+300]))
                        if len(matches)==100:
                            return dict(matches=matches, skipped=skipped, truncated=True)
    return dict(matches=matches, skipped=skipped, truncated=False)


def shell(root, args, emit, stopped, device):
    cwd=under(root,args.get('cwd','.'))
    command=args['command']
    timeout=args.get('timeout',90)
    if not isinstance(command,str) or not command.strip() or len(command.encode())>120*1024:
        raise ValueError('命令不能为空或超过 120 KiB')
    if not isinstance(timeout,int) or not 1<=timeout<=600 or not cwd.is_dir():
        raise ValueError('请检查超时和目录')
    prefix=os.environ['PREFIX']
    env=dict(os.environ, PWD=str(cwd), MW_PROJECT=str(root), MW_PHONE=json.dumps(device,ensure_ascii=False))
    env.update(PATH=str(Path.home()/'.local/bin')+':'+prefix+'/bin:/system/bin')
    start=time.monotonic()
    command=r'''mw-phone() {
  case "${1:-}" in
    "") printf "%s\n" "$MW_PHONE" ;;
    device|battery|storage|memory)
      "$PREFIX/bin/python" -I -S -c 'import json,os,sys;print(json.dumps(json.loads(os.environ["MW_PHONE"]).get(sys.argv[1],{}),ensure_ascii=False))' "$1" ;;
    *) echo "mw-phone [device|battery|storage|memory]" >&2; return 2 ;;
  esac
}
if command -v proot-distro >/dev/null; then
  mw-ubuntu() {
    if [ "$#" -eq 0 ]; then echo "mw-ubuntu <命令> [参数…]" >&2; return 2; fi
    local guest="/workspace/${MW_PROJECT##*/}"
    proot-distro login --user mw --isolated --bind "$MW_PROJECT:$guest" --work-dir "$guest" \
      --env PATH=@TERMUX_GUEST_HOME@/.local/bin:/usr/local/bin:/usr/bin:/bin mw-cli -- "$@"
  }
  if ! command -v claude >/dev/null; then
    claude() { mw-ubuntu @TERMUX_GUEST_HOME@/.local/bin/claude "$@"; }
  fi
  if ! command -v qoderclicn >/dev/null; then
    qoderclicn() { mw-ubuntu @TERMUX_GUEST_HOME@/.local/bin/qoderclicn "$@"; }
  fi
fi
''' + command
    proc=subprocess.Popen([prefix+'/bin/bash','--noprofile','--norc','-c',command],
        cwd=cwd,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,start_new_session=True)
    output=[]
    decoder=codecs.getincrementaldecoder('utf8')('replace')
    size=0
    aborted=timed_out=truncated=False
    try:
        while True:
            aborted=stopped()
            timed_out=not aborted and time.monotonic()-start > timeout
            if aborted or timed_out:
                break
            if not select.select([proc.stdout],[],[],.12)[0]:
                if proc.poll() is not None:
                    break
                continue
            raw=os.read(proc.stdout.fileno(),8192)
            text=decoder.decode(raw,final=not raw)
            keep=text[:MAX_OUTPUT-size]
            truncated |= len(keep)!=len(text)
            if keep:
                size+=len(keep)
                emit(keep)
                output.append(keep)
            if not raw:
                # A command may close stdout and keep working.
                while proc.poll() is None and not stopped() and time.monotonic()-start<=timeout:
                    time.sleep(.08)
                if proc.returncode is not None:
                    break
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid,signal.SIGKILL)
        proc.stdout.close()
        proc.wait(timeout=3)
    return dict(ok=proc.returncode==0 and not (aborted or timed_out),output=''.join(output),exitCode=proc.returncode,
                timedOut=timed_out,cancelled=aborted,truncated=truncated,cwd=str(cwd.relative_to(root)),
                durationMs=int(1000*(time.monotonic()-start)))


def operate(sock, q, cli):
    root=workspace(q['project'])
    args=q['args']
    name=q['name']
    emit=lambda text:send(sock,chunk=text)
    stopped=lambda:cancelled(sock)
    if name=='shell':
        return shell(root,args,emit,stopped,q.get('device',{}))
    if name=='cli':
        return cli.launch(args['kind'],args['prompt'],args.get('session',''),args.get('model',''),
                          str(root),args.get('timeout',600),emit,stopped)
    if name=='cliStatus':
        return cli.status(args['kind'],str(root))
    if name=='workspace':
        return dict(ok=True,root=str(root))
    path=under(root,args.get('path','.'))
    result=dict(ok=True,path=str(path.relative_to(root)))
    if name=='list_files':
        rows=[]
        result.update(truncated=False)
        with os.scandir(path) as entries:
            for entry in entries:
                if entry.name.startswith('.mw-staging-') or re.search(r'[\udc80-\udcff]',entry.name):
                    continue
                if len(rows)>=1000:
                    result.update(truncated=True)
                    break
                if not entry.is_file(follow_symlinks=False) and not entry.is_dir(follow_symlinks=False):
                    continue
                info=entry.stat(follow_symlinks=False)
                rows.append(dict(name=entry.name,dir=entry.is_dir(follow_symlinks=False),size=info.st_size,
                    path=str(Path(entry.path).relative_to(root)),mtime=int(info.st_mtime*1000)))
        result['entries']=sorted(rows,key=lambda x:(not x['dir'],x['name'].lower()))
    elif name=='mkdir':
        under(root,result['path'],True)
    elif name=='read_file':
        data=contents(path)
        result.update(sha256=digest(data),size=len(data),**utf16_page(data.decode(),args.get('offset',0),args.get('limit',65536)))
    elif name=='write_file':
        data=args['content'].encode()
        if len(data)>MAX_FILE or b'\0' in data:
            raise ValueError('仅支持不超过 4 MiB 的 UTF-8 文本')
        rev=args.get('sha256')
        with save_file(root,path,rev,stopped) as f:
            f.write(data)
        result.update(created=not rev,size=len(data),sha256=digest(data))
    elif name=='search_files':
        result.update(query=args['query'],**search(root,path,args['query'],stopped))
    elif name=='upload':
        total=0
        with save_file(root,path,stopped=stopped) as f:
            send(sock,upload=True)
            while True:
                chunk=receive(sock,65536)
                if not chunk:
                    break
                total+=len(chunk)
                if total>MAX_TRANSFER:
                    raise ValueError('文件超过 128 MiB')
                f.write(chunk)
        result.update(size=total)
    elif name=='download':
        with reader(path,MAX_TRANSFER) as f:
            send(sock,download=True)
            while True:
                data=f.read(65536)
                frame(sock,data)
                if not data:
                    break
    else:
        raise ValueError('未知开发工具')
    return result


def main(cli):
    port,token=sys.argv[1:3]
    with socket.create_connection(('127.0.0.1',int(port)),timeout=8) as sock:
        sock.settimeout(30)
        sock.sendall(bytes.fromhex(token))
        try:
            q=json.loads(receive(sock,24*MIB))
            result=operate(sock,q,cli)
            send(sock,result=result)
        except (BrokenPipeError,ConnectionResetError,EOFError):
            return
        except Exception as exc:
            message=str(exc) if isinstance(exc,(OSError,ValueError,TimeoutError)) else '检查手机开发环境和工具参数'
            send(sock,error=(message or '执行失败')[:600])
