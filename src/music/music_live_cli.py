"""CLI for TwelveTake's focused MIDI edits and native tool catalog."""


def add_parser(commands):
    parser = commands.add_parser(
        "live", help="通过 TwelveTake 查看或编辑已打开的 REAPER 工程",
        description="先运行 status 查连接，再用 inspect 找轨道和片段。轨道、片段和音符索引均从 0 开始。",
    )
    actions = parser.add_subparsers(dest="live_action", required=True)
    actions.add_parser("status", help="查看 TwelveTake 安装、桥连接和启动办法")
    inspect = actions.add_parser("inspect", help="列出工程或轨道，指定 MIDI 片段后读取音符和 revision")
    inspect.add_argument("--track", type=int, help="轨道索引")
    inspect.add_argument("--item", type=int, help="轨道内的片段索引")
    inspect.add_argument("--controller", type=int, help="读取指定 MIDI CC 0–127，例如表情 11、踏板 64")
    inspect.add_argument("--channel", type=int, help="读取 CC 时选取的 MIDI 通道 0–15，默认 0")
    inspect.add_argument("--offset", type=int, default=0, help="从第几个音符开始读取，默认 0")
    inspect.add_argument("--limit", type=int, default=64, help="本页数量 1–128，默认 64")
    raw = actions.add_parser("native", help="搜索、查看或调用 TwelveTake 上游原生工具",
                             description="省略工具名列目录，给工具名查看即时参数，明确传 --args 才执行。原生操作针对 REAPER 活动工程。")
    raw.add_argument("tool", nargs="?", help="上游工具名，例如 add_midi_note")
    raw.add_argument("--query", default="", help="按工具名中的英文词搜索，例如 midi 或 envelope")
    raw.add_argument("--offset", type=int, default=0, help="从第几项开始列举，从 0 开始")
    raw.add_argument("--limit", type=int, default=20, help="每页工具数 1–64，默认 20")
    raw.add_argument("--args", metavar="JSON|@FILE|-", help="执行用的 JSON 对象。PowerShell 可用 @文件名 或 - 从管道读取；零参数操作用 {}")

    for action, description in (("set", "改一个音的音高、起点、终点或力度"),
                                ("velocity", "改一个音的起音力度"),
                                ("ramp", "按素材内的四分音符拍位渐强或渐弱"),
                                ("legato", "在所选拍位内延长音符，衔接至下一起音"),
                                ("cc", "在指定拍位插入或更新一个表情、踏板等 MIDI CC 点")):
        edit = actions.add_parser(action, help=description, description=description)
        edit.add_argument("--project", required=True, help="inspect 返回的工程标识（文件路径或未保存标签 ID）")
        edit.add_argument("--track", type=int, required=True, help="轨道索引，从 0 开始")
        edit.add_argument("--item", type=int, required=True, help="该轨的片段索引，从 0 开始")
        edit.add_argument("--revision", required=True, help="inspect 返回的片段版本，防止改到已变化的内容")
        if action == "cc":
            edit.add_argument("--controller", type=int, required=True, help="MIDI CC 0–127，例如表情 11、踏板 64")
            edit.add_argument("--channel", type=int, default=0, help="MIDI 通道 0–15，默认 0")
            edit.add_argument("--beat", type=float, required=True, help="相对素材起点的四分音符拍位")
            edit.add_argument("--value", type=int, required=True, help="该点控制器值 0–127")
        elif action in ("set", "velocity"):
            edit.add_argument("--note", dest="note_index", type=int, required=True, help="片段内的音符索引，从 0 开始")
            edit.add_argument("--velocity", type=int, required=action=="velocity", help="新力度 1–127")
            if action == "set":
                edit.add_argument("--pitch", type=int, help="新 MIDI 音高 0–127，例如 C4 为 60")
                edit.add_argument("--start-beat", type=float, help="新起音拍位，素材内四分音符单位")
                edit.add_argument("--end-beat", type=float, help="新结束拍位，素材内四分音符单位")
        else:
            edit.add_argument("--start-beat", type=float, required=True, help="纳入的最早起音拍位，素材内四分音符单位")
            edit.add_argument("--end-beat", type=float, required=True, help="纳入的最晚起音拍位，含此拍")
            edit.add_argument("--pitch-low", type=int, help="纳入的最低 MIDI 音高，含该音")
            edit.add_argument("--pitch-high", type=int, help="纳入的最高 MIDI 音高，含该音")
            edit.add_argument("--channel", type=int, help="只选这个 MIDI 通道，索引 0–15")
            if action == "ramp":
                edit.add_argument("--start-velocity", type=int, required=True, help="区域首个起音的力度 1–127")
                edit.add_argument("--end-velocity", type=int, required=True, help="区域末个起音的力度 1–127")
            else:
                edit.add_argument("--max-gap-beats", type=float, help="允许连接的最大间隔，单位为四分音符")


def run(args):
    import music_live

    action = args.live_action
    if action == "native":
        import json
        from pathlib import Path
        import sys
        import music_live_native
        arguments = None
        if args.args is not None:
            raw = args.args
            if raw.startswith("@"):
                with Path(raw[1:]).open(encoding="utf-8-sig") as source:
                    raw = source.read(50001)
            elif raw == "-":
                raw = sys.stdin.read(50001)
            if len(raw)>50000:
                raise ValueError("--args 的 JSON 超过 50000 字符。")
            try:
                arguments = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ValueError(f"--args 需要有效 JSON（第 {exc.lineno} 行第 {exc.colno} 列）。在 PowerShell 中可用 --args @文件名 或管道配合 --args -。") from exc
            if not isinstance(arguments,dict):
                raise ValueError("--args 需要 JSON 对象。")
        return music_live_native.run(args.tool,arguments,args.query,args.offset,args.limit)
    if action == "status":
        return music_live.status()
    if action == "inspect":
        cc = {}
        if args.controller is not None or args.channel is not None:
            cc = {"controller":args.controller, "channel":0 if args.channel is None else args.channel}
        return music_live.inspect(args.track, args.item, offset=args.offset, limit=args.limit, **cc)
    options = {name: value for name, value in vars(args).items()
               if name not in {"cmd", "live_action", "project", "track", "item"} and value is not None}
    return music_live.edit(action, args.project, args.track, args.item, **options)
