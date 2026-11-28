# docs 索引

**先读这四份，其余都是历史证据。**

| 文件 | 是什么 |
|---|---|
| [ROADMAP.md](ROADMAP.md) | **唯一的待办台账**。路线 / 已完成 / 押后（含理由）/ 已知债务。接手任何工作先读它 |
| [STATUS.md](STATUS.md) | 现状：测试基线、库状态、真链路实测数字、已知问题 |
| [PRODUCT.md](PRODUCT.md) | 产品定位与边界 |
| [interface-chunks-to-quiz.md](interface-chunks-to-quiz.md) | **唯一的跨线契约**：S 线产出什么字段、Q 线读什么。改字段先改它 |

正在进行的施工单放顶层（`spec-*.md`）：`spec-q4-short-answer.md`（Q4 简答题 + 同步判卷，2026-11-28 完成，待归档），它的 16 条验收红→绿证据在 [q4-red-evidence.md](q4-red-evidence.md)。Q3 已完成并归档。

---

## 目录

```
docs/
  README.md                  ← 你在这里
  ROADMAP.md   STATUS.md   PRODUCT.md   interface-chunks-to-quiz.md
  spec-<进行中>.md            在做的施工单
  archive/                   已完成的施工单与计划（不要照它写代码，事实以代码为准）
  research/                  调研：业界怎么做、为什么这么选
  probe/                    探针：跑在真实语料上的实测数字
```

## archive/ —— 已完成的施工单

这些是**当时**的规格。代码可能已经变过，**冲突时以 `STATUS.md` 与代码为准**。

| 线 | 已归档 |
|---|---|
| R 长任务兜底 | `spec-r1-outside-transaction` / `spec-r15-unified-model-calls` / `spec-r2-lease-reconcile` / `spec-r3-slot-idempotency` / `spec-r4-graceful-shutdown` / `plan-task-reliability` / `review-task-reliability` |
| S 数据结构 | `spec-s1-structured-chunking` / `spec-s2-page-images` / `spec-s3-pdf-sections` / `plan-structure-chunking` |
| Q 出题 | `spec-q1-quiz-redesign` / `spec-q2-file-knowledge-points` / `spec-p1-notebook-points` / `spec-p2-exam-bank` |
| S5 试卷退出出题 | `spec-s5-exam-out-of-quiz`（v2）+ `s5-red-evidence`（15 条验收的红证据） |
| Q3 按知识点选点 | `spec-q3-point-selection`（v5）。另见 `research/research-practice-selection.md`（FSRS / SM-2 / Birdbrain / CAT 的机制调研） |
| Q4 简答 + 判卷 | `spec-q4-short-answer`（v2）+ `q4-red-evidence`（16 条验收的红证据） |
| Q4 简答 + 判卷 | `spec-q4-short-answer`（v2）尚未移进 archive；红→绿证据见顶层 `q4-red-evidence.md` |

## research/ —— 调研

| 文件 | 回答什么 |
|---|---|
| `research-structure-chunking.md` | 结构感知切分怎么做（书签/结构树/字号的实测覆盖率） |
| `research-pdf-industry-practice.md` | 业界怎么处理 PDF（Docling / Unstructured / LlamaParse / 云厂商） |
| `research-pdf-figures.md` | 图怎么抽（三条路线、矢量图为什么没人解析） |
| `research-quiz-generation.md` | 同类产品怎么出题（含「LLM 自评难度不可靠」的依据） |
| `research-long-task-reliability.md` | 长任务兜底的大众做法 |

## probe/ —— 探针（数字都在这里）

| 文件 | 探到了什么 |
|---|---|
| `phase0-corpus-structure.md` | 26 份语料的结构体检（10 有书签 / 14 有标题角色 / 12 都没有） |
| `probe-pdf-images.md` | PDF 页内图的可抽取性（内嵌 vs 矢量 vs 扫描） |
| `probe-exam-split.md` | 6 份试卷能不能切题（4/6 可切、答案卷同构、答案按序配） |

## 其它

- `audit-agent-fallbacks.md` —— 违反长任务契约的实例清单（AGENTS.md 引它）
- `quiz-set-design.md` / `quiz-gen-from-materials.md` —— 早期设计稿。**里面关于 `source` / `difficulty` 的描述已过时**，看实现别看它
- `experiment-report-preference-ab.md` —— 早期的偏好学习 A/B 实验（与当前产品无直接关系）
- `简历故事.md` —— 求职材料
- `prototype/` —— 界面原型，不参与构建
