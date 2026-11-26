# 作曲与 REAPER

MW 从「工作插件」进入，其他 CLI 可直接运行 `fuuko-compose`。默认逐阶段交用户采纳后再推进：**旋律节奏 → 和声低音 → 曲式配器 → 演奏制作细节**。明确要求一次完成时按该范围连续完成；局部修改从对应阶段接续。每阶段先准备可判断的草稿，采纳依据记入作品创作进度。

| 想做什么 | MW 工具箱 | 本机终端 |
|---|---|---|
| 分阶段创作、讨论旋律/和声/配器 | 作曲谱面 → `music_score_guide`，传 `topic="craft"` | `fuuko-compose guide --topic craft` |
| 查个人曲风、偏好和参考曲，接着补记反馈 | 同一工具传 `topic="preferences"`，按返回路径编辑 Markdown | `fuuko-compose guide --topic preferences` |
| 查本机音源、补充候选及模板控制器响应 | 同一工具传 `topic="instruments"`，只读模式可用 | `fuuko-compose guide --topic instruments` |
| 写一份新谱或修改已有 JSON | `music_score_example`、`music_score_validate`、`music_score_build` | `example`、`validate`、`build` |
| 在当前工程改音符、控制器、轨道或包络 | 搜索 TwelveTake → `music_live_inspect`、`music_live_edit`、`music_live_native` | `fuuko-compose live --help` |

## 编辑当前工程

在 REAPER 的 Actions 列表搜索并运行 **TwelveTake - MIDI Bridge.lua**。然后用 `fuuko-compose live status` 看是否连通。`live inspect` 列当前工程和轨道，`live inspect --track 0` 列该轨片段，`live inspect --track 0 --item 0` 返回音符和片段版本。轨道、片段和音符索引均从 0 开始。用于局部编辑的拍位是素材内的四分音符位置。

例如，想只把片段里的第二个音提到 F4、稍向后放并收短音尾，可以在 PowerShell 执行下列调用。MIDI 音高 65 是 F4。力度、音高和起止位置可以分别设置。`project` 对已保存的工程为路径，对新建标签为会话内标识。

```powershell
$clip = fuuko-compose live inspect --track 0 --item 0 | ConvertFrom-Json
fuuko-compose live set --project $clip.project --track 0 --item 0 --revision $clip.revision --note 1 --pitch 65 --start-beat 1.125 --end-beat 1.875
```

要改一组音，`live ramp` 可做起音力度渐变，`live legato` 可把音尾接向下一起音。两者均可按拍位、音高和 MIDI 通道限制范围。长音的表情和踏板可用 `live cc` 写控制器点，用 `live inspect --track 0 --item 0 --controller 11` 读回 CC11。每条命令的 `--help` 列出参数。保存与撤销沿用 REAPER 的操作。需要从原 JSON 再次生成同一效果时，把认可的改动也写回谱面。

新增音、调整轨道或写自动化包络时，用 `fuuko-compose live native --query envelope` 这样的查询找原生工具，或用 `fuuko-compose live native add_midi_note` 看参数。提供 `--args @note.json` 即在当前工程执行，采用该原生工具自己的定位参数。MW 完全访问模式的 `music_live_native` 提供同一入口。支持 stdio MCP 的其他客户端可直接用 `live status` 返回的 `upstream_mcp` 配置。[TwelveTake 1.11.0](https://github.com/TwelveTake-Studios/reaper-mcp/releases/tag/v1.11.0)

## 写谱与审阅

音源入口的 `tracks` 是已核验模板，`palette` 读取个人库 `音源.md`，包括模板外库存和有官方出处的补充候选。库存按日期维护，使用前核对预设/技法；主动给选择理由并交用户选定。更广的编制用 TwelveTake 建轨与编辑 RPP，七轨编译器不限制音乐设计。

个人曲风库随创作积累。通用偏好与各作品要求分组记录；范围不明先留单曲，通用化需用户明确表达或确认。反馈、候选改法、采纳、实现与试听结果分别记录，写后读回并同步作品进度及索引。Agent 作曲时按需查相关条目，收到明确反馈后在本轮更新并简短告知，无需用户另行提醒或逐次确认；具体约定见作曲技能。偏好条目注明适用范围与来源，参考曲可记录链接、片段时间及喜欢或想调整的具体声音。长的曲风分析按索引拆成独立文件。目录由本机 profile.json 的 `library` 指定，搬迁时复制整个目录并更新路径。

```powershell
fuuko-compose example --scene quiet-piano --out score.json
fuuko-compose validate score.json
fuuko-compose review score.json
fuuko-compose build score.json --out draft-v1
```

结构写在 `sections`，手写声部写在 `notes`。拍位以四分音符计，音符可跨小节。每小节可用一个和弦符号或一组拍内变化。例如 `Bm7b5 → E7 → Am`，或用 `C6/9/E` 指定转位。钢琴的 `open_pad` 和吉他的 `open_strum` 可将低音和上方和弦拉开。自动伴奏在 6/8 里有两个大拍，落在 0 和 1.5。

段内可给手写声部设置 `groove`。例如 `"flute":{"target":"notes","seed":7,"timing_ticks":4,"velocity":3}`，让起音与收音稍有变化，同一份谱重建时可复现。只想塑造句重音时也可写 `velocity_curve`。持续音的表情用 CC1 或 CC11，踏板用 CC64。末段需要渐慢时，在渐慢开始处给出当下速度，目标点写 `"transition":"linear"`。完整语法和可用织体见 `fuuko-compose guide`。

要看较长的结构，可用 `example --scene corridor-return`。32 小节共用一个三音动机，A′ 换低音与吉他，中段改由弦乐接句，末段用延留音推迟解决。导出的 JSON 可直接改任何一小节。`quiet-piano`、`lantern-waltz`、`uneven-steps` 适合从短句起稿。

`review` 可定位声部重叠、气口和节奏重复。`fuuko-compose theory score.json --start-bar 4 --limit 2` 用 music21 核对第 4–5 小节每个和弦持续期间实际出现的音。调性候选覆盖全曲。音符是否应该改，由它在整句中的作用决定。[作曲技能](../skills/reaper-composition/SKILL.md) · [music21 分析文档](https://music21.org/music21docs/moduleReference/moduleAnalysisDiscrete.html)

本机音色、发送及已测控制器响应见 `fuuko-compose guide --topic instruments`。诊断本机配置可用 `doctor`。REAPER 路径与模板位于 `%APPDATA%/FuukoCompose/profile.json`。

<details><summary>在另一台机器配置</summary>

music21 10.5.2 可装在独立 Python 环境中，用 `FUUKO_MUSIC21_PYTHON` 指向该环境的解释器。实时编辑使用独立环境中的 `twelvetake-reaper-mcp==1.11.0` 与 `mcp==1.30.0`，由 `FUUKO_TWELVETAKE_PYTHON` 指向解释器。运行该环境的 `twelvetake-reaper-mcp --install-bridge`，将发行包中的 `music_live_bridge.lua` 以 `TwelveTake - MIDI Bridge.lua` 的文件名放入同一 REAPER Scripts 目录，在 Actions 的 Load ReaScript 中加载它。自定义资源目录可通过 `REAPER_BRIDGE_DIR` 指向 Scripts 内的 `mcp_bridge_data`。

</details>

## 导出与按需试听

`build` 在新目录生成谱面、分轨 MIDI、REAPER 工程与校验清单。`--midi-only` 仅生成 MIDI 包。需要试听时，`fuuko-compose render draft-v1 --tracks flute,piano --bars 4-5` 返回两轨合奏的 WAV，保留原发送和选段前的延音。`compare A.wav B.wav --out ab.png` 可对照能量分布，定位可能盖住长笛或拖过和弦的片段，再用选轨试听辨认来源。循环接点可在 REAPER 开启重复播放，连听末小节至首小节。

轨道平衡、音量包络和淡出可在 TwelveTake 中按时间落点，随后保存定稿 RPP。再次 `build` 将从 JSON 和模板生成新工程；要从谱面复现的音符与 CC 改动可同步回 JSON。编辑后的工程可在 REAPER 内直接渲染。

本机 MT 鼓在新实例中可能需要点 START。模板音色的实测、可编辑参考工程及社区工具调查归入对应记录。模板与社区工具 · 编曲与控制器 · TwelveTake 与 music21 实测
