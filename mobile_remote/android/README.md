# MW 遥控 Android 外壳

独立的 Android APP（WebView 外壳），需要 Android 8.0 及以上和系统 WebView。它只打开你的服务器上的 `https://<你的域名>/mw/`，第一次在「连接」里填写手机遥控自己的连接口令；会话与执行都在电脑上的工作台里。

仓库中默认的应用 ID 为占位值 `com.example.mwremote`、域名为 `remote.example.invalid`；构建前请先运行 `python mobile_remote/configure_remote.py …` 替换为你的配置（详见[上一级说明](../README.md)）。

## 构建

```powershell
python mobile_remote/android/build.py
python mobile_remote/publish_release.py
```

- 需要 JDK 17 与 Android SDK（platform 34、build-tools 34.0.0）。路径取自工作台 `local_settings.json` 的 `android_jdk`、`android_sdk`，或环境变量 `JAVA_HOME`、`ANDROID_SDK_ROOT`；也可用 `--jdk`、`--sdk` 指定。不用 Gradle，构建时不下载。
- 首次构建在状态目录的 `android-signing\` 里生成签名密钥和密码文件（目录权限只给当前用户、SYSTEM、管理员）。之后的版本必须用同一密钥，才能覆盖安装更新；不要删除，也不要放进源码或分享。
- 新版本先提高 `AndroidManifest.xml` 的 `versionName` 与 `versionCode`；同名 APK 已存在时构建会拒绝。签名后的 APK 与构建回执 `build.json` 在 `dist/`。
- `publish_release.py` 按 `release-notes.json` 与构建回执生成 `web/release.json`（版本、下载地址、大小、SHA256），手机的「设置 → 更新」据此下载和校验新 APK。

## 应用内更新

设置页显示网页版本和实际安装的 APP 版本。点“下载更新”后，APP 重新读取 `/mw/release.json`，只从同一主机的 `/mw/download/` 下载，校验大小与 SHA256 后交给系统安装确认；第一次需要允许“安装未知应用”。网页界面更新只需在设置页拉取，不用重装 APP。

## 权限与安全

- 权限：`INTERNET`、`REQUEST_INSTALL_PACKAGES`、`POST_NOTIFICATIONS`、`FOREGROUND_SERVICE`、`FOREGROUND_SERVICE_DATA_SYNC`；没有存储权限，不静默安装。
- 网页禁止明文、文件访问和混合内容；只在固定主机的 `/mw/` 主文档里提供原生桥，每个方法都验证随机能力值，导航或销毁后撤销。
- 安装用的只读 ContentProvider 不导出，只给系统安装流程授予当前版本专属 URI 的读权限。
- 退到后台且有任务在跑（或开启了持续关注）时，前台服务只检查 `/mw/api/runs/active`，任务结束或模型提问时发系统通知。

## 模拟器（可选）

`emulator.py start|status|stop` 管理一个专用 AVD（名称和端口写在脚本开头），只处理这一台，身份不符或端口被占时拒绝；SDK 与 AVD 目录取自 `android_sdk`、`android_avd_home`。`Start-Android16.cmd`、`Stop-Android16.cmd` 是同样操作的双击入口。

## 测试

在工作台目录：`python -m unittest tests.test_mobile_android_build tests.test_mobile_android_update tests.test_mobile_native_guard tests.test_android_emulator_lifecycle`。需要 JDK 的用例在找不到 JDK 时跳过。
