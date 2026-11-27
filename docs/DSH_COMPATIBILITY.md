# DSH 插件兼容说明（实验性）

Model Workbench 提供了面向 **DeepSeek Harness（DSH）纯工具插件** 与 **静态技能资源** 的实验性兼容层（基于 Node.js 伴随桥 `dsh_bridge/`）。

本兼容层并非完整的 Cordis 宿主运行时，仅支持明确界定的纯工具与静态技能子集。

## 支持范围分类

使用检查工具扫描包目录时，会按能力依赖将插件归为以下类别：

| 类别 | 说明 | MW 中的处理方式 |
|---|---|---|
| `pure_tool` | 仅声明 `inject: ['tools']` 并通过 `ctx.tools.register(defineTool(...))` 注册工具 | 静态扫描通过标为 `static_candidate`；经用户人工审阅入口文件哈希并在 `dsh_plugins.json` 登记后，可通过 Node 伴随桥实际加载与调用 |
| `skill_static` | 仅提供 `SKILL.md` 技能文本 | 输出技能导入清单；其中 DOCX / XLSX 两份只读技能已适配纳入工作台内置技能库 |
| `standalone_mcp_cli` | 通过 DSH 宿主挂载独立 MCP server 或外部 CLI | 标为 `unsupported` 并提示上游 MCP server 包信息；建议直接通过工作台内置的 **MCP 扩展** 配置对应 server |
| `deep_host` | 依赖会话状态、Agent 上下文、定时调度、记忆、UI 交互或第三方 Cordis 服务 | 标为 `unsupported`，报告缺失的宿主接口或服务 |
| `unknown` | 入口形态无法正面识别 | 默认拒绝启用，不标为受支持 |

## 内置 Office 只读技能

工作台内置技能库随附两项由 DSH Office 技能（MIT 许可）适配而来的只读技能，直接调用工作台原生文档与表格工具执行：

- `builtin:dsh-office-docx-read`：配合 `document_read` 按 `offset` / `max_chars` 分段读取和核对 Word（DOCX）正文（纯文本提取不包含排版视觉效果或隐藏 XML 部件）。
- `builtin:dsh-office-xlsx-read`：先用 `table_info` 查看工作表结构，再用 `table_read` 按工作表与行列区间读取 Excel（XLSX），明确区分公式文本与已缓存结果，不重算公式。

完整上游来源清单与许可证见 [`third_party/dsh-office/SOURCE.json`](third_party/dsh-office/SOURCE.json)。

## 检查与登记纯工具插件

运行要求：**Node.js ≥ 22.6**（需原生 TypeScript 类型剥离支持）。

### 1. 静态检查插件包

在工作台根目录运行检查脚本（不会执行插件代码）：

```powershell
python scripts/check_dsh_compat.py C:\path\to\dsh-plugin --json
python scripts/check_dsh_compat.py --fixtures --json    # 查看随附参考样本的检查结果
```

### 2. 手工审阅并登记

审阅确认插件源码及所引用的相对模块与依赖安全后，计算入口单文件的 SHA-256 校验值，并在 **工作台数据目录** 下的 `dsh_plugins.json` 中手动登记（工作台不会自动下载安装包，也不会让模型自行写入登记）：

```json
{
  "version": 1,
  "plugins": [
    {
      "id": "example-pure-tool",
      "entry": "C:/Projects/Plugins/example-pure-tool/lib/index.js",
      "sha256": "<审阅时算出的64位十六进制SHA-256>",
      "reviewed_by": "local-review",
      "enabled": true
    }
  ]
}
```

可先设 `"enabled": false` 仅查看元信息。在 **完全访问（full）** 模式下，工作台工具箱提供三个固定入口：

1. `dsh_catalog`：只读返回 `dsh_plugins.json` 的登记列表，不运行插件代码。
2. `dsh_describe`：启动伴随桥并加载指定已启用插件，返回工具描述与加载警告。
3. `dsh_call`：调用已加载插件的指定工具（单次默认超时 30 秒，工具箱上限 120 秒），返回结果会继续经过工作台脱敏和长度限制。

## 伴随桥协议与安全边界

- **本地 Shim 覆盖**：`dsh_bridge/` 为 `@deepseek-ai/cordis` 与 `@deepseek-ai/dsh-tools` 提供最小兼容层，支持 `ctx.tools.register`、`ctx.effect`、`ctx.logger` 与 `defineTool` 常用 JSON Schema 子集（`type`、`required`、`description`、`enum`、`items`、`properties`、`additionalProperties`、`default`，其中显式 `object` 节点须声明 `additionalProperties`）；其他内部模块或服务会返回结构化缺失错误，供插件自行按可选依赖降级或明确拒绝。
- **审阅哈希并非沙箱**：`sha256` 仅校验入口文件自身是否被修改，无法替代安全沙箱。插件与其中通过相对路径导入的本地模块、Node 内建模块或第三方依赖包都会按当前 Windows 用户权限运行；请务必完整审阅整个插件目录后再启用。
- **资源上限与进程树清理**：stdio 协议默认限制单次输出 64 KiB、单次执行默认 30 秒（桥底层最高支持 600 秒）。在 Windows 上，伴随桥托管在启用 `KILL_ON_JOB_CLOSE` 的 Job Object 内；发生取消、超时或关闭连接时，会连同子进程整树终止并作废本次桥实例，避免遗留后台进程。

## Python 直接调用示例

需要从 Python 脚本直接调用兼容检查或伴随桥时，可先导入工作台根目录的 `mw_paths` 再使用 `dsh_compat`：

```python
import mw_paths  # 将 src/<分组>/ 加入模块搜索路径
import dsh_compat

report = dsh_compat.inspect_package(r"C:\path\to\dsh-plugin")
if report["category"] == "pure_tool" and report["status"] == "static_candidate":
    entry = r"C:\path\to\dsh-plugin\src\index.ts"
    reviewed_sha = "<审阅时记录的 sha256>"
    with dsh_compat.BridgeClient(max_output_bytes=65536) as bridge:
        bridge.load(entry, reviewed_sha, config={})
        tools = bridge.describe()["tools"]
        try:
            out = bridge.call(tools[0]["name"], {"text": "hello"}, timeout_ms=10000)
        except dsh_compat.BridgeError as exc:
            # exc.code: invalid_arguments / tool_error / timeout / cancelled / output_too_large / ...
            print(exc.code, exc.message, "stopped=", exc.stopped)
```
