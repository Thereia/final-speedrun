# 问答范围落库：9 条验收的红 → 绿

> 2026-11-28。施工单：本单「刷新后「重新生成」会丢掉当时的检索范围」+ 追加的「删死字段」。
> 基线 `1d95e17`（`main`）。红 = 在**基线代码**上失败；绿 = 现在通过。

## 怎么跑

```bash
# 绿（当前分支 msg-file-scope）
cd backend && .venv/Scripts/python.exe -m pytest -q                              # 521 passed
cd backend && .venv/Scripts/python.exe -m pytest -q -m integration               # 327 passed
cd frontend && pnpm test && pnpm exec vue-tsc --noEmit                           # 424 passed / exit 0

# 只跑本单的用例
cd backend && .venv/Scripts/python.exe -m pytest tests/test_message_file_scope.py -q
cd backend && .venv/Scripts/python.exe -m pytest tests/test_message_file_scope.py \
  tests/test_migration_031.py -q -m integration
cd frontend && pnpm exec vitest run src/tests/chat-file-scope.test.ts
```

红证据的取法（后端）：把实现侧的 5 个文件（`chat_service.py` / `ports.py` /
`api/chat.py` / `storage/models.py` / `tests/chat_test_utils.py`）退到基线，只留新用例，
跑一次。红是「代码里没有这一列/这条路径」，**不是**「库没升级」——共享库那时已经跑过
031（迁移先跑，与 030 同一个部署顺序），所以红与「库有没有列」无关。

前端红：用例里那份历史消息带 `file_ids`，类型上还没这个字段（`historyRow()` 用
`as unknown as ChatHistoryMessage` 故意绕过类型检查），红落在**发出去的请求体**上。

## 9 条

| # | 用例 | 用例在哪 | 红（基线） | 绿 |
|---|---|---|---|---|
| 1 | 写入：带 `file_ids` 发一条 → 提问行存了那几个 id | `test_message_file_scope.py::test_partial_scope_is_written_on_the_user_message`、`::test_write_turn_stores_the_scope_as_jsonb_or_null` | 内存版：`AssertionError: assert [None] == [['1111…', '2222…']]`（替身里没有这一列）。真库版：`TypeError: write_turn() got an unexpected keyword argument 'user_file_ids'`（基线签名里没有这个形参） | 替身里 `[[A, B]]`；真库 `file_ids = ["…"]` 且 `jsonb_typeof = 'array'` |
| 2 | 全部时存 `NULL`（不是 `[]`） | `::test_unlimited_scope_is_written_as_null`、`::test_write_turn_stores_the_scope_as_jsonb_or_null` | 同上（`[None, None, None]` 恰好也红不了这一条，配第 1 条一起看：**非空要进数组、空要进 NULL**） | 真库两行分别是 `[...]` / `NULL`，`jsonb_typeof` 分别是 `array` / `null` |
| 3 | 历史回带：接口返回的 user 消息带 `file_ids` | `::test_history_carries_the_scope_of_each_question` | `KeyError: 'file_ids'`（`MessageItem` 没这个字段，`load_history` 也不取） | `[[A], None]` |
| 4 | **刷新后重新生成**：拉历史 → 用那条消息的 `file_ids` 重跑 → 范围与首次一致 | `::test_regenerate_after_refresh_keeps_the_scope`、`::test_history_and_regenerate_reuse_the_stored_scope`、前端 `chat-file-scope.test.ts`「历史带回的范围就是重新生成要带的范围」 | **`AssertionError: assert {'讲义 A', '讲义 B', '讲义 C'} == {'讲义 A'}`** —— 刷新后历史里没有范围，重跑**退回全部三份资料**（本次要修的 bug）。前端同一条：`expected undefined to deeply equal [ 'f-lex' ]` | `{'讲义 A'}`；`prepare(regenerate=True).file_ids == [own]`，提问仍是库里那一句 |
| 5 | 越权仍拦：库里的 `file_ids` 含已移除的文件 → 重跑 404、不泄露 | `::test_regenerate_still_404s_when_the_stored_file_was_removed`、`::test_regenerate_404s_when_a_stored_file_is_no_longer_available` | `AssertionError: assert None == ['1111…', '2222…']`（范围根本没存下来，这条用例连「用旧范围去求 404」都做不到） | `NotFoundException`；内存版整条 HTTP 404，`resp.text` 不含被停用文件的正文，模型调用次数不变（拒绝在开流前） |
| 6 | 老数据不炸：`file_ids IS NULL` 的老消息重跑按「全部」处理 | `::test_legacy_message_without_scope_regenerates_as_all`、`::test_legacy_rows_without_scope_read_as_null` | 通过（老数据的现状本来就「没有范围」）——**故意如此**：这一条钉的是「新列可空、读侧不为 NULL 炸」，红只会出现在「把 NULL 读成报错」的实现上 | 200，sources 三份全在，`done` 帧照发；真库老行读回 `None` |
| 7 | 迁移幂等：031 连跑两次无报错 | `test_migration_031.py::test_adds_the_column_and_runs_twice_without_error` | 迁移文件不存在（`spec.loader.exec_module` 抛 `FileNotFoundError`） | 第一次 `column_added=True`，第二次 `column_added=False`；列可空；两次都无异常 |
| 8 | 不回归：三套全量绿 | 全量 | 基线 513 / 321 / 前端 421 | 521 / 327 / 前端 424（+8 纯内存、+6 真库、+3 前端） |
| 9 | 死字段已删：`user_quiz_history` 没有 `judge_confidence`，历史行照写得进去 | `test_migration_031.py::test_drops_the_dead_judge_confidence_column` | `assert await _column_exists(..., "judge_confidence") is False` 失败（024 建的列还在） | 列不在；`hasattr(UserQuizHistory, "judge_confidence") is False`；跑一次 ORM 写入落到 1 行；`judge_status` / `judge_reason` 都在 |

## 施工单外的一处改动（第 4 条的一半）

重新生成**不新增提问**，所以「范围跟着那条消息走」有两个方向：读（不传就用库里的）
和写（传了就把库里的改成新的）。只做读的那一半，「用户改了勾选再重跑」会在下一次
刷新时退回**上上次**的范围——同一个 bug 换个入口复现。

所以 `write_turn` 在 `user_message is None`（= 重新生成）时多一条
`UPDATE messages SET file_ids = …`，把这一轮的范围写回库里那条提问。用例
`::test_regenerate_rewrites_the_stored_scope` 与
`::test_regenerate_with_an_explicit_full_scope_clears_the_stored_one` 钉住它（变窄、变宽
两个方向）。
