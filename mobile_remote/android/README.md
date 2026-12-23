# MW 工作台 Android

一个应用提供电脑遥控和手机本机两个工作区。遥控连接你的 HTTPS 服务器，电脑保存会话并执行任务。本机使用 APK 内置页面、手机项目和手机上配置的模型。开发项目可选择连接同机 Termux，授权后应用能读写 Termux 账户下的文件。需要 Android 8.0 及以上和系统 WebView。

仓库中默认的应用 ID 为占位值 `com.example.mwremote`、域名为 `remote.example.invalid`；构建前请先运行 `python mobile_remote/configure_remote.py …` 替换为你的配置（详见[上一级说明](../README.md)）。

## 构建

签名由部署者管理。已发布过同一应用时，沿用原始证书及密码。首次自建可在仅自己能访问的独立目录中，用 JDK 的 `keytool -genkeypair -alias mw-remote -keystore mw-remote.p12 -storetype PKCS12 -keyalg RSA -keysize 3072 -validity 10000` 交互创建，再把密码单独保存到同目录的 `password.txt` 首行。默认目录是状态目录下的 `android-signing`，也可通过构建参数 `--signing-dir` 指定。保留这对文件的安全备份，勿放入项目或公开分享。

用 `keytool -list -v -alias mw-remote -keystore mw-remote.p12` 查看证书的 SHA256。执行上一级的配置命令时附带 `--signer-sha256` 和这个公开指纹。允许包含冒号。已配置网页的用户可带相同参数和指纹再次运行。缺少原签名时构建会停止，无法覆盖安装其他发布者的版本。

```powershell
python mobile_remote/android/build.py
python mobile_remote/publish_release.py
```

- 需要 JDK 17 与 Android SDK（platform 34、build-tools 34.0.0）。路径取自工作台 `local_settings.json` 的 `android_jdk`、`android_sdk`，或环境变量 `JAVA_HOME`、`ANDROID_SDK_ROOT`；也可用 `--jdk`、`--sdk` 指定。不用 Gradle，构建时不下载。
- 可先用 `python mobile_remote/android/build.py --candidate --work-dir work/android-test` 核验候选包，候选回执与 APK 保存在该目录，正式发布记录不变。
- 新版本先提高 `AndroidManifest.xml` 的 `versionName` 与 `versionCode`；同名 APK 已存在时构建会拒绝。签名后的 APK 与构建回执 `build.json` 在 `dist/`。
- `publish_release.py` 按 `release-notes.json` 与构建回执生成 `web/release.json`（版本、下载地址、大小、SHA256），手机的「设置 → 更新」据此下载和校验新 APK。

## 应用内更新

设置页显示网页版本和实际安装的 APP 版本。点“下载更新”后，APP 重新读取 `/mw/release.json`，只从同一主机的 `/mw/download/` 下载，校验大小与 SHA256 后交给系统安装确认；第一次需要允许“安装未知应用”。网页界面更新只需在设置页拉取，不用重装 APP。

## 权限与安全

- 应用声明 `INTERNET`、`REQUEST_INSTALL_PACKAGES`、`POST_NOTIFICATIONS`、`FOREGROUND_SERVICE`、`FOREGROUND_SERVICE_DATA_SYNC` 和 `com.termux.permission.RUN_COMMAND`。运行 Termux 命令需另行授权。应用没有共享存储权限，不静默安装。
- 遥控网页禁用明文、文件访问和混合内容。遥控原生桥仅供固定主机的 `/mw/` 主文档使用，每个方法都验证随机能力值，导航或销毁后撤销。本机工作区使用独立的内置网页。
- 安装用的只读 ContentProvider 不导出，只给系统安装流程授予当前版本专属 URI 的读权限。
- 退到后台且有任务在跑（或开启了持续关注）时，前台服务只检查 `/mw/api/runs/active`，任务结束或模型提问时发系统通知。

## 模拟器（可选）

`emulator.py start|status|stop` 管理一个专用 AVD（名称和端口写在脚本开头），只处理这一台，身份不符或端口被占时拒绝；SDK 与 AVD 目录取自 `android_sdk`、`android_avd_home`。`Start-Android16.cmd`、`Stop-Android16.cmd` 是同样操作的双击入口。

## 测试

在工作台目录：`python -m unittest tests.test_mobile_android_build tests.test_mobile_android_update tests.test_mobile_native_guard tests.test_android_emulator_lifecycle`。需要 JDK 的用例在找不到 JDK 时跳过。
