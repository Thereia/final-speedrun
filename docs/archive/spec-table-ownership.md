# 表归属收口（已完工）

> **状态：2026-12-06 完成。** 两条护栏的台账都已清空：
> - `test_module_boundaries.py`（依赖方向）：跨模块 import 对方仓库 = 0
> - `test_table_ownership.py`（数据归属）：跨模块写表 = 0
>
> 收口过程中判据改过一次，见文末「判据修正」。


模块边界要成立，得同时满足两件事：

1. **依赖方向**：跨模块只能依赖对方的 service。已由 `tests/test_module_boundaries.py` 守住（台账现已为空）。
2. **数据归属**：一张表只有一个模块的仓库层碰它。**这一条还没做到。**

`tests/test_table_ownership.py` 先把现状冻住了：13 张表的多归属登记在台账里，新出现的当场红。
下面是把台账清空的路线。

## 一、目标归属

| 模块 | 拥有的表 |
|---|---|
| files | `files`、`chunks`、`page_images`、`notebook_knowledge_points`、`knowledge_point_evidence`、`notebook_knowledge_extractions` |
| notebook | `notebooks`、`notebook_files` |
| quiz | `quiz_sets`、`quizzes`、`quiz_set_knowledge_points`、`user_quiz_history` |
| exam | `exam_questions`、`exam_classifications`、`exam_page_extractions` |
| chat | `messages`、`generation_runs` |
| auth | `users` |
| settings | `app_settings` |

判断依据是**谁写入**，不是谁读得多：写入口唯一，读写可以走对方的 service。

## 二、13 处多归属的收口方式

| 表 | 现有模块 | 收口方式 |
|---|---|---|
| `chunks` | files, notebook | notebook 侧的块数统计改调 `FileService` |
| `files` | chat, exam, files, notebook | 三处都只是取文件名/归属校验，改调 `FileService` |
| `notebook_files` | chat, exam, files, notebook | 属 notebook；其余模块的范围校验改调 `NotebookService` |
| `notebooks` | chat, files, notebook | 属 notebook；chat 的归属校验、files 的 `touch` 都已走 service，仓库层调用待删 |
| `messages` | chat, notebook | 属 chat；notebook 列表里的消息数改调 `ChatRepository` 的只读方法 |
| `notebook_knowledge_points` | exam, files | 属 files；exam 分类要读点，改调 `FilePointsService` |
| `knowledge_point_evidence` | exam, files | 同上 |
| `exam_questions` | exam, notebook | 属 exam；notebook 的点覆盖统计改调试卷服务 |
| `exam_classifications` | exam, notebook | 同上 |
| `quiz_sets` / `quizzes` / `quiz_set_knowledge_points` / `user_quiz_history` | files, quiz | 属 quiz；files 删文件时的清理改调 `QuizSetService` |

## 三、顺序与验收

按「调用点少、语义简单」排序，每步单独提交、跑全量：

1. **`files`**：4 个模块都在读元信息，改调 `FileService`。调用点最多，但机械。
2. **`notebooks` / `notebook_files`**：归属清晰，都是校验类读。
3. **`messages`**：notebook 的计数读取改走 chat。
4. **`notebook_knowledge_points` / `knowledge_point_evidence`**：exam 分类改走 `FilePointsService`。
5. **`exam_questions` / `exam_classifications`**：notebook 统计改走 exam 服务。
6. **`quiz_*`**：files 的删除清理改走 `QuizSetService`——**最后做**，因为它改的是删除路径，最容易伤数据。

每步验收：

```bash
cd backend && .venv/Scripts/python.exe -m pytest -q                 # 默认 597
cd backend && .venv/Scripts/python.exe -m pytest -q -m integration  # 395
```

并把 `test_table_ownership.py` 里对应的台账条目删掉——台账不许留过期的行。

## 四、风险

- **事务边界**：现在多处读是在**同一个 session** 里跟别家表一起查的。改成 service 调用后可能多开一次会话，要确认没有跨事务一致性要求（例如「删文件 + 删它的题」必须同事务——那种情况应保留在拥有方内部完成，对外只暴露一个用例方法）。
- **N+1**：notebook 列表里的消息数现在是 JOIN 出来的，改 service 调用会变成每本一次查询。先在 10 本以内测一次耗时，超 50ms 就改成一次批量方法（`count_by_notebooks(ids)`）。
- **删除路径**：第 6 步动的是 `file_service.delete` 的清理链路，改前先补齐「删文件后没有孤儿题」的用例。

## 五、判据修正（2026-12-06）

初版按「引用过这张表」判归属，把列表页里跨三张表的**只读投影**也算违规。那会把一次
聚合查询拆成多次 service 调用，换来 N+1 和破碎的事务边界——不是模块化，是把查询打散。

改成：**只卡写，不卡读**。

> 读多表是常态；写入必须唯一。两个模块都能改同一张表，这条数据就没有主人。

按这个判据实测，全仓跨模块写只有 2 处，都已收口：

| 写方 | 表 | 收口方式 |
|---|---|---|
| chat | `notebooks` | `write_turn` 返回回答行时间，chat 的服务在同一个 session 里调 `NotebookService.touch_last_message_at` |
| exam | `knowledge_point_evidence` | 分类只决定映射，落库走 `FilePointsService.forget_question_links` / `add_question_links` |

## 六、现在的边界

| 边界 | 判据 | 状态 |
|---|---|---|
| 依赖方向 | 跨模块只能 import 对方的 service | ✅ 台账空，硬拦 |
| 数据归属 | 一张表的写只能来自拥有它的模块 | ✅ 台账空，硬拦 |
