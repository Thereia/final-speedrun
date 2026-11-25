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
| B | 题目集功能 | ✅ 完成 | 题库 + 提交/统计/权限 + 异步生成 job + 做题历史页；`backend/docs/B-quiz-module-spec.md` 为准；集成测试 4 条、浏览器用例 13 项 |
| C² | 自适应难度 | ⏳ 下一步 | 用 `user_quiz_history` 的准确率决定下一题难度（答对升、答错降）；数据源已就位 |

**C² 的输入已经齐了**：`difficulty` 标注在两张题库表、每题最后一次尝试的结果在 `user_quiz_history`、
按难度分组的统计在 `GET /api/user/quiz-history?group_by=difficulty` 已能算出来。

**押后**：视频模板管线（Remotion 商业许可、TTS 成本）、SQLite 全量、云端沙箱/代码生成、询问式联网。

---

## 二、当前状态

- 后端默认 `pytest` **271 passed / 6s**；`-m integration` **89 / 19s**；前端 34 文件 / **259 条**；`vue-tsc` 与 `pnpm build` 通过。
- 浏览器用例：`frontend/e2e/quiz-history-verify.mjs` → 13 项全过（截图 `frontend/e2e/shots/quiz-history/`）。
- 前端已接 `vue-router`（两条路由），主工作台与做题历史页互不影响。
- 下一步：C² 自适应难度；之后按时间决定是否补 Docker/CI。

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
