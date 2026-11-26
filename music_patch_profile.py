"""Describe the reviewed template and distinguish its settings from arranging suggestions."""
from pathlib import Path
import re

import music_reaper


# These labels and settings refer only to the template identified by TEMPLATE_SHA256.
# Starting registers are arranging suggestions in concert MIDI pitch (C4 = 60).
_PARTS = {
    "piano": ("SINE Ratio", "C3–E4 伴奏；旋律可上移", "写在和弦换位或句尾的踏板点要听清低音是否拖进下一个和弦。"),
    "guitar": ("SINE Strand 木吉他", "G2–E4 伴奏", "扫弦按音高依次进入。指弹时让低音和上方回答分开。"),
    "strings": ("SINE Helix", "G3–G5 铺底", "先选能跨和弦保留的音，遇长笛回答时可延后上声部。"),
    "flute": ("SINE Lucent", "G4–A5 主旋律", "按句法安排换气。与弦乐同区时，让持续声部在旋律起音处让位。"),
    "bass": ("SINE Crux", "E1–G3 低音", "先定强拍及换和弦的落点，再试级进连接。模板贝斯混响发送为零。"),
    "drums": ("MT Power Drum Kit", None, "按 MT 自身鼓表选音。冷启动可能需要在插件界面点 START。"),
    "percussion": ("SINE Gearbox Shaker", None, "用独立轨试听确认选定 MIDI 音高是否触发沙锤。"),
}


def instrument_guide():
    """Keep the reviewed template separate from the broader, maintained palette."""
    from music_compose import profile, library_documents
    result = {"topic": "instruments", "available": False, "tracks": {}, "palette": [],
              "selection": "先按作品需要主动建议乐器角色与音色，结合本机库存和有出处的补充候选供用户采纳。模板只是已配好的起点。palette 是带日期的记录，使用前核查安装、预设与技法；扫描到不等于已经试奏。七轨 JSON 编译器之外的编制可用 TwelveTake 在工程副本中建立。"}
    try:
        cfg = profile()
    except (OSError, ValueError):
        result["reason"] = "本机作曲配置无法读取。"
        return result
    try:
        result["palette"] = library_documents(cfg, ("音源.md",))
    except (OSError, ValueError):
        result["palette_note"] = "个人音源记录暂不可读；可先参考已核验模板，再检查 library 配置。"
    if not cfg.get("template"):
        result["reason"] = "本机尚未配置作曲模板。"
        return result
    try:
        result.update(describe(cfg["template"]))
        result["available"] = True
    except (OSError, ValueError):
        result["reason"] = "本机模板无法读取或与已核验版本不匹配；音源记录独立可用。"
    return result


def describe(path):
    digest, data = music_reaper._read_template(Path(path))
    if digest != music_reaper.TEMPLATE_SHA256:
        raise ValueError("Patch profile requires the reviewed FuukoMusic template")
    lines = data.decode("utf-8-sig").splitlines()
    spans = music_reaper._layout(lines)
    return_start, return_end, return_name = spans[-1]
    sends = {}
    for line in lines[return_start:return_end]:
        if line.startswith("    AUXRECV "):
            fields = line.split()
            sends[int(fields[1])] = float(fields[3])
    tracks = {}
    for index, (role, (start, end, name)) in enumerate(zip(music_reaper.ROLES[:-1], spans)):
        chunk = lines[start:end]
        fader = next(line.split() for line in chunk if line.startswith("    VOLPAN "))
        effects = [m[1] for line in chunk if (m := re.match(r'^      <VST "([^"]+)"', line))]
        patch, register, advice = _PARTS[role]
        tracks[role] = {"track_name": name, "documented_patch": patch, "fx_chain": effects,
                        "fader_linear": float(fader[1]), "pan": float(fader[2]),
                        "reverb_send_linear": sends.get(index, 0), "suggested_register": register,
                        "arranging_note": advice}
    tracks["piano"]["measured_response"] = (
        "Ratio C4 按住 1 秒后松键。CC64 保持到第 3 秒时，起音后 1.3–2.5 秒的湿声 RMS 比关闭踏板高 25.81 dB。")
    tracks["strings"]["measured_response"] = (
        "Helix E4 的 CC11 从 112 降至 36，已测相对 RMS 下降约 9.85 dB。另一组对照保持音头力度 80，"
        "CC1 从 43 升到 110，与全程 43 对照在 3–5.5 秒的湿声 RMS 高 16.55 dB。动态层和颤音尚待试听。")
    tracks["drums"]["measured_response"] = "独立 REAPER 冷启动实测，MIDI 36 在第二小节有起音，选轨 WAV 为全零。"
    return {"template_sha256": digest, "reverb_return": return_name, "tracks": tracks,
            "preset_source": "本机 FuukoMusic 的 REAPER/README.md 选音表及 REAPER/Mappings/Instrument-Articulation-Status.csv，音色库按用户选音记录。",
            "interpretation": "推子、声像、发送和 FX 名读自模板。建议音域用于编排起稿。精确采样音域、起音延时和 SINE 键位尚未测定。"}
