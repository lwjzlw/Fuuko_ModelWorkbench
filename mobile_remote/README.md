# MW 工作台手机端与自建遥控

遥控工作区通过自建 HTTPS 服务器操作电脑上的模型工作台，电脑保存会话和模型配置。本机工作区在手机执行任务，另有独立的项目、会话和模型配置。网页只提供遥控。

源码用占位符代替域名、应用 ID 和服务器别名。部署前请用 `configure_remote.py` 填入自己的配置。如需让 AI 协助搭建或调试，可参考[部署指南](../skills/workbench-setup/references/mobile-remote.md)和[统一应用构建说明](android/README.md)。

## 结构

```
手机遥控工作区 ──HTTPS──> 你的服务器 nginx ──SSH 反向隧道──> 电脑上的网关 gateway.py ──> 工作台后台
                                   └─ /mw/      静态网页界面（web/）
                                   └─ /mw/api/  转发到 127.0.0.1:18767（隧道端口）
```

- `gateway.py`：只监听 127.0.0.1:18767，按白名单转发少量接口；写操作带幂等请求编号（结果不确定时不会重放）；独立的连接口令。
- `supervisor.py`：保持网关和 SSH 隧道运行（`Start-MWRemote.ps1` / `Stop-MWRemote.ps1`），不轮询会话。
- `web/`：手机界面（也可以直接用浏览器打开 `https://<你的域名>/mw/`）。
- `android/` 与 `../mobile_local/` 提供统一应用所需的 Java、前端和手机开发工具源码。打包前按[签名与构建说明](android/README.md)准备自己的签名。公开模板不含签名材料。
- 状态目录：`<工作台数据目录的上一级>\ModelWorkbenchRemote`（`python mobile_remote/remote_paths.py state-dir` 可查），里面有连接口令 `access-token.txt`、请求回执、心跳和签名密钥。不要分享。

## 准备

1. 一台有 HTTPS 证书和 nginx 的服务器，电脑能用 SSH 密钥免密登录（`~/.ssh/config` 里写一个 Host 别名）。
2. 换成你自己的值：
   ```
   python mobile_remote/configure_remote.py --host remote.你的域名 --app-id com.你的名字.mwremote --download-host 你的域名 --ssh-host 你的SSH别名
   ```
   先加 `--check` 看会改哪些文件。SSH 别名写进 `local_settings.json` 的 `remote_ssh_host`。需要 APK 时加 `--signer-sha256 你的证书指纹`。脚本同时为手机自带开发工具配置 Ubuntu 容器内的 mw 用户目录。
3. 构建 APK（需要 Android SDK build-tools 34 与 JDK 17，在 `local_settings.json` 填 `android_sdk`、`android_jdk`，或设 `ANDROID_SDK_ROOT`、`JAVA_HOME`）：
   ```
   python mobile_remote/android/build.py
   python mobile_remote/publish_release.py
   ```
   第二步按 `release-notes.json` 生成 `web/release.json`（版本、下载地址、SHA256）。
4. 服务器：把 `nginx.conf` 的内容放进你的 HTTPS 站点（`deploy_nginx.py` 是插入现有站点的参考脚本，先读懂再用），把 `web/` 和 APK 放到对应目录（`deploy_assets.py` 会先核对线上旧文件、备份后替换）。
5. 电脑：运行 `Start-MWRemote.ps1` 启动网关与隧道；想随登录启动，建一个“登录时运行该脚本”的计划任务。
6. 手机安装 APK，首次在「连接」里填 `access-token.txt` 里的口令。

## 更新

- 网页界面：改 `web/` 后升 `app.js` 里的 `WEB_VERSION`、`sw.js` 缓存名和 `index.html` 的版本号，更新 `release-notes.json`，用 `publish_release.py` 生成清单再部署；手机在「设置 → 更新」拉取，不用重装 APP。
- 网关：改 `gateway.py` 后 `Stop-MWRemote.ps1` 再 `Start-MWRemote.ps1`。
- APK：升 `AndroidManifest.xml` 的 `versionName` 与 `versionCode` 再构建；用同一个签名密钥才能覆盖安装。

## 安全

- 工作台后台只听 127.0.0.1；外网只能经你的 nginx 和这条隧道访问网关，网关再按白名单转发，不暴露来源密钥、模型参数或电脑路径。
- 遥控工作区不能结束电脑进程、改来源或读任意文件。电脑文件查看只限会话里出现过的文件，经一次性票据读取。
- 口令泄露时删除 `access-token.txt` 并重启网关，会生成新口令。

## 测试

在工作台目录运行 `python -m unittest tests.test_mobile_remote tests.test_mobile_settings tests.test_mobile_files tests.test_mobile_release tests.test_mobile_supervisor`，界面用例 `node tests\test_mobile_ui.cjs`、`node tests\test_mobile_settings_ui.cjs`、`node tests\mobile_catchup_ui.cjs`（需要 Playwright 与 Edge）。
