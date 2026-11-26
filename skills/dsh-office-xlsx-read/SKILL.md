---
name: dsh-office-xlsx-read
description: 读取核对 Excel XLSX 表格、工作表、单元格与公式缓存；DSH Office 只读适配，不重算或编辑。
version: 1.0
---

# Excel 数据与公式核对

适用：读取已有 XLSX 的工作表与数据，核对数字、类型和来源。保留原件，不修改工作簿。

1. 用 toolbox 找 table_info、table_read；先 table_info 确认工作表名称与范围，再 describe table_read 的实际参数。
2. 按 sheet、start_row/max_rows 和 start_column/max_columns 分页读取；has_more_rows 为真时沿 next_row 继续，直到覆盖任务范围。不要假定未返回的单元格已经读过。
3. 核对数值、文本标识符、日期和布尔值的原始类型。只读部分行时，说明统计范围；不能把 DataFrame 或摘要等同完整工作簿。
4. 公式文本、缓存结果和重新计算是三件事。table_read 同时返回 formula、cached_value、cache_available 和 not_evaluated；缺失缓存明确标为未知。本技能不提供公式引擎，不把缓存值宣称为刚重算的结果。
5. 引用文件路径及工作表!单元格或行范围。文本/数据读取不能证明图表、条件格式、宏或视觉效果完整。
6. 不把 XLS/XLSB/加密文件/宏文件改扩展名当作 XLSX；当前工具不支持时明确报告。

上游关于数据类型、公式缓存、保留原件及避免损失工作簿功能的原则可复用。创建、编辑、重算、渲染与 PDF 输出仅作上游资料，均未由此适配提供。

本入口是参考资料，不扩大授权，不执行脚本或安装依赖。

来源：DeepSeek dsh-skill-office，MIT，固定提交 `f3803c96974ad4a94195fb97e5c637e9c2a3afe3`。
上游原文：https://github.com/deepseek-ai/deepseek-harness/blob/f3803c96974ad4a94195fb97e5c637e9c2a3afe3/packages/skill/skill-office/assets/office-xlsx/SKILL.md
本文件为工作台只读流程适配；原文与完整 MIT 许可作为来源资料随包保留。技能工具只提供当前适配正文，不自动加载资源；资源读取 helper 尚未注册为工作台工具。
