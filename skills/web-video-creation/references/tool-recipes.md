# 工作台调用与输出

精确参数以当前 `toolbox` 的 `describe` 或 `mw tool describe` 为准。原生模型调用 `toolbox_call`，CLI 使用同一注册工具；参数 JSON 是 `arguments` 对象本身。

## 检查运行条件

```json
{"tool":"hyperframes_status","arguments":{}}
```

本机使用固定 `hyperframes@0.9.102`，不依赖模型账号。状态检查只说明本地依赖可见，不证明项目已渲染。缺少运行时时，工作台项目根目录的入口是：

```powershell
python scripts/setup_web_video.py --check
python scripts/setup_web_video.py
```

第一条只检查，第二条安装固定的独立运行时，不作全局 npm 安装、不下载浏览器、不改共享设置。已就绪时无需重复安装。运行时与普通视频项目是两个目录；项目中不要复制整个 `node_modules`。已有 Node、本机 Chrome/Edge、FFmpeg 的具体可用性以回执为准。

## 检查项目与取关键帧

```json
{"tool":"hyperframes_check","arguments":{"project":"work/product-film"}}
{"tool":"hyperframes_snapshot","arguments":{"project":"work/product-film","timestamps":[0.3,2.4,5.8],"out_dir":"work/product-film/review"}}
```

`project` 是已有本地 HyperFrames 项目目录。按当前片段实际时长选秒数，`timestamps` 每次 1–16 个。`out_dir` 下由工具创建新的输出目录，避免覆盖已有截图。读取返回的 `frames`，将每个 `saved` 绝对路径交给当前助手的图像查看工具；`time` 对应其时间点，`sha256` 仅标识文件，不是视觉评价。

例如 CLI：

```powershell
mw tool describe hyperframes_snapshot
Get-Content -Raw snapshot-args.json | mw tool call hyperframes_snapshot --input - --json
```

工具没有把成功回执自动变成助手已看图的证据。模型无法接收图像时说明限制；可以请另一个有图像能力的助手复核，但不能用对生成代码的描述代替实际查看。

## 导出与检查成片

```json
{"tool":"hyperframes_render","arguments":{"project":"work/product-film","quality":"draft","fps":30,"max_duration":20,"save_to":"work/product-film/draft-v1.mp4"}}
```

`max_duration` 是本次允许的项目时长上限，不是把长片自动裁成短片；默认 60 秒、最多 120 秒。帧率默认 30，范围 1–60。`quality` 使用 `draft`、`looks` 或 `delivery`：先低成本验证，交付时按需要提高质量，不把质量档名称当成已经达到的审美评价。`save_to` 使用新的 MP4 路径，工具不覆盖已有文件；省略时输出到该项目自己的 `work/hyperframes/` 新目录。

成功结果含 `saved`、`media`、`sha256` 等信息。`verified` 表示工具完成对应程序验证，不等于助手已看完或用户认可。将真实输出继续交给现有工具：

```json
{"tool":"media_info","arguments":{"path":"<render返回的saved>"}}
{"tool":"video_frames","arguments":{"path":"<render返回的saved>","timestamps":[0.3,2.4,5.8],"tile_width":640,"save_to":"work/product-film/export-check-v1.png"}}
```

再实际打开 `video_frames` 返回的 `saved`。发现问题时回到源项目修复，用新版本输出验证；无需重做已经检查且未变的部分。超时、浏览器缺失、字体或媒体无法读取时按具体回执处理，保留可编辑源和已完成成果，不静默改用云端或无限重试。

发布、上传或外发不是本地导出的一部分；用户只要求文件时交付本地 MP4 与源项目即可。
