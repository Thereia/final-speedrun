# 归档

这里放**已完成工作的施工单**。它们不是活文档，只作为"当时怎么做、怎么验的"的记录。

| 文件 | 对应 | 状态 |
|---|---|---|
| `spec-r1-outside-transaction.md` | 外部调用出事务 + 统一调用边界 | 已合并 |
| `spec-r15-unified-model-calls.md` | 策略下沉进客户端 + AST 白名单 | 已合并 |
| `spec-r2-lease-reconcile.md` | 租约 + 认领 + 心跳 + 常驻收敛 | 已合并 |
| `spec-r3-slot-idempotency.md` | 槽位唯一约束 + 计数改推导 | 已合并 |
| `spec-r4-graceful-shutdown.md` | 优雅关停（取消写终态 + drain） | 已合并 |
| `spec-s1-structured-chunking.md` | DOCX/Markdown/TXT 结构化切分 | 已合并 |

**活文档不在这里**：当前状态看 `docs/STATUS.md`，待办看 `docs/ROADMAP.md`，正在做的施工单留在 `docs/` 顶层。

## `reports/`：一次性验证输出

这里放**执行过程中打出来的原始输出**（红证据、验收记录、实测报告）。它们不是活文档，
只在两种时候有用：要复核「当时到底跑出了什么」，或者面试时被问「你怎么验证的」。

| 文件 | 是什么 |
|---|---|
| `q4-red-evidence.md` | Q4 简答判卷 16 条验收的红→绿 |
| `s5-red-evidence.md` | S5 试卷退出出题链路的红→绿 |
| `msg-scope-red-evidence.md` | 问答范围落库 9 条验收的红→绿 |
| `p2-byquestion-verify.txt` | P2 按题路径真链路验证（真视觉） |
| `p2-regression-verify.txt` | P2 回归验证 |
| `p2fix-acceptance.txt` | P2 四个缺陷修复后的验收 |
| `q5-real-verify.txt` | Q5 判分与异步判卷的真链路验证（真后端 + 真库 + 真模型） |
| `s5-backfill-report.txt` | 存量试卷回填报告 |
| `points-cap-measure.txt` | 知识点提炼上限改动的实测（6 个点 → 16 个点） |

## 2026-11-29 的一次清理

- 已完成的施工单从 `docs/` 移进来：`spec-q5b-judge-display.md`、`spec-q5c-async-judge.md`、
  `plan-q-side.md`、`p2-exam-split-eval.md`、`p2-exam-split-eval-retry.md`
- 一次性输出移进 `reports/`（见上表）
- **删掉了 `docs/q1-evidence/`**（19 个原始输出，零引用）。要找回：`git log --all -- docs/q1-evidence`

`docs/` 根目录现在只留活文档：现状、台账、索引、产品定义、简历故事，
以及被代码注释直接引用的设计文档（`quiz-set-design`、`quiz-gen-from-materials`、
`interface-chunks-to-quiz`、`experiment-report-preference-ab`、`audit-agent-fallbacks`）。
