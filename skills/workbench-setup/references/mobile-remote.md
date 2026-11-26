# 手机遥控（MW 遥控）

配合 `SKILL.md` 使用。代码在 `<程序目录>\mobile_remote\`。对外部署（服务器、公网网页、APK 下载）都要先得到用户同意；本机网关和隧道的重启是可逆操作，但会让手机断开几秒，也先说明。

## 架构

```
手机 APP（WebView 外壳）/ 浏览器 ──HTTPS──> 服务器 nginx
     /mw/      静态网页界面（web/ 的副本）
     /mw/api/  ──> 127.0.0.1:18767（SSH 反向隧道的服务器端）──> 电脑上的 gateway.py ──> 工作台后台
```

| 部分 | 说明 |
|---|---|
| `gateway.py` | 只监听 127.0.0.1:18767；独立连接口令；按白名单转发少量 GET/POST 并过滤返回字段（不暴露来源密钥、模型参数、电脑路径）；写操作必须带 `X-Request-ID`，结果先记入回执库再转发，结果不明时不重放 |
| `supervisor.py` | 维护网关和 SSH 隧道两个子进程，写心跳 `supervisor-status.json`；读到状态目录里的 `stop.request` 就退出 |
| `Start-MWRemote.ps1` / `Stop-MWRemote.ps1` | 启动监督进程 / 写停止请求（只停这两个子进程，不碰工作台） |
| `remote_paths.py` | 状态目录、Android 工具、SSH 别名的唯一来源；`python remote_paths.py state-dir|android-sdk|android-jdk|android-avd-home|ssh-host|signing-dir` |
| `web/` | 手机界面；版本在 `app.js` 的 `WEB_VERSION`、`sw.js` 的缓存名、`index.html` 的版本显示 |
| `android/` | APK 外壳源码与无 Gradle 构建脚本 `build.py`；模拟器脚本 `emulator.py` |
| `publish_release.py` | 由构建回执和 `release-notes.json` 生成 `web/release.json` |
| `deploy_assets.py` / `deploy_nginx.py` / `nginx.conf` | 服务器端部署脚本与 nginx 片段（参考实现，先读懂再用） |
| `verify_live.py` | 只读核验线上：外壳 200、未授权 401、启动信息无敏感字段、下载哈希一致 |

状态目录 `<数据目录的上一级>\ModelWorkbenchRemote`（`MW_REMOTE_STATE` 可覆盖）：`access-token.txt`（连接口令，网关首次启动自动生成）、`requests.sqlite3`（写操作回执）、`supervisor-status.json`（心跳）、`android-signing\`（APK 签名密钥与密码，必须保留）。都不要分享或放进源码。

## 网关接口（手机能用的）

- GET：`/api/bootstrap`、`/api/ping`、`/api/chats`（`project_id`、`archived`）、`/api/chats/recent`、`/api/chat`、`/api/runs/active`、`/api/run`、`/api/models`、`/api/effort`、`/api/quota`、`/api/remote/status`、`/api/file`、`/api/file/ticket`。
- POST：`/api/chats`、`/api/send`、`/api/run/input`（可带 `attachment_ids`）、`/api/cancel`、`/api/quota`（refresh 最多 6 个并行；collapse）、`/api/chat/update`；附件 `POST /api/attachments`。
- 认证：`Authorization: Bearer <口令>`；连续失败会被限流。网关启动信息透传来源的 `supports_input`、`supports_images`、`supports_send_now`、`send_now_mode`、`supports_steer`，以及项目的 `kind`、`parent_project_id`。
- 改网关白名单时同步改 `tests\test_mobile_remote.py`、`tests\test_mobile_settings.py`。

## 首次配置（发布包）

1. `python mobile_remote\configure_remote.py --host <手机界面域名> --app-id <应用ID> [--download-host <下载域名>] [--ssh-host <SSH别名>] --check` 看改动，去掉 `--check` 执行。它把占位符 `remote.example.invalid`、`download.example.invalid`、`com.example.mwremote` 换成真实值并移动 Java 包目录；SSH 别名写进 `local_settings.json` 的 `remote_ssh_host`。
2. 电脑能用密钥免密登录服务器（`~\.ssh\config` 里的 Host 别名），服务器上有 python3（隧道租约脚本用）。
3. 构建 APK：`local_settings.json` 填 `android_sdk`、`android_jdk`（或环境变量），`python mobile_remote\android\build.py`，再 `python mobile_remote\publish_release.py`。
4. 服务器：nginx 引入 `nginx.conf` 的 location（`/mw/` 静态、`/mw/api/` 反代到 127.0.0.1:18767、限流），把 `web\` 与 APK 放到对应目录。
5. 电脑：`Start-MWRemote.ps1`；随登录启动可建计划任务（登录时运行 `powershell -NoProfile -ExecutionPolicy Bypass -File <程序目录>\mobile_remote\Start-MWRemote.ps1`）。
6. 手机装 APK，「连接」里填 `access-token.txt` 的口令。

## 日常操作

| 要做的事 | 怎么做 |
|---|---|
| 看网关是否在跑、版本 | 任意请求的响应头 `Server: MWRemote/<版本>`（未授权的 401 也带）；`supervisor-status.json` 的心跳时间 |
| 重启网关（改了 gateway.py） | `Stop-MWRemote.ps1`，等子进程退出，再 `Start-MWRemote.ps1`（或运行登录计划任务）。从 CLI 会话里启动时先清掉 `MW_*` 环境变量，计划任务方式最干净 |
| 发布网页新版本 | 升 `WEB_VERSION`、`sw.js` 缓存名、`index.html` 版本；改 `release-notes.json`；`publish_release.py`；按部署脚本同步到服务器（先核对线上文件与上次发布回执一致，备份后替换）；`verify_live.py` 核验 |
| 发布 APK 新版本 | 升 `AndroidManifest.xml` 的 versionName/versionCode → `build.py` → `publish_release.py` → 部署；必须用同一签名密钥 |
| 换连接口令 | 删除 `access-token.txt` 后重启网关；手机重新填写 |
| 只查线上是否一致 | `python mobile_remote\verify_live.py --output <输出.json>`（只读） |

手机界面和电脑界面共用一段额度视图代码（`QUOTA_MODEL_START`…`QUOTA_MODEL_END`），两边必须逐字一致（`tests\test_quota_model.cjs` 校验）。

## 排错

| 现象 | 查什么 |
|---|---|
| 手机显示“未连接电脑” | 电脑开机且已登录；`supervisor-status.json` 心跳是否新；网关 `127.0.0.1:18767` 是否应答；隧道子进程是否在；服务器 nginx 是否把 `/mw/api/` 反代到 18767 |
| 401 | 口令不对或已更换；连续失败会限流一段时间 |
| 某功能提示“电脑端需要更新” | 工作台后台还是旧代码（`/api/ping` 的 `stale`），请用户关窗重开 |
| 收起额度卡片失败 | 工作台版本过旧或网关仍是旧版本，重启网关 |
| 隧道反复重连 | SSH 别名、密钥、服务器上的 python3；网络切换后旧的转发端口可能占用（租约脚本会清理自己的会话） |
| APK 无法覆盖安装 | 签名密钥变了（不同的 `android-signing`）或 versionCode 没有提高 |

## 测试

`python -m unittest tests.test_mobile_remote tests.test_mobile_settings tests.test_mobile_files tests.test_mobile_release tests.test_mobile_supervisor tests.test_mobile_android_build tests.test_mobile_android_update tests.test_mobile_native_guard`（从 `tests` 目录运行时去掉 `tests.` 前缀）；界面：`node tests\test_mobile_ui.cjs`、`tests\test_mobile_settings_ui.cjs`、`tests\mobile_catchup_ui.cjs`、`tests\mobile_effort_ui.cjs`、`tests\test_quota_model.cjs`。
