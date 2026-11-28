# 迁移脚本

按编号顺序手工执行；每个脚本都幂等（重复执行输出「已存在，跳过」或纯 no-op）。

## 两种库

- **新库 / 清库重建**：不要跑这些脚本。启动后端时 `init_db()` 的 `create_all` 会直接按 `storage/models.py` 建好当前形状。
- **已有数据的旧库**：从 001 起按序跑到 **030**。**011 之前必须备份**（例如 `CREATE DATABASE final_speedrun_backup … TEMPLATE final_speedrun`）。

**019 / 020 必须先跑迁移再起新代码。** `models.py` 里有列、库里没有，任何 `SELECT quiz_sets` / `INSERT INTO quizzes` 都会 `UndefinedColumn`；`create_all` 只补表不补列。测试库就是共享库，跑 `-m integration` 之前也要先把 020 应用过去。

## 顺序与性质

| 脚本 | 性质 | 说明 |
|---|---|---|
| 001–002 | 历史 | 旧 `documents` 迁到 notebooks/files/chunks；002 删除更早的 legacy 表 |
| 003–010 | 历史增量 | messages/stages、文件启停、工具列、置顶、归档、运行记录、文件分类 |
| 011 | **破坏性** | 合表：DROP messages / generation_runs / notebook_files / chunks / files / notebooks（以及旧的 conversations），保留 users / user_preferences，由重启后的 `create_all` 重建 |
| 012 | 幂等 | 偏好改成整份 Markdown：建 `preference_docs` / `preference_review_state`，并 DROP 旧的 `user_preferences`（该表已无写入方） |
| 013 | 幂等 | 题目集：建 `material_quiz` / `past_exam_quiz` / `user_quiz_history` / `quiz_generation_job` 四张表与索引 |
| 014 | 幂等 | 给 `quiz_generation_job` 加 `quiz_ids`（该任务产出的题目 id，进度接口据此回查题目） |
| 015 | 幂等 | 给 `material_quiz` / `past_exam_quiz` 各加 `source_chunk_ids` / `source_pages`（题目出处，两列可空，旧题留 NULL） |
| 016 | 幂等 | 试题集：建 `quiz_sets` / `quizzes`，把两张旧题库的行搬进 `quizzes`（按「笔记本 × 来源」挂到「迁移归档」套卡），`user_quiz_history` 加 `quiz_id` / `set_id` 并按旧 FK 回填。纯加法，旧表与旧列一行不删 |
| 017 | **未写** | 计划删掉 `material_quiz` / `past_exam_quiz` / `quiz_generation_job` 与两个旧 FK 列。**目录里没有这个脚本**，旧结构仍在，见 `docs/STATUS.md` 的「明确没做」 |
| 018 | 幂等 | 知识点与出处：建 `quiz_set_knowledge_points`；`quizzes` 加 `knowledge_point_id` / `source_file_id`；`quiz_sets` 加 `source_file_ids` / `topic`。老数据一律留 NULL，不回填 |
| 019 | 幂等 | 租约：`quiz_sets` 加 `owner` / `lease_token` / `lease_expires_at` / `lease_reclaims` / `next_visible_at` / `manual_next_visible_at`。六列全可空，一行 UPDATE 都没有，NULL 按「无限久以前」读 |
| 020 | 幂等，**含一条回填 UPDATE** | 题目加逻辑位置 `quizzes.slot`（可空）+ `ux_quizzes_set_slot` 唯一索引 + 非负 CHECK；把已有题目按 `(created_at, id)` 回填成 `0 … n-1`。重复执行回填 0 行 |
| 021 | 幂等 | 结构：`chunks.section_idx` / `heading_path`、`files.chunker_version` / `structure_source`。四列纯加法、不回填（老行留 NULL，读侧当「没有节」） |
| 022 | 幂等 | 出题重设：`quiz_set_knowledge_points.section_idx`、`quizzes.explanation`、`quiz_sets.quiz_types`（三列加列，老行留 NULL 或走列默认） |
| 023 | 幂等 | 页图：建 `page_images`；`files.image_extraction_version`（老数据留 NULL = 没抽过） |
| 024 | 幂等 | 判卷口径：`user_quiz_history` 加 `judge_status`（默认 `done`）/ `judge_reason` / `judge_confidence`，并放松 `is_correct` / `correct_answer` 的 NOT NULL（未判时 `is_correct` 为 NULL） |
| 025 | 幂等 | 文件级知识点缓存：建 `file_knowledge_extractions`（状态 / 批数进度 / 截断 / 连续失败次数）与 `file_knowledge_points`（`point_key` 去重 + 文档序），纯加法。`chapter` 一列超出施工单 §2 的建表语句，用 `ADD COLUMN IF NOT EXISTS` 补，理由见脚本开头 |
| 026 | 幂等，**含搬数据的写操作** | 知识点升到笔记本级：建 `notebook_knowledge_points` / `knowledge_point_evidence` / `notebook_knowledge_extractions`；`quiz_set_knowledge_points` 加 `point_id` 并回填；旧表按「文件所属的每本笔记本」展开搬进新表（先导出旧表到 `backend/.backups/026/`）。旧表一行不删 |
| 027 | **破坏性**，幂等 | 删 `file_knowledge_points` / `file_knowledge_extractions`（`DROP TABLE IF EXISTS`，可重复执行）。**已在共享库执行（2026-11-27）**，删前均为 0 行；两个旧 ORM 类同批从 `storage/models.py` 删除。在「026 没跑」的库上直接 `RuntimeError`，不删任何东西 |
| 028–029 | 幂等 | 题库：建 `exam_bank*` 五张表；`quizzes` 删掉试卷来源的两个指针列（`exam_question_id` / `exam_sub_question_id`），试卷题改为挂在知识点上当参考题 |
| 030 | 幂等，**含一条回填 UPDATE** | 题型落列：`quizzes.quiz_type`（`varchar(20)`，加列 → 按「有没有 `options`」回填 `single_choice` / `fill_blank` → 装 NOT NULL，**没有 DEFAULT**）。**已在共享库执行（2026-11-28）**：24 行回填，15 选择 / 9 填空；同一份数据按 `slot % len(quiz_types)` 会写错 12 行 |
| 031 | 幂等，**含一条删列** | 检索范围落库 + 删死字段：`messages` 加 `file_ids jsonb`（可空，`NULL` = 全部资料，**不回填老行**）；`user_quiz_history` 删 `judge_confidence`（024 建的死字段，代码里从没读写过；`judge_status` / `judge_reason` 不动）。**已在共享库执行（2026-11-28）**：加列 1、删列 1，第二次跑两件都是 no-op |
| 032 | 幂等，**含一条回填 UPDATE** | 判卷三档落库：`user_quiz_history` 加 `judge_verdict varchar(16)`（可空，`NULL` = 这一行还没判出结论），老行按 `is_correct` 回填 `correct` / `incorrect`（`is_correct IS NULL` 的行留 NULL，不猜 `partial`）。**已在共享库执行（2026-11-28）**：加列 1、回填 N 行，第二次跑两件都是 no-op |

## 011 之后不要重跑 006/007/008

这三个脚本按已删除的 `conversations` 表写：006/007 会直接 `relation "conversations" does not exist`；008 会按 `conversation_id` 重建一张旧形状的 `generation_runs`，而 `create_all` 只补缺表不改列，结果是每轮运行记录写入失败、只有 ERROR 日志。

## 只读检查

执行 011 / 012 后可以这样确认形状：

```sql
SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY 1;  -- 不应有 conversations
SELECT conrelid::regclass, pg_get_constraintdef(oid) FROM pg_constraint
 WHERE contype='f' AND conrelid::regclass::text IN ('messages','generation_runs');
```
