# 路线图与待办

> 这份文件是本项目的**唯一待办台账**。新会话接手前先读这里，不要凭记忆推断进度。
> 当前能力与数字以 [STATUS.md](STATUS.md) 为准；本文只放“接下来做什么”和“为什么不做”。
> 最后更新：2026-11-25（路线重新评估完成）

---

## 一、当前路线

| # | 事项 | 状态 | 交付/验收 |
|---|---|---|---|
| A | 整理现有故事 | ✅ 完成 | `docs/简历故事.md`：首字快 92%、Phase 0 6/6 的口径与追问答案 |
| C | 偏好学习验证 | ✅ 完成（口径有限） | `docs/experiment-report-preference-ab.md`：GLM-4 评分 3.0 → 9.33；**对照组是手写样本，不是端到端**，边界写在报告里 |
| B | 题目集功能 | ✅ 完成（2026-11-25） | 已升级为**试题集模型**：`quiz_sets` 唯一产物实体 + 合并后的 `quizzes` + 集中状态机 + 7 个接口 + 常驻轮询/启动扫描/自动重试一次 + 产物区四态套卡 + `/quiz-sets/:id` 做题页。真链路 8.5s 出题并完成答题 |
| 出题接资料 | ✅ 完成（2026-11-26） | `file_ids` 勾选 + 五重校验；页码分层抽样；知识点落表（片段编号定位）；一题一点；预算 32000；降级不崩。真链路 40.5s 出 2/2、9 个知识点 |
| **知识点改从文档结构来** | ⏳ 下一步（**阶段 0 已完成**） | 阶段 0 体检结论：26 份文件里 10 份有书签、14 份有结构树标题角色、**12 份两者都没有**；5 份编译原理课件合并后仍 1.1 页/节（**一页一主题**），只有 1 份 441 页教材有真层级。→ 功能改名为「按小节/主题分题」，`chapter` 允许文件级，**无结构路径是终态分支不是兜底**。详见 `docs/phase0-corpus-structure.md` |
| **长任务兜底统一** | 🟡 R1 已完成（2026-11-26） | R1 = 外部调用出事务 + 统一调用边界：`llm/policy.py`（monotonic deadline / 错误分类 / 退避 / 形状校验 / `UpstreamError` 503、`DeadlineExceeded` 504）；embedding 两个方法接入并套 `to_thread`（堵住 `zip()` 静默丢块）；出题 LLM/GLM 移出事务、`_save_quiz` 自开短事务（确认套卡 + `(set_id, question)` 查重 + 外键违例转 404）。施工单 `docs/spec-r1-outside-transaction.md`。**顺带修掉真 bug**：notebook 排序键由库钟与主机钟混写（改名用库钟、聊天用主机钟），已统一到主机钟 |
| **R2–R5** | 🟡 R2 / R3 已完成 | R2 = 租约+认领+常驻收敛+心跳解耦（`docs/spec-r2-lease-reconcile.md`）。R3 = 槽位 `quizzes.slot` + `UNIQUE(set_id, slot)` + 计数改推导 + 产物行条件写（`docs/spec-r3-slot-idempotency.md`）。R4 优雅关停（`CancelledError`）、R5 维护任务模板仍排队。方案见 `docs/plan-task-reliability.md` |
| **结构感知切分** | ⏳ 排队（出题之后） | 先按节切、节内再递归切 800 字；块加 `section_id`（老数据 NULL）。提升检索质量（块不跨节），但要重切 + 重算 embedding，且会改变历史引用的块边界 |
| C² 自适应难度 | ⏳ 等出题稳定后 | 按套 `stats.accuracy` 已可用，选题策略未写 |

### 试题集实现后仍待用户拍板

1. **出题不读课件**：`evidence` 参数与 `source_chunk_ids`/`source_pages` 已就位但没接线，题目凭常识生成、主题默认「数据库系统」
2. **`medium` 难度 1/2 失败**：LLM 返回被 `max_tokens=1000` 截断的 JSON；调 `max_tokens` 还是拆两次调用，待定
3. **017 清理未执行**：旧表与两个旧 FK 列还在；旧生成端点保留并内部转发（deprecated）
4. `partial` 是否自动补全：现在只自动重试 `failed`，`partial` 等用户点「补全」

**已知 flake**：`tests/test_notebook_archive.py::test_list_order_...` 把 SQL `now()`（服务器钟）和 Python `utcnow()`（本机钟）混比；本机库差 606s 时必挂、差 0 时必过。

**押后**：视频模板管线（Remotion 商业许可、TTS 成本）、SQLite 全量、云端沙箱/代码生成、询问式联网。

---

## 二、当前状态

- 后端默认 `pytest` **319 passed / 10s**；`-m integration` **154 / 38s**；前端 38 文件 / **311 条**；`vue-tsc` 与 `pnpm build` 通过。
- 浏览器用例：`quiz-history-verify`（13）、`quiz-sets-verify`（29，契约 mock，含「刷新后仍是已答」）、`quiz-sets-real`（**真后端 + 真 LLM**，12）。
- 真链路：UI 点生成 → **8.5s** 灰卡变完成卡 → 进详情页答题 → 统计更新；API `easy × 2` 12.1s 出 2/2。
- 数据：迁移 020 已在共享库执行（8 套卡 / 24 道题全部拿到 `slot`，不变量 SQL 0 行），旧表旧列一行没删。
- 下一步：C² 自适应难度；出题口径与难度策略等用户拍板后再动。

---

## 三、不做（已决定，别再加回）

| 条目 | 决定与理由 |
|---|---|
| 偏好设置面板 | 用户不要「自己调」；偏好由后台复盘自动维护，无 API/UI（2026-11-25 上线） |
| 全局搜索 / 学习进度看板 / 闪卡与间隔重复 / 标签体系 | 非主链路，2026-11-18 用户决定删除；闪卡=出题的另一视图，没有 SRS 不成立 |
| `category` 自动分类 | 分类被当成能力边界（「没试卷就不能备考」是错的），已删 |
| DOCX 原文定位 | 格式本身没有字符坐标，不划算 |
| 视频代码生成 / 本地沙箱 | Windows 本地无真隔离；anything2explainer 非商用、Remotion 自动化收费；v1 只做模板渲染（押后） |

---

## 四、已知债务（不打算现在修，但必须知道）

0. **题目生成的真实 LLM 链路没有联网验证**：`quiz_generation_service.generate_quiz_with_verification` 未改，worker 的状态流转用 stub 验过；第一次真跑要人工盯一次（会在失败时写 `error_message` 并置 `failed`，不落半成品题）。
1. **`notebooks.user_id` / `files.user_id` 是用户名 `String(255)`，`users.id` 是 UUID**：两套 id 无外键，靠 username 关联；归属由显式校验保证。改成 UUID 外键要全量迁移。
2. **迁移顺序**：005–009、011（破坏性合表）、012（偏好两表，删旧 `user_preferences`）；新库直接 `create_all`，旧库按序跑，011 前必须备份。
3. **`init_db` 建表锁没有自动化测试**：advisory lock 的验证靠 6 进程竞态 + 4 worker 真启动；改 `init_db` 时手工重跑。
4. **本地化未做**：仍依赖 PostgreSQL + Redis；端口已留，SQLite / 去 Redis 适配器未写。
