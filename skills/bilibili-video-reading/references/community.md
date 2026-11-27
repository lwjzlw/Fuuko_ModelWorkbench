# 社区设计参考

调研日期：2026-11-27。本技能按工作台现有工具原创编写，只借鉴阅读流程，没有引入下列项目的脚本、模型、凭据配置或服务。

- [flan89/bilibili-video-analysis · SKILL.md](https://github.com/flan89/bilibili-video-analysis/blob/main/SKILL.md)：围绕用户问题选择证据，按内容缺口补帧，再回查时间点。
- [bradautomates/claude-video · watch 0.3.2](https://github.com/bradautomates/claude-video/blob/03ceb42f7fa2c4439aca01752118044baabffb8f/skills/watch/SKILL.md)：字幕与图像各自支持不同事实，时间范围影响采样；未采用其云端分析、密钥或安装流程。
- [lucky-Luor/bilibili-douyin-notes · SKILL.md](https://github.com/lucky-Luor/bilibili-douyin-notes/blob/59fadaae2eea040bfeb578c541e27782115cb1fb/SKILL.md)：按讲解时间锚点选择画面，并区分字幕可用性；未采用其课程范围、输出模板或多平台运行时。
- [CZX2244/dsh-bilibili](https://github.com/CZX2244/dsh-bilibili/tree/10aa74c9ffe680e11b6f0705117f112a4ccfb0d8)：“先读字幕，再定位需要画面核对的位置”的两段式工具设计；该项目是 DSH 插件，不当作工作台已安装的 skill 或工具。

社区功能清单不等于本机能力。工作台提供媒体获取、字幕读取与抽帧；本地语音转写还要求本机运行环境和缓存模型就绪。这里没有接入社区脚本的连续视频理解或云端分析能力。
