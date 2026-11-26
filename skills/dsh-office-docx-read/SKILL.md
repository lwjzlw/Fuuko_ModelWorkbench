---
name: dsh-office-docx-read
description: 读取核对 Word DOCX 文档内容、段落与来源；DSH Office 只读适配，不提供编辑或渲染。
version: 1.0
---

# Word 内容核对

适用：读取已有 DOCX、核对原文、总结或比较内容。保留原件，不修改文档。

1. 用 toolbox 搜索 document_read，并查看参数或 doctor 确认该工具可用。
2. 指定实际文件路径，按 document_read 的 offset/max_chars 分页读取。根据返回的 has_more 与 next_offset 继续，直到覆盖任务所需范围。
3. 围绕用户指定段落、文本和表格内容核对；未读取的页眉、页脚、批注、修订、样式或其他 OOXML 部件不作完整性结论。
4. 引用文件路径、读取偏移及原文摘录；仅有文本读取不能证明字体、分页、对齐或排版效果。
5. 工具失败、缺少组件、输出被截断时明确报告缺口；不靠文件名、摘要或猜测补出正文。

上游关于保留原件、针对目标检查、避免重新构建损失功能的原则可复用。创建、编辑、修订、视觉渲染及 PDF 输出仅保留为上游资料，不属于本技能已验证能力。

本入口是参考资料，不扩大授权，不执行脚本或安装依赖。

来源：DeepSeek dsh-skill-office，MIT，固定提交 `f3803c96974ad4a94195fb97e5c637e9c2a3afe3`。
上游原文：https://github.com/deepseek-ai/deepseek-harness/blob/f3803c96974ad4a94195fb97e5c637e9c2a3afe3/packages/skill/skill-office/assets/office-docx/SKILL.md
本文件为工作台只读流程适配；原文与完整 MIT 许可作为来源资料随包保留。技能工具只提供当前适配正文，不自动加载资源；资源读取 helper 尚未注册为工作台工具。
