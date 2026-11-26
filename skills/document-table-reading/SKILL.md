---
name: document-table-reading
description: 精确读取 PDF/DOCX/文本和 CSV/XLSX 表格：按页或偏移分页读全所需范围，引用页码/单元格，不凭摘要下结论。
version: 1
---
# 精确文档与表格读取

适用：需要引用文档原文、核对数字、汇总表格、对比版本的任务。
不适用：扫描件图片 OCR（document_read 不做 OCR，需说明）；需要重新计算公式（只返回缓存值）；宏/脚本执行（不做）。

## 步骤

1. 经 toolbox 找工具：document_read（PDF 按 page_start/page_count，DOCX/文本按 offset）、table_info、table_read。
2. 表格先 table_info 看工作表名和行列数，再 table_read 按行分页；文档先读第一页/开头确认结构。
3. 读到 truncated 或有 next_offset 时继续读，直到覆盖回答所需的全部范围。
4. 需要统计时只用实际读到的行；若只读了部分，明确写“基于第 X–Y 行”。
5. 引用时写文件绝对路径 + 页码、段落偏移或 工作表!单元格。

## 结果判据

- 每个关键数字或原文都能对应到一次实际读取回执的位置。
- 未读完、乱码、空页、公式无缓存值等情况在结论里明确标出。

## 失败与回读

- 依赖缺失或包关闭：toolbox doctor 查看 status（如“插件组件尚未安装完整”“已关闭”），告知用户而不是猜内容。
- 结果过长被拒：缩小 page_count / 行数重读。
- 结果含“疑似凭据已隐藏”：不要把该片段写入记忆或转述。
