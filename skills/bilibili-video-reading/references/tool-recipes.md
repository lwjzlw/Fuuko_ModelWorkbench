# 工作台工具调用

参数以当前 `toolbox(action="describe", tool=...)` 为准。原生模型通过 `toolbox_call`；外部 CLI 通过 `mw tool describe` / `mw tool call` 共用相同工具和登录。

## 字幕和分 P

```json
{"tool":"bilibili_video_info","arguments":{"video":"https://www.bilibili.com/video/BV1xx411c7mD/?p=2"}}
{"tool":"bilibili_subtitles","arguments":{"video":"BV1xx411c7mD","part":2,"limit":100}}
```

例中的视频号只示范格式，调用时用用户实际链接。字幕 `next_offset` 非空时保持视频、分 P、语言和关键词不变，传 `offset` 继续；更换关键词就从 0 开始。需要局部解释时，先关键词定位，再不带关键词读周围字幕，避免把筛选结果当连续上下文。字幕返回的 `timestamp_url` 可直接引用。

`status=ok` 表示读到了当前结果，不证明已读完整视频；`no_subtitles`、`language_unavailable`、`login_required`、`login_required_or_unavailable` 各自处理。需要登录时使用工作台「工作插件 → B 站登录」，不传 Cookie。

## 媒体与帧

```json
{"tool":"bilibili_media","arguments":{"video":"BV1xx411c7mD","part":2,"kind":"video","quality":480,"out_dir":"work/bilibili-reading"}}
```

检查返回的 `path`、`source_url`、`cid`、`kind`、`actual_quality` 和 `cache_hit`，再将 `path` 原样交给 `video_frames`。当前媒体工具设有 256 MiB / 120 秒下载上限；120 秒是请求时限，不是视频时长限制。画面分析用 `kind=video`，这是不含音轨的视频单流；音频文件则不能提供视频帧。已有本地视频可直接用 `video_frames`，不重复下载。

```json
{"tool":"video_frames","arguments":{"path":"<bilibili_media返回的path>","timestamps":[124,131],"tile_width":640,"save_to":"work/bilibili-reading/frames.png"}}
```

时间点是示例，实际由用户问题和字幕锚点决定。`timestamps` 最多 16 个；也可用 `start`、`end`、`count` 在局部时段采样。图表或代码可单帧 `tile_width=1280` 查看。联系表按返回的 `timestamps`、`order` 对应各帧；`labeled=false` 时不要依赖图内时间标签。抽帧时间是定位信息，不宣称逐帧精确同步。

## CLI 图片交接

```powershell
mw tool describe bilibili_media
mw tool describe video_frames
Get-Content -Raw media-args.json | mw tool call bilibili_media --input - --json
Get-Content -Raw frame-args.json | mw tool call video_frames --input - --json
```

参数文件是上述 `arguments` 对象本身。读取媒体回执后再生成帧参数；CLI 的 `frame-args.json` 应包含 `save_to`。随后用当前助手可用的图像工具打开回执中的 `saved` 绝对路径，实际检查画面后回答。不要把 JSON 中的图片编码当成可阅读画面。

媒体和抽帧是可重建过程文件，放本次项目的 `work/` 下；最终笔记及有引用价值的关键帧按项目约定保存。不要因缓存可重建就删除用户原视频、已有笔记或他人文件。

## 可选本地语音转写

字幕缺失、匹配错误，或任务需要核对关键口述时，先描述并调用 `bilibili_transcribe`：

```json
{"tool":"bilibili_transcribe","arguments":{"video":"BV1xx411c7mD","part":2,"start":120,"duration":120,"language":"zh"}}
```

`start` 是该分 P 的起始秒数；每段默认 120 秒、最长 300 秒，按问题调整。结果中的 `segments` 使用视频的绝对时间，保留链接；注明 `source_kind=local_asr`，不要称为 UP 主原字幕。阅读实际 `coverage`，仅在任务需要时沿 `next_start` 继续，不自动把所有视频或整门课全部转写。

此工具复用本机已就绪的转写环境和缓存模型；返回不可用时不安装大模型、不上传音频、不改用未配置的服务。空转写可能是该时段静音、音乐或识别失败，不等于全片无讲话；按实际回执和画面判断。英文可用 `language="en"`，语言不明可用 `"auto"`，不要默认为中文后把错误转写当原话。
