"""微信 4.x 附件（图片 .dat / 语音 SILK）解码模块。

设计目标：可被其他 Python 模块直接 import，不依赖第三方 CLI，不写微信目录。

对外接口
--------
sniff_format(data: bytes) -> str | None
    按文件头识别图片格式，返回 'jpg'/'png'/'gif'/'webp'/'bmp'/'heic'/'tif'，未知返回 None。

decode_image(dat_path: str, out_dir: str, name_hint: str = "") -> dict
    解密单个微信图片 .dat 到 out_dir，返回
    {"ok", "format", "out_path", "bytes", "method", "error"}。
    自动区分三种容器：
      * plaintext  —— 未加密（直接是图片）
      * xor-0xNN   —— 单字节 XOR（微信 3.x 老格式）
      * v2-aes-ecb —— 微信 4.x V2：15 字节头 + AES-ECB 首段 + 单字节 XOR 尾段
    V2 需要图片 AES 密钥时才可完整还原；无密钥时 error 明确写“需要图片密钥”。

extract_voice(waless_db_path: str, chat_name_id: int, local_id: int, out_dir: str) -> dict
    从已解密的 media_0.plain.db（VoiceInfo 表）按 (chat_name_id, local_id) 取明文
    SILK 写成 .silk，返回 {"ok","out_path","bytes","duration_hint","silk_to_wav",...}。

依赖：仅标准库 + pillow / numpy / cryptography（本机已装），不安装任何软件包。

已知限制（本机 WeChat 4.1.15.13 实测，2026-11-21）
--------------------------------------------------
1. V2 .dat 的 AES 密钥不在磁盘上。keys_found.json 里的是数据库密钥，不能解图片；
   实测把 20 个库密钥（原文/前 16/后 16/hex ASCII/md5/sha1/sha256 派生共 202 个候选）
   按 ECB 与 CBC(零 IV)、偏移 15/16/17/31/32/47/63 逐一试解首块，全部不匹配。
   微信进程内存扫描（5 个 Weixin.exe，约 1.8 GB 可读内存，可打印 ASCII 16/32 字符
   候选 6.2 万 + 纯字母数字候选 2.5 万）也未命中，推测密钥在“查看图片”后才懒加载，
   或不是可打印字符串。因此本模块在无密钥时无法还原 V2 图片首段（约前 1024 字节，
   含 JPEG/PNG 文件头），解出的图片不可用，会返回 ok=False 并在 error 里注明。
2. V2 的尾段是单字节 XOR（本机实测 key=0x26：3161 个 .dat 中 1644 个尾段 XOR 后以
   JPEG 结尾 FF D9 收尾、642 个以 PNG IEND 收尾），但仅凭尾段无法重建图片。
3. SILK -> WAV 未实现：本机有 ffmpeg 9.0，但 FFmpeg 不含 SILK 编解码器，也没有
   silk_v3_decoder/decoder.exe，故 silk_to_wav=False，且不安装任何软件。
4. V1 头（07 08 'V1' 08 07）按 3.x 固定密钥路径处理（md5("0")[:16]），本机无样本，
   未实测。
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import struct

__all__ = [
    "sniff_format",
    "decode_image",
    "extract_voice",
    "set_image_key",
    "get_image_key_status",
    "V2_SIG",
]

V2_SIG = b"\x07\x08V2\x08\x07"
V1_SIG = b"\x07\x08V1\x08\x07"
V1_FIXED_KEY = b"cfcd208495d565ef"          # md5("0")[:16]，微信 3.x V1 固定密钥
DEFAULT_XOR_KEY = 0x26                       # 本机 V2 尾段实测单字节 XOR 密钥
ENV_IMAGE_KEY = "WXMEDIA_IMAGE_KEY"

# 常见图片结尾，用于从文件尾反推单字节 XOR 密钥
_IMAGE_TAILS = {
    "jpg": b"\xff\xd9",
    "png": b"IEND\xaeB`\x82",
    "gif": b"\x00\x3b",
}

_IMAGE_KEY_CACHE: bytes | None = None

_HEIC_BRANDS = {
    b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1",
}


# --------------------------------------------------------------------------- #
# 格式识别
# --------------------------------------------------------------------------- #
def sniff_format(data: bytes) -> str | None:
    """按文件头识别图片格式，返回小写扩展名或 None。"""
    if not data or len(data) < 2:
        return None
    h = data[:32]
    if h[:3] == b"\xff\xd8\xff":
        return "jpg"
    if h[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if h[:6] in (b"GIF87a", b"GIF89a") or h[:3] == b"GIF":
        return "gif"
    if h[:4] == b"RIFF" and len(h) >= 12 and h[8:12] == b"WEBP":
        return "webp"
    if h[:2] == b"BM" and len(h) >= 14:
        size = struct.unpack_from("<I", h, 2)[0]
        offset = struct.unpack_from("<I", h, 10)[0]
        if 14 <= offset <= 1 << 24 and size > 26:
            return "bmp"
    if h[:6] in (b"II*\x00\x10\x00", b"MM\x00*\x00\x00"):
        return "tif"
    if len(h) >= 12 and h[4:8] == b"ftyp" and h[8:12] in _HEIC_BRANDS:
        return "heic"
    if h[:4] in (b"wxgf", b"wxam"):
        # 微信自有封装：wxgf=HEVC 裸流图片, wxam=语音/其他
        return "heic" if h[:4] == b"wxgf" else None
    return None


def _tail_xor_key(tail: bytes, fmt_hint: str | None = None) -> int | None:
    """用“图片正常结尾”反推尾段单字节 XOR 密钥。"""
    if not tail:
        return None
    for fmt, ending in _IMAGE_TAILS.items():
        if fmt_hint and fmt != fmt_hint:
            continue
        n = len(ending)
        if len(tail) < n:
            continue
        key = tail[-1] ^ ending[-1]
        if all((tail[-n + i] ^ key) == ending[i] for i in range(n)):
            return key
    return None


def _detect_xor_key(head: bytes) -> int | None:
    """用图片 magic 反推整文件单字节 XOR 密钥（3.x 老格式）。"""
    if len(head) < 4:
        return None
    probes = [
        (b"\xff\xd8\xff", "jpg"),
        (b"\x89PNG\r\n\x1a\n", "png"),
        (b"GIF89a", "gif"),
        (b"RIFF", "webp"),
    ]
    for magic, _ in probes:
        key = head[0] ^ magic[0]
        if all((head[i] ^ key) == magic[i] for i in range(min(len(magic), len(head)))):
            return key
    key = head[0] ^ 0x42  # BMP: 'BM'
    if len(head) >= 14 and (head[1] ^ key) == 0x4D:
        dec = bytes(b ^ key for b in head[:14])
        size = struct.unpack_from("<I", dec, 2)[0]
        offset = struct.unpack_from("<I", dec, 10)[0]
        if size > 26 and 14 <= offset <= 1 << 24:
            return key
    return None


# --------------------------------------------------------------------------- #
# 图片密钥（V2 用；可由调用方注入，或通过环境变量提供）
# --------------------------------------------------------------------------- #
def set_image_key(key: bytes | str | None) -> None:
    """注入 V2 图片 AES 密钥（bytes 或 hex/ascii 字符串）。传 None 清除。"""
    global _IMAGE_KEY_CACHE
    if key is None:
        _IMAGE_KEY_CACHE = None
        return
    if isinstance(key, str):
        s = key.strip()
        if len(s) in (32, 64) and all(c in "0123456789abcdefABCDEF" for c in s):
            raw = bytes.fromhex(s)
        else:
            raw = s.encode("utf-8", "replace")
    else:
        raw = bytes(key)
    if len(raw) not in (16, 24, 32):
        raise ValueError("AES 密钥长度必须是 16/24/32 字节，收到 %d" % len(raw))
    _IMAGE_KEY_CACHE = raw


def _get_image_key() -> bytes | None:
    """当前可用密钥：优先 set_image_key 注入，其次环境变量，最后 None。"""
    if _IMAGE_KEY_CACHE:
        return _IMAGE_KEY_CACHE
    env = os.environ.get(ENV_IMAGE_KEY, "").strip()
    if env:
        try:
            set_image_key(env)
        except ValueError:
            return None
        return _IMAGE_KEY_CACHE
    return None


def get_image_key_status() -> dict:
    """返回密钥可用性（不泄露密钥内容）。"""
    key = _get_image_key()
    return {
        "available": bool(key),
        "length": len(key) if key else 0,
        "source": ("injected" if _IMAGE_KEY_CACHE else ("env" if key else "none")),
    }


# --------------------------------------------------------------------------- #
# V2 容器解析
# --------------------------------------------------------------------------- #
def _parse_v2_header(data: bytes) -> dict:
    """解析 15 字节 V2 头，返回字段与各段偏移。"""
    aes_size, xor_size = struct.unpack_from("<II", data, 6)
    aligned = (aes_size // 16 + 1) * 16      # PKCS7 补齐后的密文长度
    header_len = 15
    off_aes = header_len
    off_raw = off_aes + aligned
    off_xor = len(data) - xor_size
    return {
        "signature": data[:6].hex(),
        "aes_size": aes_size,
        "xor_size": xor_size,
        "aligned_aes": aligned,
        "header_len": header_len,
        "raw_len": max(0, off_xor - off_raw),
        "shape_ok": off_raw <= off_xor <= len(data),
    }


def _aes_ecb_decrypt(key: bytes, blob: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    dec = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    return dec.update(blob) + dec.finalize()


def _unpad_pkcs7(blob: bytes) -> bytes:
    if not blob:
        return blob
    n = blob[-1]
    if 1 <= n <= 16 and blob[-n:] == bytes([n]) * n:
        return blob[:-n]
    return blob


def _write_out(out_dir: str, name: str, payload: bytes) -> str:
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, name)
    with open(path, "wb") as f:
        f.write(payload)
    return path


# --------------------------------------------------------------------------- #
# 图片解码
# --------------------------------------------------------------------------- #
def decode_image(dat_path: str, out_dir: str, name_hint: str = "") -> dict:
    """解密单个微信图片 .dat 到 out_dir。

    返回 {"ok": bool, "format": str|None, "out_path": str|None,
          "bytes": int, "method": str, "error": str|None}
    """
    result = {
        "ok": False,
        "format": None,
        "out_path": None,
        "bytes": 0,
        "method": "unknown",
        "error": None,
    }
    try:
        with open(dat_path, "rb") as f:
            data = f.read()
    except OSError as exc:
        result["error"] = "读取失败: %s" % exc
        return result

    if len(data) < 16:
        result["error"] = "文件过小（%d 字节），不是有效容器" % len(data)
        return result

    base = name_hint or os.path.splitext(os.path.basename(dat_path))[0]

    # --- 1) 直接是明文图片 ---
    fmt = sniff_format(data)
    if fmt:
        out = _write_out(out_dir, "%s.%s" % (base, fmt), data)
        result.update(ok=True, format=fmt, out_path=out, bytes=len(data), method="plaintext")
        return result

    # --- 2) V2（微信 4.x）---
    if data[:6] in (V2_SIG, V1_SIG):
        info = _parse_v2_header(data)
        if not info["shape_ok"]:
            result["method"] = "v2-invalid"
            result["error"] = (
                "V2 头字段与文件长度不自洽: aes_size=%d aligned=%d xor_size=%d 文件长=%d"
                % (info["aes_size"], info["aligned_aes"], info["xor_size"], len(data))
            )
            return result

        key = V1_FIXED_KEY if data[:6] == V1_SIG else _get_image_key()
        if not key:
            tail = data[len(data) - info["xor_size"]:] if info["xor_size"] else b""
            xk = _tail_xor_key(tail)
            result["method"] = "v2-need-key"
            result["error"] = (
                "V2 加密，需要图片密钥（AES）：头部 %s，aes_size=%d（首段 AES-ECB）、"
                "xor_size=%d（尾段单字节 XOR%s）。无密钥时无法还原首段图片头，"
                "可通过 set_image_key() 或环境变量 %s 注入。"
                % (info["signature"], info["aes_size"], info["xor_size"],
                   ("，实测 key=0x%02x" % xk) if xk is not None else "",
                   ENV_IMAGE_KEY)
            )
            result["detail"] = info
            return result

        aes_blob = data[info["header_len"]:info["header_len"] + info["aligned_aes"]]
        raw_blob = data[info["header_len"] + info["aligned_aes"]:len(data) - info["xor_size"]]
        tail = data[len(data) - info["xor_size"]:] if info["xor_size"] else b""
        try:
            plain = _unpad_pkcs7(_aes_ecb_decrypt(key, aes_blob))
        except Exception as exc:                    # noqa: BLE001 - 交由调用方判断
            result["method"] = "v2-aes-ecb"
            result["error"] = "AES 解密失败: %s" % exc
            return result
        xk = _tail_xor_key(tail)
        if xk is None:
            xk = DEFAULT_XOR_KEY
        plain = plain + raw_blob + bytes(b ^ xk for b in tail)
        fmt = sniff_format(plain)
        if not fmt:
            result["method"] = "v2-aes-ecb"
            result["error"] = (
                "解密后头部不是已知图片格式: %s（密钥可能错误，或容器结构不同）"
                % plain[:16].hex()
            )
            return result
        out = _write_out(out_dir, "%s.%s" % (base, fmt), plain)
        result.update(ok=True, format=fmt, out_path=out, bytes=len(plain),
                      method="v2-aes-ecb")
        return result

    # --- 3) 整文件单字节 XOR（微信 3.x）---
    xk = _detect_xor_key(data[:16])
    if xk is not None:
        plain = bytes(b ^ xk for b in data)
        fmt = sniff_format(plain)
        if fmt:
            out = _write_out(out_dir, "%s.%s" % (base, fmt), plain)
            result.update(ok=True, format=fmt, out_path=out, bytes=len(plain),
                          method="xor-0x%02x" % xk)
            return result

    result["method"] = "unknown"
    result["error"] = (
        "未识别的容器：首 16 字节 %s 既不是已知图片 magic，也不匹配单字节 XOR "
        "或 V2 签名（%s）" % (data[:16].hex(), V2_SIG.hex())
    )
    return result


# --------------------------------------------------------------------------- #
# 语音
# --------------------------------------------------------------------------- #
def _find_silk_decoder() -> list[str]:
    """查找本机已有的 SILK 解码器（不安装任何软件）。"""
    names = ["silk_v3_decoder.exe", "silk_v3_decoder", "decoder.exe", "silk2wav.exe"]
    found = []
    for name in names:
        path = shutil.which(name)
        if path:
            found.append(path)
    return found


def _silk_frames(data: bytes) -> int:
    """粗略统计 SILK v3 帧数（每帧 20ms）。"""
    i = 0
    if data[:1] == b"\x02":
        i = 1
    # SILK 魔数是 9 字符 "#!SILK_V3"（前面带 1 字节 0x02，共 10 字节）
    if data[i:i + 9] in (b"#!SILK_V3", b"#!SILK_V4"):
        i += 9
    frames = 0
    n = len(data)
    while i + 2 <= n:
        ln = data[i] | (data[i + 1] << 8)
        i += 2
        if ln <= 0 or i + ln > n:
            break
        i += ln
        frames += 1
    return frames


def extract_voice(waless_db_path: str, chat_name_id: int, local_id: int,
                  out_dir: str) -> dict:
    """从 media_0.plain.db 的 VoiceInfo 取明文 SILK 并落盘。

    返回 {"ok","out_path","bytes","duration_hint","silk_to_wav","error"}
    """
    result = {
        "ok": False,
        "out_path": None,
        "bytes": 0,
        "duration_hint": None,
        "silk_to_wav": False,
        "error": None,
    }
    uri = "file:%s?mode=ro" % waless_db_path.replace("\\", "/")
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        result["error"] = "打开数据库失败: %s" % exc
        return result
    try:
        row = conn.execute(
            "SELECT voice_data FROM VoiceInfo WHERE chat_name_id=? AND local_id=?",
            (chat_name_id, local_id),
        ).fetchone()
    except sqlite3.Error as exc:
        result["error"] = "查询 VoiceInfo 失败: %s" % exc
        return result
    finally:
        conn.close()

    if not row or not row[0]:
        result["error"] = "VoiceInfo 无 (chat_name_id=%s, local_id=%s) 记录" % (
            chat_name_id, local_id)
        return result

    blob = row[0]
    if isinstance(blob, memoryview):
        blob = blob.tobytes()
    elif isinstance(blob, str):
        blob = blob.encode("utf-8", "replace")

    frames = _silk_frames(blob)
    result["duration_hint"] = round(frames * 0.02, 2) if frames else None

    out = _write_out(out_dir, "voice_%s_%s.silk" % (chat_name_id, local_id), blob)
    result.update(ok=True, out_path=out, bytes=len(blob))

    decoders = _find_silk_decoder()
    if decoders:
        # 占位：找到解码器时才尝试转 WAV（本机未安装，未实测）
        result["silk_to_wav"] = False
        result["silk_decoder"] = decoders[0]
        result["error"] = "找到 SILK 解码器但未实现转码调用（未实测）"
    else:
        result["silk_to_wav"] = False
    return result
