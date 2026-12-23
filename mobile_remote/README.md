# Workstation · 通过浏览器遥控电脑

这个可选组件随 Windows 版 MW 发布。在手机浏览器中打开自己的 HTTPS 地址即可使用。电脑端保存会话、运行任务，网页只连接你部署的网关。桌面程序无需手机也能工作。

[Android 独立应用](https://github.com/lwjzlw/Fuuko_ModelWorkbench_Mobile)有自己的[下载页](https://github.com/lwjzlw/Fuuko_ModelWorkbench_Mobile/releases/latest)和构建说明。手机本机工作区可以独立使用。若要连接电脑，先部署以下网关。

## 自建 HTTPS 入口

1. 在电脑启动 MW。服务器需要已配置 HTTPS 的 nginx、Python 3 和支持反向端口转发的 SSH 服务。请用独立域名托管遥控页，避免同源第三方脚本获取配对口令。
2. 在电脑的 SSH 配置中设置 Host 别名 `mw-remote-server`。也可在程序目录 `local_settings.json` 中指定 `remote_ssh_host`。核对服务器身份并配置密钥认证，确认 `ssh -o BatchMode=yes -o StrictHostKeyChecking=yes mw-remote-server true` 成功。
3. 仅将本目录中的 `web/` 及其子目录复制至服务器 `/var/www/mw-remote/web/`，保留相对路径。配置 [nginx.conf](nginx.conf) 中的路径，将其作为片段包含在对应的 HTTPS server 块内。该片段使用以下两个限流区域，可在 nginx 的 http 块内声明，已有同名区域时复用。

   ```nginx
   limit_req_zone $binary_remote_addr zone=mwremote_per_ip:10m rate=20r/s;
   limit_conn_zone $binary_remote_addr zone=mwremote_conn_per_ip:10m;
   ```

4. 先备份站点，执行 `nginx -t`，通过后再重载。不要向公网开放 18767、MW 主服务或数据目录。服务器只需对外提供 HTTPS 和受限 SSH。
5. 在电脑的 MW 根目录运行 `.\mobile_remote\Start-MWRemote.ps1`。它会启动网关和反向隧道，在本机和服务器分别使用回环地址的 18767 端口。停用时运行 `.\mobile_remote\Stop-MWRemote.ps1`。
6. 打开 `https://你的域名/mw/`。电脑上用 `python mobile_remote/remote_paths.py state-dir` 查看状态目录。自行打开其中的 `access-token.txt`，仅在你的配对页输入。口令允许远程操作工作台，不要贴到聊天、网址、日志或代码库中。

## 可选 USB 传送

使用支持 USB 接收、且已与此电脑配对的 Android 公开版。电脑需有 Python、Tk、cryptography 和 adb。仅连接要接收的那台 USB 手机，在桌面 MW 已启动的情况下运行 `python mobile_remote/send_profiles.py`。在手机的 Mobile 设置中选择「从电脑接收」，核对设备与来源后，在电脑点「发送到手机」。

发送器会联网从手机仓库读取与已安装版本匹配的 SHA-256 校验文件，核对手机安装包和配对后才发送所选 API 配置及密钥。自签名构建不会通过这项校验。两端共用该来源的额度。传送后按需撤销 USB 调试授权。个人 CLI 登录态不随 API 迁移。

## 更新与排错

升级桌面或更新网页时，保留原配置和网关状态目录。备份旧网页并完整替换为新版本的 `web/`，在浏览器中点「拉取界面更新」。Android 版本由手机仓库维护，网页不要求托管安装包。连接故障见[检查步骤](../skills/workbench-setup/references/mobile-remote.md)。
