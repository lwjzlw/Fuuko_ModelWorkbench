# Workstation 连接检查

请先读 [Workstation 自建说明](../../../mobile_remote/README.md)。部署或重载外部站点需用户授权。网关、反向隧道和浏览器界面可独立于手机应用运行。

1. 在电脑打开 MW，确认本机能正常对话。用 `python mobile_remote/remote_paths.py state-dir` 和 `python mobile_remote/remote_paths.py ssh-host` 核对状态目录与别名。只查口令文件是否存在，不输出内容。
2. 检查本机 18767 是否由预期的网关在回环地址监听，确认 SSH 服务器允许反向转发，服务器 127.0.0.1 的 18767 端口没有其他占用。隧道使用已验证的 SSH 主机密钥和非交互登录。
3. 用浏览器打开自己的 HTTPS 站点下的 `/mw/`。页面打不开时检查 nginx 站点、静态文件路径、限流区域、证书和服务器错误日志。页面正常、接口返回 502 时先检查反向隧道和网关。仅向自己的 HTTPS 域名输入配对口令。
4. 若需重启网关，先说明连接会短暂中断，依次执行 `mobile_remote\Stop-MWRemote.ps1`、`mobile_remote\Start-MWRemote.ps1`。不要停止桌面 MW。网页更新仅替换静态资源，保留原站点备份。
5. [手机端发布页](https://github.com/lwjzlw/Fuuko_ModelWorkbench_Mobile/releases/latest)独立提供 APK。浏览器遥控不依赖 Android SDK。USB 传送失败时检查已安装版本的发布校验文件、本机 adb 连接和配对，不绕过版本校验。

## 检查完整会话迁移

- 在线接续走电脑网关。若导入报 413，检查单包是否超过 32 MiB，以及 nginx 是否为 `/mw/api/session/import` 保留单独的 33 MiB 限制。不要扩大其他普通 API 的上传限制。
- 暂存走同一域名的 `/mw/inbox/`。检查桌面 `local_settings.json` 中的 `remote_inbox_host` 是否与手机绑定的域名一致，只填域名。不设置时电脑不会访问暂存服务，也不影响在线接续。
- 站点返回 502 时检查暂存服务是否在服务器回环端口 18769 运行。401 时核对配对是否变更以及校验文件是否对应。不要打印口令或复制整个网关目录。409 时先核对已有暂存包的大小与总容量。若已在电脑导入，重试同一包会保留已有对话。排查期间不要点击发送，也不要重置配对或清除应用数据。
- 桌面领取和 USB 传送需在运行 MW 的 Python 环境安装 `python -m pip install -r mobile_remote/requirements.txt`。仅使用在线迁移可省略这一步。服务器暂存进程只需标准库。

开发或 CI 可在桌面项目根目录运行以下离线测试。加密依赖缺失时只跳过需要该库的测试。检查完整接续流程时应先安装依赖并确认没有跳过。

```powershell
python -B -m unittest discover -s tests -p test_public_inbox.py
python -B -m unittest discover -s tests -p test_mobile_session_relay.py
python -B -m unittest discover -s tests -p test_session_transfer.py
```
