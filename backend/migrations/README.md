# 迁移脚本

按编号顺序手工执行；每个脚本都幂等（重复执行输出「已存在，跳过」或纯 no-op）。

## 两种库

- **新库 / 清库重建**：不要跑这些脚本。启动后端时 `init_db()` 的 `create_all` 会直接按 `storage/models.py` 建好当前形状。
- **已有数据的旧库**：从 001 起按序跑到 020。**011 之前必须备份**（例如 `CREATE DATABASE final_speedrun_backup … TEMPLATE final_speedrun`）。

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
| 016 | 幂等 | 试题集模型：建 `quiz_sets` / `quizzes` / `quiz_set_knowledge_points`，把两道旧题库搬进 `quizzes`（旧表与旧列一行没删） |
| 018 | 幂等 | 按资料出题：素材表与出处列（`source_chunk_ids` / `source_pages` / `source_file_id`） |
| 019 | 幂等，纯加法 | 套卡认领与租约六列（`owner` / `lease_token` / `lease_expires_at` / `lease_reclaims` / `next_visible_at` / `manual_next_visible_at`），老数据留 NULL / 0 |
| 020 | 幂等，**含一条回填 UPDATE** | 题目加逻辑位置 `quizzes.slot`（可空）+ `ux_quizzes_set_slot` 唯一索引 + 非负 CHECK；把已有题目按 `(created_at, id)` 回填成 `0 … n-1`。重复执行回填 0 行 |

## 011 之后不要重跑 006/007/008

这三个脚本按已删除的 `conversations` 表写：006/007 会直接 `relation "conversations" does not exist`；008 会按 `conversation_id` 重建一张旧形状的 `generation_runs`，而 `create_all` 只补缺表不改列，结果是每轮运行记录写入失败、只有 ERROR 日志。

## 只读检查

执行 011 / 012 后可以这样确认形状：

```sql
SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY 1;  -- 不应有 conversations
SELECT conrelid::regclass, pg_get_constraintdef(oid) FROM pg_constraint
 WHERE contype='f' AND conrelid::regclass::text IN ('messages','generation_runs');
```
