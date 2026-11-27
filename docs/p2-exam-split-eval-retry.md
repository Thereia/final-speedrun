# P2 真卷切题 eval（真模型，一次性）

> 跑于 2026-11-27 22:08；模型 `hungerg-free`；端点 `https://opencode.ai/zen/go/v1`。
> 这份结果由 `backend/scripts/eval_exam_split.py` 生成，**不进 CI**：真调用 30s+/页、非确定、要外网。

参数就是 P2 落地的参数：100dpi 渲图 / 每页 `max_tokens=8000` / 每页预算 120s / 并发 3。

| 文件 | 布局 | 页 | 题 | 耗时 |
|---|---|---|---|---|
| 2022-2023 第一学期 编译原理与技术 期中试卷 (1).pdf | `None` | 5 | 0 | 181.4s |

## 2022-2023 第一学期 编译原理与技术 期中试卷 (1).pdf

逐页状态：

| 页 | status | page_role | 题数 |
|---|---|---|---|
| 1 | `ok` | mixed | 3 |
| 2 | `ok` | mixed | 4 |
| 3 | `failed` | - | 0 |
| 4 | `empty` | answers | 0 |
| 5 | `empty` | other | 0 |

题（题干前 40 字）：

（这一份没切出题）
