# 施工单：SQL 层双方言（PostgreSQL / SQLite）

> 2026-12-01。三方辩论后的结论，不是某一个人的偏好。
> 前序：`8a5d6bd` 把 SQL 从业务层搬进 `storage/*_repository.py`，那次只解耦了服务层，SQL 仍然是 PG 方言。

## 0. 辩论结论

三个agent分别主张：两份完整 SQL（B）、可移植优先（C）、对抗取证（D）。

| 方案 | 致命问题（都被真跑证明过） |
|---|---|
| A 片段堆到底 | 5 类构造没有分支，SQLite 上 `free_slots` 直接语法错，出题链路第一句就崩，且崩在后台任务里（`quiz_set_pipeline_crashed`），不是接口 400 |
| B 每方言两份 | 只分叉 SQL 文本，参数仍由共享 Python 造。SQLite 副本语法正确也会拿到 0 行：`any_param` 吐带横线 UUID，而列里存的是 32 位十六进制 |
| C 纯可移植 | `now()` 换成 `CURRENT_TIMESTAMP` 会把租约精度从毫秒降到秒，同秒内到期的租约提前判死；`IN` 改写后 uuid 不抛错、只返回 0 行，是最安静的坏法 |

**采纳 D**：单一 SQL 源 + 绑定层规范化 + 双引擎 canary + 明确的「SQLite 暂不支持清单」。
B 留作例外：只有整条语句的**形状**都不同（行锁、advisory lock）时才整条分叉，不按「有没有 token」分。

## 1. 三条不变量

1. **一个 SQL 源。** 70 条语句只有一份文本，允许在语句内部用 `storage/dialect.py` 的片段拼；只有形状不同的语句才整条分叉（预计 2 到 3 条）。
2. **参数在边界规范化。** UUID 一律传 32 位十六进制字符串（不带横线），时间一律 UTC、空格分隔、六位微秒。规范化发生在仓库层调用驱动之前，两种方言同一份。
3. **能力清单先于承诺。** SQLite 启动时禁用尚未移植的入口（向量语义检索、跨进程租约），不假装能用。

## 2. 落点

| 层 | 文件 | 改什么 |
|---|---|---|
| 绑定 | `storage/dialect.py` | 新增 `uuid_param` / `dt_param`；`any_param` 在 SQLite 分支吐 hex |
| 模型 | `storage/models.py` | `Uuid()`、`JSON().with_variant(JSONB, "postgresql")`、`Vector(2048).with_variant(JSON, "sqlite")`；去掉 DDL 里的 `::jsonb` 默认值 |
| 引擎 | `storage/database.py` | SQLite 分支：`check_same_thread=False` + `PRAGMA foreign_keys=ON / journal_mode=WAL / busy_timeout=5000`；`init_db` 跳过 advisory lock 与 `CREATE EXTENSION` |
| SQL | `storage/*_repository.py` | 5 类构造改写（见 §3） |
| 护栏 | `tests/test_sql_dialect_canary.py` | 每条语句在 SQLite 上 EXPLAIN 一遍；租约闭环跑一遍 |

## 3. 五种构造的处置

| 构造 | 处置 | 依据 |
|---|---|---|
| `DISTINCT ON`（9 处） | 窄列全部改 `ROW_NUMBER() OVER (PARTITION BY …)`；`sampled_chunks` 取 content，保留片段对 | 20 万行实测 1.5 到 2 倍慢，只在大表取宽行时有感 |
| `GROUPING SETS`（1 处） | 两段 `UNION ALL`，用 `is_total` 区分 | 真库逐行相等已验证 |
| `generate_series` + `LATERAL`（1 处） | Python 算补集 | 只是读侧建议，写侧有 `ON CONFLICT` 兜底 |
| `jsonb_build_array` / `@>`（2 处） | `json_each` 判存在 + `json_insert` 追加 | 一句话仍是 CAS 的一部分，拆成两步就破了 |
| `regexp_replace`（2 处） | `trim(c, <空白集合>) <> ''` | SQLite 的 `create_function` 是 async，成本高于收益 |
| `GREATEST`（被漏掉的第 6 类） | `CASE` 或 `MAX` | SQLite 无此函数 |

## 4. 不动的三样

- **时间片段**（`now` / `interval_after` / `sql_now_minus_interval` / `never`）：`CURRENT_TIMESTAMP` 会把精度降到秒，租约比较会错。
- **`ILIKE` / `::` 强转**：已有片段，继续用。
- **`FOR UPDATE SKIP LOCKED`**：SQLite 返回空串，但 `claim_next` 必须在外层补 `status` 与 `lease_token` 守卫，否则两个进程顺序 UPDATE 会各自成功、同一张卡认领两次。

## 5. 验收

1. 默认套件 **551 passed**、integration **394 passed**（PG 一条不许退化）。
2. 新增 SQLite 套件：仓库契约用例在内存 SQLite 上跑通；canary 对每条 SQL 做 EXPLAIN。
3. 租约闭环在 SQLite 上跑一遍：claim → insert_slot → renew → reclaim → finish。
4. 显式记录「SQLite 暂不支持」：向量语义检索（走 Python 余弦，另单）、跨进程租约。

## 6. 实施结果（2026-12-01）

| 项 | 结果 |
|---|---|
| 模型 | `Uuid` / `JSON().with_variant(JSONB)` / 自定义 `EmbeddingVector`（PG vector(2048)、SQLite JSON）；DDL 默认值去掉 `::jsonb`，`now()` 改 `CURRENT_TIMESTAMP` |
| 引擎 | `storage/database.py` 按 URL scheme 分叉：SQLite 加 `check_same_thread=False` 与 `PRAGMA foreign_keys/WAL/busy_timeout`；`init_db` 跳过 advisory lock 与 `CREATE EXTENSION` |
| 绑定 | 新增 `storage/sqlite_bind.py`：连接级 `before_execute` 事件只对 `TextClause` 做 UUID→hex、datetime→UTC 字符串；9 个仓库的 `uuid_param` 是同一决定的第二处实现（幂等，保留作显式意图） |
| 方言片段 | `storage/dialect/` 是包：`postgres.py` 与 `sqlite.py` 各一份同名实现，`__init__.py` 在**导入时**看一次 `DATABASE_URL` 选一份，运行期零判断。两份同名同签名由 `tests/test_dialect_fragments.py` 守着（SQLite 那份用 `sqlite3` 真执行）。新增 `uuid_param` / `dt_param` / `uuid_text` / `greatest` / `sql_now_minus` / `pick_one_per` / JSON 数组判存与追加 / `has_text` / advisory lock / 空位等 |
| SQL 改写 | `DISTINCT ON` 9 处 → 窗口函数（`sampled_chunks` 走 `pick_one_per` 片段对）；`GROUPING SETS` → `UNION ALL`；`generate_series`+`LATERAL` → Python 补集；`JOIN LATERAL` → CTE + `ROW_NUMBER`；`jsonb @>`/`||` → `json_each`/`json_insert`；`regexp_replace` → `trim`；`GREATEST` → `MAX`；`DELETE … USING` → 子查询；`INSERT … AS alias` 去掉别名 |
| 并发 | `claim_next` 外层补了 `status`/`auto_retries_used` 守卫（SQLite 没有 SKIP LOCKED 时的第二道闸）；`RETURNING` 去掉表别名并把子查询列改名 `cid`，避免 PG 的列歧义 |
| 验证 | 默认 **555 passed**（551 + 4 条 SQLite canary）；integration **394 passed**。SQLite canary 覆盖建表、空位补集、认领→续租→回收、撞槽判定 |
| 依赖 | `requirements.txt` 加 `aiosqlite>=0.20`（已用 uv 装进本机 venv） |

### 已知缺口（不假装已经完成）

1. ~~**向量语义检索仍只有 PG**~~ **已补（同日）**：`storage/vector_store.py` 加 `LocalVectorStore`，SQLite 上把候选读出来用 numpy 算余弦；`build_vector_store()` 按当前库二选一，`PgVectorStore` 一行未改。对照实测：同一批 2048 维向量、同一个查询，两边取回的顺序与分数逐条相同（1.0 / 0.9939 / 0.8 / 0.0）。
2. **模块级 SQL 在 import 时渲染方言**：`knowledge_point` / `file` / `quiz_attempt` / `exam` 的 SQL 常量是模块级 f-string，进程里只渲染一次。单进程没问题；要写「同一进程内切方言」的测试得先固定方言再 import。改成惰性函数是后续清理项。
3. **布尔表达式列的返回类型**：SQLite 的 `EXISTS` / 比较返回 0/1，PG 返回 bool。读侧按真值使用，未做统一。
4. **`CAST(uuid AS text)` 的文本形态**：SQLite 是 32 位十六进制、PG 带横线。`uuid_text` 只用在 quiz_set 仓库的 RETURNING 上，其余仓库还没铺开。
5. **Windows/单进程**：SQLite 单写者，跨进程租约语义不成立；多 worker 部署只支持 PG。

## 7. 不复用「两份完整 SQL」的原因（辩论结论保留）

三个 agent 的实测共同说明：分叉 SQL 文本并不能分叉**参数**。B 方案里 SQLite 副本语法正确，但因为共享的 `any_param` 吐带横线 UUID，`renew_leases` 返回 0 行、worker 静默丢租约。因此参数规范化必须独立于 SQL 分叉存在；既然它已经在，SQL 也只需要在形状不同的地方分叉。

## 8. 不做

- 32 个 PG 迁移脚本不移植（本地库走 `create_all`）。
- 不做数据迁移（切库是空库）。
- 不做第三数据库。
- 不改 Redis / 用户系统（本地形态的另外两件事，另单）。


