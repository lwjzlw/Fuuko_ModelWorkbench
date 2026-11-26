# DSH 插件兼容：明确子集（实验性，0.6.11）

上游源码基线：deepseek-harness `f3803c96974ad4a94195fb97e5c637e9c2a3afe3`（package 版本 0.2.2-alpha.2）。
契约来源：[插件入口](https://github.com/deepseek-ai/deepseek-harness/blob/f3803c96974ad4a94195fb97e5c637e9c2a3afe3/docs/user/develop/basic/index.md)、[工具契约](https://github.com/deepseek-ai/deepseek-harness/blob/f3803c96974ad4a94195fb97e5c637e9c2a3afe3/docs/cookbook/adding-a-tool.md)。
另参考（只读）：原项目评测目录安装的官方运行时 `@deepseek-ai/dsh-tools@0.2.1-rc.2`。它与源码基线不是同一版本，只用于核对 `defineTool` 的行为。

这不是 Cordis 宿主，也不声称兼容整个生态。

## 分层与状态

| category | 含义 | 本子集的处理 |
|---|---|---|
| `skill_static` | 只提供 SKILL.md 资源（或技能 provider） | `skill_manifest()` 输出导入清单，`status=import_only`；经单独审阅的两份 Office 只读适配已进入原生技能库，见下节 |
| `standalone_mcp_cli` | 通过 DSH 宿主挂载 MCP/CLI | `status=unsupported`，附 `mcp_wrap_hint`（上游 server 包和固定版本）；应直接用工作台 MCP 扩展包装上游 server |
| `pure_tool` | 只用 `inject:['tools']` + `ctx.tools.register(defineTool(...))` | 静态扫描通过时为 `static_candidate`；经审阅的入口由 bridge 实际 load/describe/call 验证后才算可用（另行记录） |
| `deep_host` | 依赖会话、agent、调度、记忆、UI、服务类等 | `status=unsupported`，列出缺失的服务、宿主模块、`ctx.*` 用法和 `exec.agent` |
| `unknown` | 无法正面识别 | 永远不会标成 supported |

`inspect_package` 只扫描入口文件，靠正则识别，可能漏掉别名、相对模块、动态属性访问和计算式 import。所以结果一律带 `analysis=static_entry_scan` 和 `runtime_verified=false`。

## Node 伴随桥（dsh_bridge/）

- 协议 `mw-dsh-tool-bridge/1`：stdio 上逐行传 JSON，操作有 `load`、`describe`、`call`、`cancel`、`status`、`shutdown`。错误统一为 `{code, message}`。
- 受支持的服务只有 `tools`。宿主接口有 `ctx.tools.register`、`ctx.effect`、`ctx.name`、只记录诊断的 `ctx.logger`，以及 `exec.{callId,name,arguments,token,signal}`；其余 `ctx.*` 报 `unsupported_host_api`。
- 模块：`@deepseek-ai/cordis` 和 `@deepseek-ai/dsh-tools` 映射到本地 shim。`dsh-typert-protocol` 仅有明确拒绝服务构造的 shim，供插件自行处理缺失服务；没有实现 Typert 服务。其他 `@deepseek-ai/*` 运行时 import 报 `unsupported_dependency`。
- `defineTool` shim 支持的 schema 子集：type、required、description、enum、items、properties、additionalProperties、default。显式 object 节点必须声明 `additionalProperties`，与官方 0.2.1-rc.2 的实测行为一致。未知关键字或选项（如 `pattern`、`timeoutMs`）报 `unsupported_schema`。
- 入口必须是单个文件，并提供审阅时的 SHA-256（`entry_not_reviewed`）。不接受目录或包名，也不自动安装包。这个哈希只覆盖入口文件；相对模块、普通包和 Node 内建模块仍可能被代码加载，登记前须一起审阅和固定依赖。这不是沙箱，也未消除检查到实际 import 的文件竞争。
- 上限：输出默认 64 KiB（`output_too_large`）；单次调用超时默认 30 s，最长 600 s；协议行 1 MiB（bridge 侧）/ 4 MiB（host 侧）；stderr 只保留 16 KiB；load、describe 和 close 的等待都有上限。
- 停止语义（保守）：execute 的 Promise 已 settle，并不能证明它启动的子进程或定时器已经停止。所以任何 `cancelled`、`timeout` 或 `stop_unconfirmed`，host 都会终止整个本桥拥有的 Windows Job Object（KILL_ON_JOB_CLOSE）进程树，之后客户端作废（`bridge_poisoned`），不再复用。只有进程确已退出才报 `stopped=True`，否则报 `stopped=False`，上层应视为仍在运行。host 等待超时（`host_timeout`）同样会终止整棵树。`close()` 无论 bridge 是否正常退出，最后都会终止 Job。POSIX 上用新会话加 killpg，这条路径未在本机验证。
- 运行需要 Node ≥ 22.6（type stripping），本机为 v24.6.0。

## 官方插件兼容报告（固定源码静态核对）

| 插件（f3803c9） | 结论 | 依据 |
|---|---|---|
| `@deepseek-ai/dsh-tool-todo` | deep_host / unsupported | `inject` 含 `sessionProjections`；写入 `exec.agent.session`；运行时依赖 schemastery、zod。bridge 实际 load 时被结构化拒绝 |
| `@deepseek-ai/dsh-tool-ask-user` | deep_host / unsupported | 依赖 `userQuestions` 服务（UI 交互）和 `exec.agent` |
| `@deepseek-ai/dsh-experimental-browser-use-playwright-mcp` | standalone_mcp_cli / unsupported | 通过 `mountSessionMcp` 挂载 `@playwright/mcp@0.0.80`。建议路径：用工作台 MCP 扩展直接运行该固定版本 server（本轮未安装、未运行） |
| `@deepseek-ai/dsh-skill-office` | skill_static / import_only | 7 个 SKILL.md 可列入导入清单；其中 DOCX/XLSX 已单独适配为两份原生只读技能。provider 中 LibreOffice Kit 运行时注入的部分不在本子集内 |
| 受控夹具 `pure-text-tools` | pure_tool / static_candidate，并已经 bridge 实测 | describe/call/错误/取消/超时/输出上限均有测试；同一组定义也能被官方 0.2.1-rc.2 的 `defineTool` 接受 |

在抽样的官方插件里，没有一个能被这个最小桥直接承载：工具插件普遍依赖 agent、session 或 UI 服务。当前真正可运行的价值有两项：检查器给出的分层诊断，以及第三方纯工具插件经审阅后的执行路径。

## 已接入的 Office 静态技能（2026-10-30）

- `builtin:dsh-office-docx-read`：按 document_read 的 offset/max_chars 读取和核对 DOCX 正文；文本读取不能证明视觉排版或未读取的 OOXML 部件完整。
- `builtin:dsh-office-xlsx-read`：先 table_info，再按工作表、行列范围 table_read；区分公式文本、已有缓存、缺失缓存，不进行公式重算。

两入口以固定 `f3803c9` 的 Office 原文为参考进行适配，版本 1.0；完整来源、原文及 MIT 许可在 [来源清单](third_party/dsh-office/SOURCE.json)。每个技能目录另随附 LICENSE，复制运行资产时保留许可。没有引入 Cordis provider、LibreOffice、脚本安装器或资源读取 helper；技能工具只提供适配正文，不自动加载旁边的来源资料。

已验证 NativeTools→toolbox→技能库发现、中文搜索、哈希绑定分页、停用与链接边界；通过真实文档工具读取合成 DOCX 三段分页正文、两张 XLSX 工作表、数据类型和公式缓存，原件 SHA 保持。相关产品回归 38 项通过。这是工具链和受控文件验证，未完成真实用户文档、编辑、重算或视觉渲染验收。证据见 本批报告。

## 工作台工具箱

完全访问模式提供三个固定入口，均经现有 `toolbox` / `toolbox_call` 调用，不为每个插件扩充常驻工具定义：

1. `dsh_catalog`：只读主机登记信息，不执行插件代码。
2. `dsh_describe`：初始化登记插件，返回工具参数与加载诊断。
3. `dsh_call`：执行一个工具，默认 30 秒，最长 120 秒；成功、失败、取消后都结束本次拥有的进程树。插件开关在每次调用前重新检查。

登记文件为工作台数据目录内的 `dsh_plugins.json`。当前没有自动安装或模型自行登记入口。格式如下，路径和哈希填写为实际审阅过的文件；`enabled=false` 可先只查看登记项：

```json
{
  "version": 1,
  "plugins": [{
    "id": "live-data",
    "entry": "C:/Projects/Plugins/dsh-live-data/lib/index.js",
    "sha256": "1d071309f8591dfc31103612b38049deec8af217f81fd635a6d0da592d48be9f",
    "reviewed_by": "local-review",
    "enabled": false
  }]
}
```

`load` 字段保留初始化警告和网络模式；成功的工具协议回执不保证数据请求成功，还需检查 `result.network` 和插件的 `output.error`。工具结果继续经过工作台脱敏和大小限制。`fixture/deny` 网络模式只拦截全局 fetch，不限制 Node 网络模块或子进程，不能当网络沙箱使用。

## 真实社区插件试点

[uckkk/dsh-live-data](https://github.com/uckkk/dsh-live-data/tree/91e8bb5f8826d81ab67c936ef4b6ce05f2118af2)，版本 0.1.1，MIT。11 份固定上游文件及许可保存在 `dsh_bridge/fixtures/community-uckkk-dsh-live-data`，`SOURCE.json` 保存提交、Git blob 和文件哈希。

实际加载其原始 `lib/index.js` 并注册 10 个工具。离线受控响应验证了 `fx_live / weather_live / npm_live / pypi_live` 的真实解析代码和 `index_live` 无效参数路径；另一次公开联网调用中，汇率、天气、npm、PyPI、GitHub 五个工具返回 HTTP 200 数据。这只证明该次连接可用，不代表长期稳定性。其余五项工具未完成数据调用验收。

设置面板与 `LiveDataService` 不支持；插件自身捕获服务构造失败后使用内置默认配置，桥把降级作为加载警告返回。原 DSH 用户自定义配置不会生效。调用代码与 Node 进程按当前用户权限运行。

## Python 接入示例

```python
import dsh_compat

report = dsh_compat.inspect_package(r"D:\path\to\reviewed\package")
if report["category"] == "pure_tool" and report["status"] == "static_candidate":
    entry = r"D:\path\to\reviewed\package\src\index.ts"
    reviewed_sha = "<审阅时记录的 sha256>"
    with dsh_compat.BridgeClient(max_output_bytes=65536) as bridge:
        bridge.load(entry, reviewed_sha, config={})
        tools = bridge.describe()["tools"]          # name/description/inputSchema
        try:
            out = bridge.call(tools[0]["name"], {"text": "a b"}, timeout_ms=10000)
        except dsh_compat.BridgeError as e:
            # e.code: invalid_arguments / tool_error / timeout / cancelled / output_too_large / ...
            # e.stopped is True only after the owned process tree was terminated.
            ...
```

命令行：`python scripts/check_dsh_compat.py <package_dir> [--json]`，或用 `--fixtures` 检查内置的固定样本。

2026-10-30 开发顺序补充：两份 Office 静态技能的只读范围来自当前已经验证的原生能力，不是项目长期限制。后续可以继续接入可编辑工具与社区工具包；当前先完成子代理修订、性能问题定位和缺陷修复。新的写入、重算或渲染能力须分别完成真实工具链验证后再标为已支持。
