# Workstation · 浏览器遥控与手机会话迁移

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

4. 先备份站点，执行 `nginx -t`，通过后再重载。不要向公网开放 18767、18769、MW 主服务或数据目录。服务器只需对外提供 HTTPS 和受限 SSH。若不用暂存，省略 `/mw/inbox/` 代理段或将它改成 `location ^~ /mw/inbox/ { return 404; }`，保留在线接续需要的 `/mw/api/session/import`。
5. 在电脑的 MW 根目录运行 `.\mobile_remote\Start-MWRemote.ps1`。它会启动网关和反向隧道，在本机和服务器分别使用回环地址的 18767 端口。停用时运行 `.\mobile_remote\Stop-MWRemote.ps1`。
6. 打开 `https://你的域名/mw/`。电脑上用 `python mobile_remote/remote_paths.py state-dir` 查看状态目录。自行打开其中的 `access-token.txt`，仅在你的配对页输入。口令允许远程操作工作台，不要贴到聊天、网址、日志或代码库中。

## 在线迁移

在 Android 应用的 Workstation 绑定自己的 HTTPS 域名并完成配对。使用同一站点的网关、网页和应用。只需在线迁移时，电脑无需安装额外的加密库，服务器也无需运行暂存服务。

- **手机到电脑**　在 Mobile 源对话点「⋯ → 完整会话迁移 → 电脑在线 · 选择接续项目」，选择电脑项目、来源和模型，点「确认迁移，不发送」。
- **电脑到手机**　在手机的 Workstation 打开要迁移的电脑对话，点「⋯ → 接续到 Mobile」。选择手机上的普通项目，确认接收。新会话默认仅聊天，附件在项目的 `MW-imports` 文件夹。

源对话保留。接续会保存对话、工具参数与回执、附件、模型设置和草稿。手机旧记录和草稿中没有历史快照的附件使用当前文件内容。请先检查文件是否仍是需要的版本。来源密钥、既有工具授权和运行状态不随会话迁移。导入、重新领取和恢复均不会自动发起模型请求。请核对目标模型和草稿后手动发送。

## 可选的自建站点暂存

电脑关机时，已配对的手机可先把加密会话包寄存在同一站点。桌面默认不配置暂存地址，不会主动联网查收。每个服务实例只服务一组配对，使用独立目录与校验文件。站点能看到包编号、大小和时间。使用你信任的服务器，避免记录授权头、请求体或配对口令。

1. 在电脑 MW 根目录的 `local_settings.json` 添加 `remote_inbox_host`，值为手机绑定的纯域名。仅支持 ASCII DNS 域名，不填协议、端口、路径或 IP。程序使用固定的 HTTPS 443 和 `/mw/inbox/`，不根据 SSH 别名推断域名。若你有旧配置，只添加这个字段。
2. 在启动桌面 MW 的 Python 环境执行以下命令。第一条安装领取暂存包和 USB 传送共用的可选依赖。第二条在网关状态目录生成校验文件，不会向站点上传内容。

   ```powershell
   python -m pip install -r mobile_remote/requirements.txt
   python -m mobile_remote.inbox --write-verifier
   ```

3. 通过可信渠道把 [session_relay.py](session_relay.py) 和状态目录中的 `inbox-verifier.sha256` 单独传到服务器。校验文件只含派生凭证的 SHA-256，不含配对口令。**不要上传 `access-token.txt`、网关状态目录或本机配置。** 服务脚本、校验文件和暂存目录均放在静态站点目录以外。服务端使用 Python 3.10 或更高版本的标准库。
4. 用专用普通账号建立只允许该账号访问的空目录，校验文件放在目录外。下面是服务器端启动示例，按实际路径修改。先前台验证，再按需要配置服务管理器保持运行。

   ```sh
   python3 /opt/mw-inbox/session_relay.py --folder /var/lib/mw-inbox --verifier-file /etc/mw-inbox.sha256
   ```

5. 检查 [nginx.conf](nginx.conf) 的 `/mw/inbox/` 指向服务器回环端口 18769，保留 `proxy_pass` 末尾的斜杠、鉴权头和 33 MiB 上传限制。这条路由无需电脑反向隧道。在线迁移仍使用 18767。
6. 手机在「完整会话迁移」选择「电脑离线 · 自建站点暂存」。电脑上线后，在目标项目选好模型的普通对话旁点「⋯ → 从自建站点导入手机会话」，按时间、大小和编号核对后领取。电脑成功保存才通知站点移除暂存包。若通知失败，重新领取同一包会保留电脑上已有的对话。

暂存上限为 16 包、合计 128 MiB。单个明文会话包最多 32 MiB。暂存包 72 小时后过期，运行中的服务定期清理过期文件，停机期间不会执行清理。更换配对前先领取旧包，之后重新生成并更新校验文件，再重启暂存服务。新配对无法解开旧包。

## 可选 USB 传送

此功能单独传送所选 API 来源，与会话接续分开。使用支持 USB 接收、且已与此电脑配对的 Android 公开版。电脑需有 Python、Tk、[可选加密依赖](requirements.txt) 和 adb。仅连接要接收的那台 USB 手机，在桌面 MW 已启动的情况下运行 `python mobile_remote/send_profiles.py`。在手机的 Mobile 设置中选择「从电脑接收」，核对设备与来源后，在电脑点「发送到手机」。

发送器会联网从手机仓库读取与已安装版本匹配的 SHA-256 校验文件，核对手机安装包和配对后才发送所选 API 配置及密钥。自签名构建不会通过这项校验。两端共用该来源的额度。传送后按需撤销 USB 调试授权。个人 CLI 登录态不随 API 迁移。

## 更新与排错

升级桌面或更新网页时，保留原配置和网关状态目录。备份旧网页并完整替换为新版本的 `web/`，在浏览器中点「拉取界面更新」。Android 版本由手机仓库维护，网页不要求托管安装包。连接故障见[检查步骤](../skills/workbench-setup/references/mobile-remote.md)。
