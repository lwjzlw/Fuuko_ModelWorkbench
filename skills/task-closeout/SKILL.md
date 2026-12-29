---
name: task-closeout
description: 按 code/config/mixed/analysis/artifact 分类收尾；代码测试、配置验证与回退进入结构化记录，最终答复简短给结果和入口。
version: 1
---
# 分类收尾与索引

适用：代码修改、本机/应用配置、混合任务、需交付调查报告或文件成果。简单问答/只读不强制空模板，不为收尾制造工作项。

1. 有实质改动的新任务，经 toolbox 查阅 session_organize 核对标题和正式归属；宿主已有首次工作项，不重复创建。
2. 按实际工作选 category：code / config / mixed / analysis / artifact。
3. 保留改前备份、实际验证及失败，不能用“自报完成”替代测试或用户确认。配置只记项目名称和脱敏变化，不保存敏感值；高影响操作确认与 UAC 仍按原规则。
4. 原生工具可用时，经 toolbox 查阅 session_closeout。action=record 时填 category 和 summary。changes 记文件与改动，backups 仅列路径，activation 记生效和回退。只有确实阻塞当前目标才填 pending 数组和 waiting_for（user 等用户决定，external 等外部输入）。范围限制填 limitations 数组，建议填 next_action。只有整项工作过期即失效且日期明确时，才填 valid_through（最后有效的本地日期 YYYY-MM-DD）。将有持续价值的工作拆开记录。普通截止日、文件日期和版本号不作为失效日。
   checks 每项填 status（passed/failed/not_run）和 summary，记录实际命令或未跑原因，按需附真实 message_id/call_id。可附受测文件 path 和测试目录 test_dir，均用项目相对路径。sha256 只填测试时取得的文件摘要，缺失时留空不传。修订后重验对应文件。不要填写凭据或其他助手私有记录。
5. 读回 record 的 recorded/id/verification_boundary 小型确认；详细记录用 action=list 在当前项目、当前来源与精确模型范围按 category/limit 查询，并核对 returned/requested_limit/total_available/truncated，不把有界前缀当完整索引。登记只保存声明，关联回执只核对出处及显式失败，不自动验收或 markdone。
6. 最终只给结果、必要风险/生效/未完和记录 ID 或报告完整绝对路径。大清单、实际测试命令、备份与回退留在记录/项目报告。

## 按类检查

- code：详细文件、测试命令及结果、备份/回退、未覆盖回归。
- config：配置项名称/脱敏变化、实际检查、立即/下轮/重启生效、备份/回退与风险。
- mixed：合并 code/config，不遗漏任一类验证。
- analysis：来源、已证实结论、推测与调查局限。
- artifact：正式成果完整路径、文件检查与待用户核对内容。

CLI 或当前目录未提供原生工具时：写同分类简短摘要及项目报告（权限允许才写），不声称调用 session_organize/session_closeout 或已存原生索引。报告不是创建、归档、移动、删除用户文件的额外授权。
