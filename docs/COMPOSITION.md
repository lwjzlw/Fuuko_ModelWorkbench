# 作曲与 REAPER 实时编辑

在工作台里可以通过「工作插件」使用作曲与谱面工具，其他外部 CLI 也能直接在终端调用 `fuuko-compose`。默认采用分阶段推进、由你确认后再进入下一步的协作方式：**旋律节奏 → 和声低音 → 曲式配器 → 演奏制作细节**；如果明确要求一次性生成，也会按相应范围连续完成，局部修改则从对应阶段接续。

| 想做什么 | MW 工具箱入口 | 终端命令 |
|---|---|---|
| 分阶段创作、讨论旋律/和声/配器 | 作曲谱面 → `music_score_guide`（`topic="craft"`） | `fuuko-compose guide --topic craft` |
| 查看或记录曲风偏好与参考曲 | 同一工具传 `topic="preferences"` | `fuuko-compose guide --topic preferences` |
| 查看模板音源、控制器响应与候选音色 | 同一工具传 `topic="instruments"` | `fuuko-compose guide --topic instruments` |
| 起草、校验、生成新谱面与 REAPER 工程 | `music_score_example`、`music_score_validate`、`music_score_build` | `example`、`validate`、`build` |
| 在打开的 REAPER 工程中微调音符、控制器、轨道或包络 | TwelveTake → `music_live_inspect`、`music_live_edit`、`music_live_native` | `fuuko-compose live --help` |

## 在 REAPER 中实时编辑

在 REAPER 的 **Actions** 列表中搜索并运行 **`TwelveTake - MIDI Bridge.lua`**，然后在终端运行 `fuuko-compose live status` 检查连通状态。

- `live inspect`：列出当前工程与轨道；加 `--track 0` 列出该轨片段，`--track 0 --item 0` 读取音符和片段版本号（轨道、片段、音符索引均从 0 开始，拍位以四分音符为单位）。
- `live set`：精准调整单音或多音的音高、力度与起止拍位。例如在 PowerShell 中把第 2 个音移到 F4（MIDI 65）、后移并收短音尾：

```powershell
$clip = fuuko-compose live inspect --track 0 --item 0 | ConvertFrom-Json
fuuko-compose live set --project $clip.project --track 0 --item 0 --revision $clip.revision --note 1 --pitch 65 --start-beat 1.125 --end-beat 1.875
```

- `live ramp` / `live legato` / `live cc`：分别用于做一段音的力度渐强渐弱、连奏衔接以及写入表情/踏板等 CC 控制器（可用 `--controller 11` 读回 CC11）。
- `live native`：查询并直接调用底层 TwelveTake 原生工具（如 `fuuko-compose live native --query envelope`、`live native add_midi_note`），传入 `--args @note.json` 即可在当前工程执行。支持 stdio MCP 的其他客户端可直接复用 `live status` 输出的 `upstream_mcp` 配置。

需要把手动微调满意的结果固化进谱面以便后续重新 `build` 复现时，同步更新对应的谱面 JSON 即可。保存与撤销沿用 REAPER 自身的操作历史。

## 写谱、和声核对与分段试听

```powershell
fuuko-compose example --scene quiet-piano --out score.json
fuuko-compose validate score.json
fuuko-compose review score.json
fuuko-compose build score.json --out draft-v1
```

- **示例模板**：`quiet-piano`、`lantern-waltz`、`uneven-steps` 适合短句起稿，`corridor-return` 展示 32 小节动机发展与配器交接，生成的 JSON 可逐小节直接修改。
- **乐理与结构检查**：`review` 检查声部重叠、气口与节奏重复；`fuuko-compose theory score.json --start-bar 4 --limit 2` 可借助 `music21` 核对第 4–5 小节每个和弦拍内实际出现的音高与调性倾向（参考 [music21 分析文档](https://music21.org/music21docs/moduleReference/moduleAnalysisDiscrete.html)）。
- **演奏微动与表达**：段内手写声部支持 `groove`（如 `"flute":{"target":"notes","seed":7,"timing_ticks":4,"velocity":3}`）和 `velocity_curve`，持续音表情常用 CC1 / CC11，延音踏板用 CC64，渐慢可设 `"transition":"linear"`。完整语法见 `fuuko-compose guide`，协作规范见 [作曲技能](../skills/reaper-composition/SKILL.md)。
- **导出与选轨试听**：`build` 会在新目录输出谱面、分轨 MIDI（只导出 MIDI 可加 `--midi-only`）、REAPER 工程与清单。需要局部试听时，`fuuko-compose render draft-v1 --tracks flute,piano --bars 4-5` 可导出指定轨道与小节范围的合奏 WAV（保留延音与发送）；`compare A.wav B.wav --out ab.png` 可对照两轨能量分布，排查频段遮蔽。

<details><summary>环境配置（可选：REAPER 路径、music21 与 TwelveTake）</summary>

1. REAPER 路径、模板与个人曲风库路径保存在 `%APPDATA%/FuukoCompose/profile.json`；可用 `fuuko-compose doctor` 检查当前环境配置。
2. 如需和声分析功能，可在独立 Python 环境安装 `music21==10.5.2`，并用环境变量 `FUUKO_MUSIC21_PYTHON` 指向该解释器。
3. 如需 REAPER 实时编辑，可在独立 Python 环境安装 `twelvetake-reaper-mcp==1.11.0` 与 `mcp==1.30.0`（参见 [TwelveTake 1.11.0](https://github.com/TwelveTake-Studios/reaper-mcp/releases/tag/v1.11.0)），用环境变量 `FUUKO_TWELVETAKE_PYTHON` 指向该解释器；运行 `twelvetake-reaper-mcp --install-bridge` 后，把工作台根目录的 `music_live_bridge.lua` 复制为同目录下的 `TwelveTake - MIDI Bridge.lua`，并在 REAPER 的 Actions 窗口通过 **Load ReaScript** 载入。自定义数据目录可通过 `REAPER_BRIDGE_DIR` 指定。

</details>
