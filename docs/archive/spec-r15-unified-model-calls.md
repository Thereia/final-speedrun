# R1.5 施工单 v2：把调用策略下沉进客户端

> 状态：**已并入评审，可交实现**（本文是施工单，一行代码未改）。
> 上游：`docs/archive/plan-task-reliability.md`；R1 `docs/archive/spec-r1-outside-transaction.md`（已完成）；
> R2 `docs/archive/spec-r2-lease-reconcile.md` §12 第 3 条把 `step_deadline` 押后到本单。
> v2 = v1 + 评审结论（方向正确、盘点准确、可交实现）+ 三处必改 + 五处裁决。

---

## 0. 目标

**「用了客户端」等于「有兜底」**：业务代码里的每一次模型调用都经过同一个出口，出口自己完成错误分类、退避、异常翻译、形状校验，并且这一次调用的最坏耗时不超过调用方给的预算。

三条判据，缺一条就不算做到：

1. 业务代码里不存在绕过客户端的模型调用（`backend/tests/test_client_structure.py` 绿）。
2. 任意一次模型调用的上界 = 调用方给的 `deadline_at`，与 SDK 默认的 300s 读超时无关。
3. 客户端抛给业务层的只有 `UpstreamError`（503）与 `DeadlineExceeded`（504）两种，SDK 异常族不再穿透。

**为什么不是「继续让调用方包 `call_with_policy`」**：R1 的形态要求每个调用点记得包一层，漏一次就退回改前的样子，而漏的方式很安静（代码能跑、测试能过，只有网关 429 时才暴露）。结构测试能拦「直接拿 SDK 调模型」，拦不住「调了客户端但没包 policy」——后者更难看出来。

### 0.1 评审处置表

| # | 评审项 | 处置 | 落地位置 |
|---|---|---|---|
| R1 | 单次流预算 180s 依据不足（首字 2.9–7.7s 不是「整轮流式调用时长」；单个流内最多 3 轮工具往返，每轮工具本身是一次完整模型调用）→ 改 **210s** | **采纳**。v1 的 180s 是把「首字观测值」当成了「整段调用观测值」，推错了一层 | §4、§7 风险 1 |
| R2 | c1 的 listener 从「可选取证工具」升为 **c5 的硬前置** | **采纳**。三个估数（210s / 150s / 120s）的唯一证据来源就是它，不能当可选项 | §3 c1、§3 c5 |
| R3 | `backend/scripts/` 不进白名单，`eval_preference_ab.py` 改走客户端 | **采纳**。「一次性脚本」会变成「永久留着」，而白名单文件里的裸 SDK 正是封口方案挡不住的洞 | §3 c4、§5.2 |
| R4 | 结构测试加「`llm/chat.py` 与 `parsers/embedding.py` 之外不许 import SDK 类」断言 | **采纳**。v1 的白名单 + `len<=4` 挡不住「把裸调用藏进白名单文件」，绕过成本要从「改白名单」抬到「改白名单 + 暴露内部 client」 | §5.1 S6、§5.2 |
| R5 | 三条必须同时落地：`:945` catch / `failures.py` 判超时桶 / 每请求透传 `timeout` | **采纳**（复核与评审一致） | §2.8、§7 风险 1、§7 风险 3 |
| R6 | 评审补的耦合：`nodes.py:386` 的 compose 无 catch，`DeadlineExceeded` 直冒到 `failures.py`，所以「分类」与「透传 timeout」必须一起改 | **采纳**。v1 把这两条当两个独立风险写，耦合关系没说 | §7 风险 1 |
| R7 | 三个估数先上线再重定 | **部分采纳** | 条件：c1 硬前置 + 上线一周内回填 P50/P99，见 §4 末段 |
| R8 | `/chat` 非流式 500 → 503 | **采纳**，并标注为「用户可感契约变更」 | §7 风险 2 |
| R9 | 删 `ChatClient.stream` 与 `nodes.py:53–64` 两个死函数 | **采纳**（零生产调用点已复核） | §3 c3 |
| R10 | `glm-4` 走 `create_chat_client` | **部分采纳** | 条件：先验证与 `create_zhipu_client()` 等价，且异常族从 `zhipuai` 变成 `openai`，要补一条 openai 族的分类用例，见 §2.6 |
| R11 | `stage` 必填 | **采纳** | §2.2 |
| R12 | embedding 批量 120s | **部分采纳** | 条件：c1 的 listener 必须覆盖 embedding 的 `duration_ms`，见 §4 末段 |
| R13 | 单题 540s「只标记不定」 | **部分采纳** | 条件：c1 上线第一轮 P99 回来就处理，见 §10 第 3 条 |
| R14 | v1 §10 第 6 条「scripts 进白名单」这个口子 | **未采纳**（本方向作废，见 R3） | — |

未采纳的只有 v1 自己提的两处（180s、scripts 白名单），其余全部落地或带条件落地。


---

## 1. 现状盘点

### 1.1 全部模型调用点

行号以本文件写入时的 `HEAD` 为准。

| # | 调用点 | 代码位置 | 真正走的链路 | 绝对 deadline | 异常出口 | 谁看到失败 |
|---|---|---|---|---|---|---|
| 1 | 对话生成（流式 + 工具） | `agent/nodes.py:386` `compose_response` | `ChatClient.stream_with_tools` (`llm/chat.py:198`) | **无**（轮外 `asyncio.wait_for`：首字 90s/分片 90s/整轮 240s，`agent/runner.py:151–161`、`:203–218`） | SDK 族原样冒泡 → `agent/failures.py:104–112` 按模块名判 `upstream_*` | SSE `error` 帧 |
| 2 | 加工工具 4 个（讲解/类比/对比/考点） | `tools/learning_tools.py:52` `_call_llm`（`:45–54`） | `ChatClient.text` (`llm/chat.py:119`) | **无**（外层 `asyncio.wait_for(..., 60)`，`agent/nodes.py:227`、`:595–598`） | 工具降级成 tool 消息（`nodes.py:599–614`），整轮不失败 | 界面「工具执行失败」 |
| 3 | 偏好复盘 | `preferences/reviewer.py:97` | `ChatClient.json` (`llm/chat.py:247`) | **无**（`preferences/scheduler.py:209` 的 `to_thread` 不设上限） | `except Exception → None`（`reviewer.py:96–100`），这一轮不写库 | 后台，无 UI |
| 4 | 知识点提炼 | `services/quiz_generation_service.py:1026–1031`（`stage="knowledge_points"`）→ `_ask_json` `:645` → `:664` | `ChatClient.text_with_finish_reason` (`:141`) → `_create` (`:94`) | **无** | 业务重试 2 次后 `ValidationError` → 降级（`:938–960`） | 卡片「已降级」 |
| 5 | 逐题生成 | `quiz_generation_service.py:1308–1313`（`stage="quiz"`）→ `_ask_json` `:645` | 同上 | **无** | 外层 3 次后 `ValidationError`（`:1263–1267`） | 卡片 `failed` |
| 6 | 难度校验（GLM-4） | `quiz_generation_service.py:1344–1354` `_verify_difficulty_by_glm`（`:1315`） | 智谱 SDK + `call_with_policy` ✅ | 60s（`_GLM_VERIFY_BUDGET_S` `:134`） | `UpstreamError` / `DeadlineExceeded` → 外层 `except Exception` → `ValidationError` | 卡片 `failed` |
| 7 | embedding 单条（检索用） | `parsers/embedding.py:55` `embed_text` ← `parsers/ingestion.py:183–185` 的 `to_thread` | 智谱 SDK + `call_with_policy` ✅ | 30s（`:34`、`:60`） | `UpstreamError` | 预检索失败 → 整轮失败；补搜失败 → tool 消息 |
| 8 | embedding 批量（入库） | `parsers/embedding.py:79` `embed_batch` ← `parsers/ingestion.py:110` | 智谱 SDK + `call_with_policy` ✅ | 30s × 批数（`:76`），无总上限 | `UpstreamError`（`ingestion.py:116`） | 上传失败 |
| 9 | 偏好 A/B 评估脚本 | `scripts/evaluate_preference_results.py:106`、`:174` | `get_chat_client().json` | **无** | 无（脚本直接抛） | 终端 |
| 10 | 偏好 A/B 评分脚本 | `scripts/eval_preference_ab.py:123`、`:94` | **裸 `ZhipuAI(...).chat.completions.create`** ❌ | 无 | `except Exception → None`（`:110`） | 终端 |
| 11 | `ChatClient.stream`（无工具流式） | `llm/chat.py:169` | — | 无 | — | **零生产调用点**（只有 `tests/test_chat_client.py:184`） |

### 1.2 顺带查到的三处死代码

| 位置 | 现象 |
|---|---|
| `agent/nodes.py:53–59` `_llm_json` | 全仓无调用点 |
| `agent/nodes.py:62–64` `_llm_text` | 全仓无调用点 |
| `llm/chat.py:169–196` `stream` | 零生产调用点（`stream_with_tools(tools=[])` 已覆盖同一形状） |

它们不是「将来会用」，是迁移时会让人误以为是入口的干扰项。删掉（见 c3）。

### 1.3 覆盖度结论（与任务交底的差异）

任务交底写「已接：知识点提炼、逐题生成、难度校验」。核实后**只有第三项成立**：

| 档 | 含义 | 覆盖 |
|---|---|---|
| A 五件套齐全（deadline + 分类 + 退避 + 形状校验 + 统一异常） | 真正「下沉」 | `embed_text`、`embed_batch`、`_verify_difficulty_by_glm`，共 3 个方法 |
| B 只有重试 | 自愈一半，失败仍是 SDK 异常、无上界 | 调用点 2、3、4、5、9（都经 `ChatClient._create` `:94–117`，`max_retries=2` + `CHAT_TIMEOUT=300s` `:40`） |
| C 什么都没有 | 一次 429 就整轮失败 | 调用点 1（流式刻意不重试）、10（裸 SDK） |

B 档是最贵的错觉：`_create` 看起来像兜底，但它的上界是 `3 次 × 300s = 900s`，而且 `_ask_json` 的 2 次内层重试再乘一次（`quiz_generation_service.py:663`），出题单道上界 3 × 2 × 3 × 300s = 5400s（R2 §1.3 与 `docs/audit-agent-fallbacks.md` §2.2 已各自推算过，两处一致）。

---

## 2. 目标接口

### 2.1 一个约定：`deadline_at` 是 `time.monotonic()` 域的绝对时刻

沿用 `llm/policy.py:105–119` 的约定，不引入新单位。keyword-only 参数，无默认值，无「不传就不设预算」这条退路。

**为什么不是传剩余秒数（`timeout_s=180`）**：整轮总闸要跨多步共享（首字、正文、工具轮各花一段），只有绝对时刻能用 `min()` 组合；剩余秒数在每层减一次，减到第三层就与真实剩余量漂移。`agent/runner.py:207–217` 已经在用 `min(wait_for, remaining)` 这个写法。

**为什么不是让客户端自己读配置**：预算的表达者是调用方（只有它知道「这次是用户等着还是后台跑」）。客户端读配置等于把「对话 240s」写死给复盘任务。

### 2.2 `ChatClient` 对外形状

```python
class ChatClient:
    # 非流式：一次请求 + 一次形状校验
    def text(self, messages, *, session_id=None, temperature=None, max_tokens=None,
             deadline_at: float, stage: str) -> str: ...
    def text_with_finish_reason(self, messages, *, session_id=None, temperature=None,
             max_tokens=None, deadline_at: float, stage: str) -> tuple[str, str | None]: ...
    def json(self, messages, *, session_id=None,
             deadline_at: float, stage: str) -> dict[str, Any]: ...

    # 流式：首字前可重试，首字后不可重放
    def stream_with_tools(self, messages, tools, *, session_id=None,
             deadline_at: float, first_token_deadline_at: float | None = None,
             stage: str) -> Iterator[tuple[str, object]]: ...
```

`text` 与 `text_with_finish_reason` 保留两个名字（`text` 只是丢弃第二个返回值的薄包装）。**为什么不是合成一个**：出题要 `finish_reason` 判截断（`quiz_generation_service.py:659–678` 的日志口径），其它调用方拿它没意义；合并成一个返回 tuple 的方法会让 5 个调用点各写一次 `[0]`，读者要多跳一层。

`stage` 必填。**为什么不是给默认值**：错误文案要写清「谁的调用」（`policy._message` `:173–178` 已经有这个能力），默认值会让所有漏传的地方都写成 `chat 调用失败`，排查时等于没有信息。

### 2.3 异常语义

| 场景 | 抛什么 | 业务层怎么处理 |
|---|---|---|
| 非流式：重试耗尽 / 不可重试的 4xx / 连接失败 | `UpstreamError`(503) | 不复用「这个请求再发一次」；业务层的重试语义归业务（出题的外层 3 次、`_ask_json` 的 2 次照旧） |
| 非流式：调用前或退避前预算已尽 | `DeadlineExceeded`(504) | 同上 |
| 流式：**首字之前**失败 | 同非流式（先重试，最多 3 次） | 用户还没看到任何字，重试是纯收益 |
| 流式：**首字之后**失败 | `UpstreamError` 或 `DeadlineExceeded`，**一次请求都没重发** | 调用方必须假定「已经 yield 出去的字收不回来」 |

`raise ... from exc` 保全原始栈（`policy.py:25`、`:137` 已有先例）。

**为什么流式首字之后不重试**：前端 `appendToken` 只追加不清空（`frontend/src/stores/notebooks.ts:569–572`），节点也把已吐出的字累进 `draft_text`（`agent/nodes.py:413`）。重放会让同一句话在界面上出现两次，入库的正文也重复。

**为什么不是「整条流都不重试」（现状）**：`agent/nodes.py:386` 拿到的流如果第一片就是 429，整轮立刻失败，而这期间用户一个字都没看到。这段时间重试不增加任何用户可见的副作用。

### 2.4 流式重试怎么实现：复用 `call_with_policy`，不给 policy 加流式支持

把「开流 + 读到第一个事件」包成一个一次性函数交给 `call_with_policy`：

```python
def _open_and_pull_first() -> tuple[Iterator, tuple[str, object] | None]:
    response = self._client.chat.completions.create(
        ..., stream=True, timeout=max(1.0, deadline_at - time.monotonic())
    )
    iterator = iter(_iter_events(response))     # 现有 stream_with_tools 的解析逻辑
    for event in iterator:
        return iterator, event                  # 首字（text / tool_calls / None=空流）
    return iterator, None
```

成功之后再在 `call_with_policy` 外面继续 `for` 剩余事件。失败发生在「开流」或「第一个事件之前」→ 由 policy 分类、退避、重试；一旦 `call_with_policy` 返回，后续任何异常只走 `policy.translate(exc, stage=...)`。

新增 `policy.translate(exc, *, stage) -> NoReturn`（约 8 行，把 `policy.py:127–137` 的翻译段抽出来共用）。

**为什么不是在 `policy` 里加 `stream=True` 参数**：policy 的契约是「一个函数调一次、拿一个返回值」（`policy.py:3–6` 的模块注释写死了这条）。让它有时重试一个调用、有时接管一条流的生命周期，等于在一个函数里放两种所有权。

**为什么不是自己再写一套退避循环**：现有 `_backoff`/`_require_time_left` 是私有的（`policy.py:188–223`），复制一份就是第二个真相源。抽 `translate` 是最小共享面。

### 2.5 第二个家族：embedding

`EmbeddingService` 就是 embedding 家族的客户端（它已经是 policy 的唯一出入口）。改造只有一件事——**预算上浮**：

```python
def embed_text(self, text: str, *, deadline_at: float) -> list[float]: ...
def embed_batch(self, texts: List[str], *, deadline_at: float) -> List[List[float]]: ...
```

常量搬家：`EMBED_BUDGET_S`（`parsers/embedding.py:34`）删掉，改成调用方的两个常量（见 §3）。`EMBED_TIMEOUT`（`:29`，30s）留着，它是「一次 HTTP 请求」的上限，与「整段调用的预算」不是一回事。

**为什么难度校验不再待在这个家族**：见 §2.6。

### 2.6 两个家族，不是三个

收敛后只剩 `ChatClient`（chat/completions 语义）与 `EmbeddingService`（embeddings 语义）。

难度校验改成走 `ChatClient`，但**端点不变**：新增工厂参数 `create_chat_client(*, model: str | None = None, base_url: str | None = None, api_key: str | None = None)`（`backend/config.py:85`），校验时用 `create_chat_client(base_url=ZHIPU_OPENAI_BASE_URL, api_key=settings.zhipu_api_key, model="glm-4")`。

**为什么不是新写一个 `GlmVerifyClient`**：智谱本身提供 OpenAI 兼容端点（`config.py:11–14` 已经把它当作问答客户端的回落端点），再包一层就是把 `ChatClient` 的 `_create` 抄一遍。

**为什么不是直接 `get_chat_client()` 然后 `model="glm-4"`**：`get_chat_client()` 指向的可能是 opencode-zen 之类的转发通道（`Settings.chat_base_url`），那里不一定有 `glm-4`；校验现在打的是智谱官方端点，换端点等于换故障面。端点用参数显式给，模型名不变。

**换 SDK 会换异常族，这条必须先处理（评审 R10 的条件）**：

| 面 | 现在（`zhipuai`） | 改后（`openai`） | 覆盖情况 |
|---|---|---|---|
| 连接 / 超时 | `zhipuai.APIConnectionError` / `APITimeoutError` | `openai.APIConnectionError` / `APITimeoutError` | `policy._TRANSIENT_ERRORS`（`policy.py:64–72`）**四家都点名了**，不用改 |
| 状态码（429 / 5xx / 4xx） | `zhipuai.APIStatusError.status_code` | `openai.APIStatusError.status_code` | `policy._status_code`（`:164–170`）同时认 `status_code` 与 `response.status_code`，不用改 |
| 失败分类 | `failures._UPSTREAM_MODULES` 含 `zhipuai` | 含 `openai`（`agent/failures.py:35–37`） | 两家都在，不用改 |
| 用例 | `test_upstream_policy.py:58–60` 只用 `zhipuai` 的异常造 429/5xx | — | **要补**：同一组参数用 `openai.APIStatusError` 的子类再造一遍，断言分类一致 |

所以 c4 的验收多一条：`test_upstream_policy.py` 的 `classify` 参数化用例覆盖两家 SDK（现在只覆盖智谱一族，`_status_error` 替身在 `:22–32` 只构造 zhipuai 异常）。这是「换了 SDK 但分类不变」的唯一证据。

**等价性验证（R10 的另一个条件）**：改前先用一个真 key 打一次 `create_chat_client(base_url=ZHIPU_OPENAI_BASE_URL, model="glm-4")`，确认返回 `choices[0].message.content` 是纯文本、`max_tokens=50` 生效、不需要 `response_format`。这一步在 c4 提交说明里贴输出。

### 2.7 接缝与观测

- 接缝保持现状：`config.get_chat_client()`（`lru_cache` 单例）、`config.create_chat_client()`、`config.create_zhipu_client()`。业务模块继续 `_llm = get_chat_client()`（`nodes.py:35`、`learning_tools.py:7`），**不动**：改成依赖注入会牵动 6 个测试文件的 fixture，与本单目标无关。
- 新增一个观测点（c1）：`Settings.model_call_listener` 或 `llm/policy.set_listener(fn)`，每次尝试记 `{stage, attempt, duration_ms, outcome, retried, deadline_remaining_ms}`。
  **为什么现在就要它**：§4 的每个预算数今天都没有实测支撑。没有 `duration_ms`，「210s 够不够」只能靠猜；有了它，改完一周就能拿 P50/P99 把每个数字定死。这和 `quiz_llm_call` 现在只记 `finish_reason`/`content_len`（`quiz_generation_service.py:671–678`）是同一类遗漏。

### 2.8 异常族换了之后，哪些业务分支要跟着改

把 SDK 异常换成 `UpstreamError` 会改变**控制流**，不只是日志。逐处核过：

| 位置 | 现在的 catch | 换异常后会发生什么 | 处置 |
|---|---|---|---|
| `quiz_generation_service.py:945` `prepare_quiz_sources` | `except ValidationError` | 提炼时网关 429 三次 → `UpstreamError` **不被捕获** → 整张卡 `failed`、0 道题。而这段的注释（`:917–919`）明确写着「不抛异常，降级成按片段直接出题，一张卡出 0 道是最差的结果」 | **必须**改成 `except (ValidationError, UpstreamError, DeadlineExceeded)`。为什么不写 `except Exception`：那样数据库错、编程错也会被吃成「降级」，真 bug 变成一句「已降级」 |
| `quiz_generation_service.py:683` `_ask_json` 内层重试 | `except ValidationError` | `UpstreamError` 直接上抛，不再走「同预算再问一次」 | 不变。重发同一请求由 policy 的 3 次尝试负责，业务不该再叠一层 |
| `quiz_generation_service.py:1256` 出题外层重试 | `except Exception` | 仍被捕获，3 次后转 `ValidationError` | 不变（错误文案换了一种，语义没变） |
| `preferences/reviewer.py:98` | `except Exception → None` | 不变 | 不变 |
| `agent/nodes.py:599` 加工工具 | `except Exception` → tool 消息 | 不变 | 不变 |
| `agent/nodes.py:386` 对话流 | 无 catch → runner 失败路径 | 不变 | 不变 |
| `api/chat.py:140` 非流式 | `except HTTPException: raise` | `UpstreamError` 是 `AppException(HTTPException)` → 接口变成 503 | 见 §7 风险 2 |

这一条是「换异常出口」最容易漏的副作用：R1 已经因为它们只影响两个调用点而没有暴露，本单覆盖面大一倍，必须逐条确认。

---

## 3. 收口步骤（6 个可独立验收的提交）

顺序按任务交底：**接缝与观测 → 非流式 → 流式 → 两个家族 → 各调用方传预算 → 翻必填 + 结构测试**。

### c1 观测点与接缝（不改行为，**c5 的硬前置**）

- `llm/policy.py` 加 `translate()` 与 `set_listener()`；`call_with_policy` 每次尝试前后发一条记录。
- `ChatClient` 三个非流式方法加 `deadline_at: float | None = None`、`stage: str = "chat"`（**本提交可选，不改行为**）。
- `quiz_llm_call` 日志加 `duration_ms`（`quiz_generation_service.py:671`）。
- listener 的记录必须覆盖**两个家族**：`ChatClient` 的 4 个方法与 `EmbeddingService` 的 2 个方法都发一条（评审 R12 的条件）。只测 chat 不测 embedding，`INGEST_EMBED_BUDGET_S = 120` 就还是估的。
- 验收：现有 285 条默认套件全绿；新用例断言 listener 收到 `{stage, attempt, duration_ms}`，且不改变返回值；断言 embedding 的三次调用（检索 1 次 + 入库 2 批）各发一条。
- **为什么先做这一步，而且是硬前置**：§4 的三个估数是评审唯一放行的部分，放行条件就是「有人能在一周内把它们变成实测值」。c1 不落地，c5 的三个数字就永远停在「拍脑袋」。所以 c5 的验收里包含「§4 末段的回填表已填」这一项，不是可选的取证工具。

### c2 非流式方法下沉（`text` / `text_with_finish_reason` / `json`）

- 三个方法内部改走 `call_with_policy`，形状校验只做**协议形状**：`choices` 非空、`message.content` 不是 `None`。业务形状（「正文里有没有 JSON」「返回的知识点是不是超了 2 个」）不进客户端。
  **为什么不是把空正文也当形状错误**：`_ask_json` 对空正文有它自己的「同预算再问一次」语义（`:679–693`），客户端再重试 3 次会让一次截断变成最多 6 次调用，费用翻倍而成功率不变。
- 每次尝试把 `timeout=max(1.0, deadline_at - time.monotonic())` 传给 SDK 的 `create`。
  **为什么不是只靠 policy 在调用前后检查**：policy 管不到已经卡在 socket 读上的那一次。不给 SDK 一个与预算对齐的 `timeout`，一次挂住的读仍然会等满 `CHAT_TIMEOUT=300s`（`llm/chat.py:40`），预算形同虚设。
- 验收：`tests/test_chat_client.py` 现有 6 条重试用例改断言（重试用尽现在抛 `UpstreamError` 而不是 `openai.APIStatusError`，见 §2.3）；新增「预算耗尽 → `DeadlineExceeded`」「剩余 100ms、退避要 1s → 不睡直接抛」。
- **同一个提交里**改掉 `quiz_generation_service.py:945` 的 catch（§2.8）：`except (ValidationError, UpstreamError, DeadlineExceeded)`。
  **为什么必须同提交**：这一提交之后，网关 429 三次就变成 `UpstreamError`，而 `:945` 只认 `ValidationError`。分开提交会留下一个中间状态——知识点提炼从此不再降级，一次限流让整张卡 0 道题。这种「两个提交之间的窗口比改前更差」的排法不成立。

### c3 流式方法下沉

- `stream_with_tools` 加 `deadline_at`、`first_token_deadline_at`，按 §2.4 的实现。首字前 3 次重试，首字后只翻译。
- **删掉 `ChatClient.stream`**（零生产调用点，`llm/chat.py:169–196`），`tests/test_chat_client.py:184` 改打 `stream_with_tools`。
  为什么不是留着并同样加 deadline：两个流式入口里只有一个会被结构测试与预算覆盖，另一个就是下一次绕过的洞。
- 顺带删 `agent/nodes.py:53–64` 的两个死函数（§1.2）。
- 验收：「首字前 500 两次后成功 → 请求 3 次、正文完整」；「首字后 500 → 请求 1 次、已 yield 的字不重复、抛 `UpstreamError`」；「`first_token_deadline_at` 到点且未出字 → `DeadlineExceeded`，且没有发起第二次请求」。

### c4 两个家族收口

- 删 `quiz_generation_service.py:1344–1354` 的 `create_zhipu_client()` + 裸 `call_with_policy`，改成 `create_chat_client(base_url=…, api_key=…, model=_GLM_VERIFY_MODEL).text(..., deadline_at=…, stage="glm_verify")`。
- `EmbeddingService` 两个方法加必填 `deadline_at`，删 `EMBED_BUDGET_S`；两个新常量落在调用方 `parsers/ingestion.py`：`SEARCH_EMBED_BUDGET_S = 30.0`（检索）、`INGEST_EMBED_BUDGET_S = 120.0`（入库整批）。
- `scripts/eval_preference_ab.py:123` 的裸 `ZhipuAI` 改成 `create_zhipu_client()` + `call_with_policy`（评审 R3：**不进白名单**）。
  **为什么不给脚本开口子**：「一次性脚本」在这个仓库里会变成永久文件（它已经活了两个版本），而白名单文件里的裸调用正是封口方案挡不住的洞。脚本与业务代码用同一套出口，成本只是多写 4 行。
- 验收三条：
  1. `test_upstream_policy.py:254–289`（`test_glm_verification_goes_through_the_boundary`，替身挂在 `quiz_module.create_zhipu_client` 上）改成打 `ChatClient`，仍然绿。
  2. `test_embedding_policy.py` 全绿。
  3. `classify` 的参数化用例（`test_upstream_policy.py:58–60`）同时覆盖 `openai` 与 `zhipuai` 两族异常（§2.6 的表）。

### c5 各调用方传预算

按 §4 的表逐点传值。**不改任何业务逻辑**：重试次数、prompt、`max_tokens`、难度阈值、降级路径全部不动。

- `agent/nodes.py:386` 传 `deadline_at=min(turn_deadline, now+210)`、`first_token_deadline_at=min(turn_deadline, now+90)`；`turn_deadline` 由 `TurnRunner` 传入，见下条。
- `agent/runner.py:198` 建状态时把 `started_at + total_timeout` 写成 `state["turn_deadline_at"]`。
  **为什么不是把预算塞进 `prepared`**：`prepared` 的契约是「只有 `state_builder` 读它」（`runner.py:175–177`），节点看不到；`state` 已经是节点的输入，加一个字段不新增通道。
- `learning_tools._call_llm:52` 传 `now + 50`。
- `reviewer.review:97` 传 `now + 120`。
- `_ask_json`（`:645`）加 `deadline_at` 透传；`_generate_quiz_by_llm` 的单题总闸见 §4。
- 验收：
  - 替身签名补上新参数：`test_compose_tools.py:28`、`test_compose_memory.py`、`test_quiz_outside_tx.py:108/128`、`test_quiz_materials.py:188/806/1024`、`test_preference_reviewer.py:29`、`notebook_test_utils.py:39/43`；全绿。
  - **c1 的观测数据已回填**到 §4 末段那张表（评审 R7 的放行条件：不填就不算做完 c5）。

### c6 翻必填 + 结构测试上线

- 把 `deadline_at` 从 `float | None = None` 改成无默认值。
  **为什么不在 c1 就必填**：必填那一步会让 11 个替身同时红（§c5 列表），和「策略是否正确」混在一个 diff 里，红了分不清是谁的问题。
  **为什么最终必须必填**：可选 = 下一个人可以不传 = 回到 R1 的形态。
- 新增 `backend/tests/test_client_structure.py`（§5）；白名单只剩 `llm/chat.py`、`config.py`、`parsers/embedding.py` 三条，**不含 `scripts/`**。
- 验收：结构测试在「白名单清空」时红、恢复后绿（取证见 §6）；`git grep` 出来的命中清单只有白名单里的文件。

---

## 4. 预算表

| 调用方 | 传值 | 依据 | 为什么不是另一个数 |
|---|---|---|---|
| 对话生成（单次流） | `min(turn_deadline, now+210)`，首字 `min(turn_deadline, now+90)` | 整轮 240s 不变（`config.py:66`）。这 210s 要覆盖的是「正文 + 最多 3 轮工具往返 + 每轮工具内部的子调用」：单个流内 `MAX_TOOL_ROUNDS = 3`（`nodes.py:224`），而每次加工工具本身是一次完整模型调用、上限 60s（`nodes.py:227`、`:595–598`）。留给工具轮与收尾只有 30s，是**保守取值**，c1 上线一周后按 P99 重定 | 不是 240：等于整轮总闸，一轮吃光后第二/三轮与工具必然 `DeadlineExceeded`，失败会以「工具跑完就超时」的形态出现，比真实原因晚两步。不是 180（v1 的值）：实测 2.9–7.7s 是**首字**，不是整段流式调用时长，用它推「整段 180s 够」推错了一层（评审 R1） |
| 首字 | 90s（沿用 `chat_first_token_timeout_s`） | 实测首字 2.9–7.7s（`docs/STATUS.md:62`），90s 是 12 倍余量 | 不是 60：长回答（一次写三道题）上游可能想很久，60s 实测会误杀（`config.py:62–63` 的注释就是这条历史） |
| 加工工具 | `now + 50` | 外层 `asyncio.wait_for` 是 60s（`nodes.py:595–598`） | 不是 60：相等会让 `wait_for` 先到，抛出来的是 `CancelledError → TimeoutError`，客户端写好的「谁的调用、试了几次」就白写了，而且被取消的 `to_thread` 线程仍在跑（§7 风险 3） |
| 偏好复盘 | `now + 120` | 后台任务，无人在等；失败代价 = 下一轮重做同一段窗口（`scheduler.py:195–216`） | 不是 300（SDK 默认）：复盘产出是一份 ≤4000 字 Markdown（`reviewer.py:18`），300s 只会在关停时拖住进程 |
| 逐题生成（单次 `_ask_json`） | `now + 150` | 真链路 40.5s 出 2 题（`ROADMAP.md:16`）⇒ 单题 ~20s；`max_tokens=32000` 的推理模型单次可能 90s+ | 不是 60：32000 预算是「思考+正文」共享（`quiz_generation_service.py:142–150`），60s 会把慢网关上的正常调用判死 |
| 逐题生成（单题总闸） | `now + 540` | 3 次外层 × 2 次内层 = 最多 6 次调用；540s 正好是 R2 §1.3 里押后的 `step_deadline`，且 < 600s 租约（`worker.py:80`） | 不是 600：等于租约本身，两个进程的边界会重合，R2 的启动扫描会先判 `interrupted`，看起来像超时又像误判 |
| 知识点提炼 | `now + 120`（每张套卡一次，与单题的 540s 总闸不共享） | 输入大（5 段 × 1500 字，`:153`/`:173`），输出极短（每片段 ≤2 个点） | 不是 150：提炼没有长输出，超 120s 说明网关在排长思考；而降级路径已经就位（`:938–960`），早失败比晚失败便宜 |
| 难度校验 | 60s（沿用 `_GLM_VERIFY_BUDGET_S`） | 只回一个单词，正常 1–3s（`:131–134` 注释） | 这一个是**已经对的数**，本单不动 |
| embedding 单条（检索） | `now + 30` | 检索在对话首字路径上；`EMBED_TIMEOUT` 也是 30s（`embedding.py:29`） | 不是「跟整轮 240s 走」：检索本身有界（一次 embed + 一条 SQL），30s 超了就是上游坏，不该让用户陪着等到 240s |
| embedding 批量（入库） | `now + 120`（整批总闸） | 25 条/批（`embedding.py:43`），58 块课件 = 3 批（`audit-agent-fallbacks.md` §2.3） | 不是现在的「30s × 批数」：没有总上限，300 块的文件 = 12 批 = 360s，一个上传就占住默认线程池（`min(32, cpu+4)`）的一个线程 6 分钟，几个大文件同时传，对话里的 `to_thread` 全部排队 |

**这些数字怎么从「估」变成「测」**（评审 R7 的放行条件，c5 的验收项之一）：

| 数字 | 现值 | 现在的依据强度 | 回填条件（c1 数据到手后一周内） |
|---|---|---|---|
| 对话单次流 | **210s** | 保守取值（上限由 `MAX_TOOL_ROUNDS × TOOL_TIMEOUT_S` 推出，不是实测） | `stage="chat_stream"` 的 P99 × 1.5，且必须 < 240 |
| 逐题生成单次 | 150s | 估 | `stage="quiz"` 的 P99 × 1.5 |
| 偏好复盘 | 120s | 估（无任何实测） | `stage="prefs_review"` 的 P99 × 2 |
| embedding 批量总闸 | 120s | 估 | `stage="embedding"` 的整批 P99 × 1.5 |
| 单题总闸 | 540s | 只标记（评审 R13） | 第一轮 P99 回到 §10 第 3 条处理 |

**改数字时只改调用方一行，不改客户端**——这正是预算上浮的收益，也是评审肯放行估值的唯一理由。

---

## 5. 防绕过的结构测试

新增 `backend/tests/test_client_structure.py`，`pytestmark = pytest.mark.unit`，不连库不连网。

### 5.1 断言

| # | 断言 | 改前命中（这条就是「改前红」的证据） |
|---|---|---|
| S1 | `backend/` 下（排除 `.venv`、`tests/`、白名单）没有 `.chat.completions.create(` | `services/quiz_generation_service.py:1347`、`scripts/eval_preference_ab.py:94` |
| S2 | 同上范围没有 `.embeddings.create(` | 只有客户端自身命中（`parsers/embedding.py:56`、`:80`），白名单内 |
| S3 | 同上范围没有 `from openai import` / `from zhipuai import` / `ZhipuAI(` | **改前红**：`scripts/eval_preference_ab.py:28`、`:123`；白名单内：`config.py:5`、`config.py:132` |
| S4 | `llm.policy.call_with_policy` 只被 `llm/` 与 `parsers/embedding.py` 引用 | `services/quiz_generation_service.py:52`、`:1346`（c4 之后归零） |
| S5 | `ChatClient` 的 4 个公开方法与 `EmbeddingService` 的 2 个公开方法，签名里都有名为 `deadline_at` 的 keyword-only 参数（反射，不是 grep） | 改前 TypeError/KeyError → 红 |
| S6 | **import 层面**：全仓只有 `llm/chat.py`（`openai`）与 `config.py`（`zhipuai`）允许 import SDK，其它模块零命中（`parsers/embedding.py` 现在也从 config 取工厂，所以不在允许集里，也不需要） | 改前红：`scripts/eval_preference_ab.py:28`（`from zhipuai import ZhipuAI`） |

S6 是评审 R4 的补丁：S1–S4 都是**文本命中**，只要把裸调用写进白名单文件（`llm/chat.py` 里加一句 `_raw_create = self._client.chat.completions.create`），grep 仍只命中白名单，测试照绿。S6 断言的是「谁能碰 SDK 这个模块」，绕过的成本因此从「往白名单文件里加一行」抬到「改白名单文件 + 把内部 client 暴露出去」——两步都要在 diff 里留痕。

S6 的实现细节：用 `ast.parse` 只看 `Import` / `ImportFrom` 节点，**不做文本匹配**。理由是文本匹配会误伤两处真实存在但无关的字符串——`agent/failures.py:35–37` 的 `_UPSTREAM_MODULES`（一行模块名白名单，不是 import）与 `config.py:13` 的 `ZHIPU_OPENAI_BASE_URL`（URL 里带 `openai`）。用 AST 还顺带覆盖了 `import openai as o` 这种改名。

S5 用 `inspect.signature` 而不是 grep，因为 grep 拦不住「参数名叫 `timeout`」这种走样；反射问的是「这个方法收不收预算」，与实现无关。

### 5.2 白名单怎么维护

写成两个模块级常量，每条带一行理由：

```python
# S1–S4 的扫描豁免：这些文件里出现 SDK 调用是设计的一部分
_ALLOWED = {
    "backend/llm/chat.py": "客户端自身：唯一允许碰 openai SDK 的地方",
    "backend/config.py": "装配层：唯一允许构造 SDK 客户端的地方",
    "backend/parsers/embedding.py": "embedding 客户端自身",
}

# S6 的 import 豁免：精确到「哪个文件允许 import 哪一族」
_IMPORT_ALLOWED = {
    "backend/llm/chat.py": {"openai"},
    "backend/config.py": {"zhipuai"},
}
```

规则四条：
1. 新增条目必须与它保护的代码在**同一个提交**里，且理由写清「为什么不能走客户端」。
2. 测试断言 `len(_ALLOWED) <= 3`、`len(_IMPORT_ALLOWED) <= 2`，并打印当前条目。加条目会让用例红，必须有人改这个数字——这就是「加白名单是一次显式决定」。
3. `.venv/`、`tests/` 不扫：前者是第三方代码，后者的替身本来就该模拟 SDK 异常。
4. **`scripts/` 永远不进 `_ALLOWED`**（评审 R3）。脚本与业务代码用同一套出口，理由见 §3 c4。

**为什么不是「靠 code review 与文档」**：这条规则已经被违反过一次——R1 的模块注释（`policy.py:1–26`）写了「每次外部调用都走这里」，而 `_ask_json` 与 `eval_preference_ab.py` 就在同一次提交里绕过了它。文字拦不住，测试能拦；而只有文本 grep 也拦不住，所以才有 S6。

---

## 6. 验收：每条都要能「改前红、改后绿」

| 用例 | 改前 | 改后 | 取证 |
|---|---|---|---|
| S1–S4、S6 结构测试 | 红（命中 §5.1 清单；S6 命中 `scripts/eval_preference_ab.py:28`） | 绿 | 先清空白名单跑一次贴红，再恢复 |
| `scripts/` 走客户端（R3） | 红（`eval_preference_ab.py:94` 裸 `chat.completions.create`） | 绿：脚本跑通，S1/S3/S6 三条都不再命中 | 手工跑一次脚本 |
| S5 签名反射 | 红（`deadline_at` 不存在） | 绿 | `pytest -k structure` |
| 两族异常分类一致（§2.6） | 红（`test_upstream_policy.py:22–32` 的替身只造 `zhipuai` 异常） | 绿 | `-k classify` |
| 非流式：预算耗尽 | 红（无参数） | 绿：`DeadlineExceeded`，且第 2 次请求没发 | `-k deadline` |
| 非流式：退避不越预算 | 红 | 绿：剩余 100ms、退避 1s → 不睡，直接抛 | 复用 `test_upstream_policy.py` 的 `_sleep` 替身写法 |
| 流式：首字前重试 | 红（现在 `stream_with_tools` 一次都不重试，`llm/chat.py:214` 注释写着） | 绿：请求 3 次、正文完整、无重复字 | `-k stream_retry` |
| 流式：首字后不重放 | 绿（现在天然不重试） | **仍绿**（回归保护） | `-k no_replay` |
| `DeadlineExceeded → upstream_timeout` | 红（现在按 `__cause__` 分别归 `internal` 或 `upstream_error`，见 §7 风险 1） | 绿 | `test_failures.py` 新增一条 |
| 复盘拿到预算 | 红（替身 `json()` 无该形参） | 绿 | `-k reviewer` |
| 提炼限流仍降级（§2.8） | **红**（替身客户端连抛 3 次 429 → 现在整卡 `failed`，期望「已降级 + 按片段出题」） | 绿 | `test_quiz_materials.py` 新增一条 |

命令（每条提交都跑这两条）：

```bash
cd backend && .venv/Scripts/python.exe -m pytest -q
cd backend && .venv/Scripts/python.exe -m pytest -q -m integration
```

前端不动，所以不跑 `pnpm test`；若 c5 之后 `test_chat_stream.py` 有改动，再补一次 `frontend` 两条命令以确认契约没串（`AGENTS.md` 的口径）。

---

## 7. 风险与回滚

### 风险 1（最重）：给对话链路加 deadline 会不会误杀长回答

现状：整轮 240s（`config.py:66`），首字 90s，分片 90s。改造后多一层「单次流 210s」。误杀条件 = 一次流式调用超过 210s。

**v1 在这里推错了一层**（评审 R1 纠正）：首字实测 2.9–7.7s（`STATUS.md:62`）是**首字**，不是「整段流式调用时长」。一个 compose 流内部最多跑 3 轮工具往返（`MAX_TOOL_ROUNDS = 3`，`nodes.py:224`），每轮里每个加工工具本身是一次完整模型调用、上限 60s（`nodes.py:227`、`:595–598`），所以 210s 要覆盖的是「正文 + 3 轮工具 + 每轮工具内部的子调用」。用首字观测值直接推「整段 180s 够」是错的。

**推断**（仍未实测）：210s 给出的余量是工具轮最坏情况（3 × 60s = 180s）加 30s 收尾，偏保守；误杀概率低，但不是零。c1 的 P99 是唯一能改这个结论的东西。

误杀之后用户看到什么，才是真正要盯的地方：
- 现状整轮超时 → `TimeoutError` → `upstream_timeout` → 「生成失败：上游响应超时，请稍后重试」，已流出的半截正文留在气泡里（`notebooks.ts:616–620` 不清空）。
- 改造后客户端 deadline → `DeadlineExceeded`，而 `agent/failures.py` 不认识它，会按 `__cause__` 落进两种错桶：
  - 预算在第一次调用前就没了（`policy.py:196–201`，`cause=None`）→ 链上只有它自己，`_classify_single` 的模块名判断（`:106–111`）落到 `None` → 最终 `internal`，用户看到「处理时出现内部错误」，把「等太久了」说成「我们的 bug」。
  - 重试耗尽才超时（`cause` 是 SDK 异常）→ 链上一层是 `httpx`/`openai` → 判成 `upstream_error`，用户看到的建议从「重试」变成「检查服务」。
  两种都错。定时器打的是「我们等超时了」这一件事。
  → 必须在 `failures._classify_single` 加一条 `isinstance(exc, DeadlineExceeded) → upstream_timeout`。**为什么不是让 `DeadlineExceeded` 继承 `TimeoutError`**：它已经继承 `AppException(HTTPException)`，与内建 `TimeoutError` 多重继承会让 `except TimeoutError` 捕获到一个 HTTP 异常，读者会以为它不带 status_code。

**两条必须同批落地（评审 R6 补的耦合）**：`agent/nodes.py:386` 的 `compose_response` 对模型调用**没有任何 catch**，`DeadlineExceeded` 会一路冒到 `runner` 的失败路径，再由 `failures.error_code_for` 分类。也就是说：

- 「每请求透传 `timeout=max(1.0, deadline_at - monotonic())`」（§7 风险 3）让 deadline **真的会到点**；
- 「`failures.py` 判超时桶」决定到点之后用户看到什么。

先做前者不做后者，等于把一个以前不会发生的超时变成一个会发生的、还被贴错标签的超时。c2 与 c6 之间不得留这个窗口：分类那条改成和 c2 同提交（`failures.py` 是 6 行的改动，没有理由拆开）。

缓解与回滚：
- 单次流预算写成**一个常量**（`CHAT_STREAM_BUDGET_S = 210`），回滚就是改回 `turn_deadline`，不动结构。
- c1 上线一周后看 `stream_duration_ms` 的 P99，按 §4 末段那张表回填；数字偏低就往下调，不往上抬（240 是总闸，不可能更高）。

### 风险 2：非流式 `/chat` 的失败状态码从 500 变 503（**用户可感契约变更**）

`UpstreamError` 是 `AppException(HTTPException)`（`exceptions.py:52–63`），而 `api/chat.py:140–142` 对 `HTTPException` 直接 re-raise → 中间件渲染 503。改前上游挂了是 500 + `failure_message`。

- `tests/test_chat_stream.py:554` 那条「JSON 端点仍是 500」用的是 stub graph（不经过 `ChatClient`），不受影响。
- 真正的变化只在真实上游故障时。评审裁决（R8）：**同意改**，503 比 500 诚实，但必须在提交说明与 `docs/STATUS.md` 的「超时/重试」一行里标注为契约变更，因为外部调用方（脚本、未来的客户端）会看到不同状态码。

### 风险 3：`deadline` 不等于「立刻中断」

`await asyncio.wait_for(asyncio.to_thread(...))` 超时后线程还在跑（`nodes.py:595`、`scheduler.py:209`）。客户端的 deadline 只能保证「不再发起下一次尝试，并把异常翻译成可读的」，缩短不了已经卡在 socket 上的那一次——除非每次请求都带上与预算对齐的 `timeout`（c2 已包含）。

若某次 SDK 忽略 `timeout`，最坏情况回到「预算 + 300s」。这是**已知残留**，不新增机制处理：`asyncio` 无法取消线程，专用线程池（`audit-agent-fallbacks.md` §2.3 提过）属于 R4 的范围。

### 风险 4：出题重试次数相乘

客户端 3 次 × `_ask_json` 2 次 × 外层 3 次 = 最坏 18 次请求。这个数字**改前就是 18**（`3 × 2 × 3`），本单不变。变的是时间上界：5400s → 540s。

**为什么不是把 `_ask_json` 的 2 次内层重试删掉**：那 2 次是为了兜「网关返回被 `max_tokens` 截断的 JSON」（`ROADMAP.md:26` 记录的 `medium` 难度 1/2 失败就是这个），与 429/5xx 不是同一类失败。删掉会把截断率直接变成失败率。

### 风险 5：换异常族会静默改掉一条业务分支

§2.8 那张表里，只有 `prepare_quiz_sources:945` 是「不改就退步」的：改前一次网关 429 会降级出题，改后不修 catch 就整卡 `failed`。其余六处要么 catch 宽（`Exception`），要么本来就不该重试。

这是本单唯一一个「照抄 R1 的做法就会踩到」的地方：R1 只有两个调用点，异常族换了也没碰坏控制流。**取证方式**：c2 的验收里必须有「替身连抛 3 次 429 → 卡片仍 `completed`（带「已降级」）」这一条，而不是只看「异常类型对不对」。

### 回滚

6 个提交互相独立，无 schema 变更：
- c1 纯增量，可单独 revert；
- c2/c3 的行为开关是「传不传 `deadline_at`」；
- c4 的 GLM 改道若出问题，恢复 `create_zhipu_client()` 一行即可（端点没变）；
- c6 翻必填反向操作是机械回退；结构测试白名单可临时加回条目并通过 `len() <= 4` 的调整留下记录。

---

## 8. 明确不做

| 不做 | 理由 |
|---|---|
| 通用降级框架（熔断 / 跨调用方 fallback / 结果缓存） | 现在的三类降级都是业务特定的：出题跳过知识点（`quiz_generation_service.py:938–960`）、工具降级成 tool 消息（`nodes.py:599–614`）、复盘返回 `None`（`reviewer.py:96–100`）。收进框架等于把三种判断塞进一个函数，改一处影响三条链路 |
| 通用重试装饰器（`@retry` 包业务函数） | `policy` 的契约是「一次外部调用再发一次」（`policy.py:3–6`）；业务重试是「结果不合规就重做业务步骤」，两者混在一个装饰器里就分不出「该退避」和「该换 prompt」 |
| 改出题逻辑（prompt / `max_tokens` / 难度阈值 / 3 次重试） | 本单只传预算。`medium` 1/2 截断那条还在 `ROADMAP.md` §一 待用户拍板 |
| R2–R5（租约 / 收敛 / slot / 优雅关停） | 各自有施工单；本单只消除它们依赖的「单步无上界」这一前提 |
| 按剩余预算动态调 `max_tokens` | `32000` 是用户 2026-11-26 明确的口径（`quiz_generation_service.py:148`），且截断与预算的关系还没实测过 |
| 引入 `tenacity` / `httpx-retry` 等依赖 | `policy.py` 已经覆盖分类、退避、抖动；换库要重写 5 条验收用例 |
| 前端改动 | §9：`error` 帧与「连接中断」本来就是两条渲染路径，改造不新增帧类型 |
| 把整轮 deadline 穿到检索链路 | 检索有界（一次 embed + 一条 SQL），已有 30s 预算。穿过去要把 `TurnRunner` 的预算经 `state` → `ingestion.search` → `embed_text` 三层传，每层多一个 `None` 分支，为一条有界调用加噪声 |

---

## 9. 流式中断的前端契约（查代码，不猜）

### 9.1 现在的行为

| 场景 | 后端 | 前端 | 用户看到 |
|---|---|---|---|
| 流已开，图抛错 | `api/chat.py:249–265` 发 `error` 帧（带 `code`，序号接着已发出的帧） | `api/chat.ts:156–158` 只取 `message`，`stores/notebooks.ts:589–593` 设 `errorMessage`，`sawTerminalFrame = true` | `ChatBox/index.vue:76–78` 的红色 alert（`role="alert"`），文案 = 后端 `failure_message`；气泡里**已流出的 token 保留**（`finally` 里只把 `streaming` 置 false，`notebooks.ts:639`） |
| 流正常关闭但没收到 `done` | 没有 | `notebooks.ts:603–608` 设 `interrupted` | `ChatBox:68–74`：**「连接中断，已保留已生成的内容，可重新发送重试」** |
| 收到过 token 但序号有缺口 | 没有（帧丢了） | `api/chat.ts:276–278` → `onIncomplete` → `notebooks.ts:594–601` 设 `incomplete` + `errorMessage = '回答可能不完整，可重试'` | `ChatBox:68–73`（`interrupted` + `incomplete` 优先），文案用后者 |
| 用户点取消 | 服务端按断开处理，写 `interrupted` | `notebooks.ts:611–614` 设 `cancelled`，清空 `errorMessage` | `ChatBox:64–66`「已取消本次提问」 |
| `error` 帧的 `code` 字段 | 已在发（`upstream_error` / `upstream_timeout` / `internal`） | **没消费**（`api/chat.ts:156` 只传 message；`api/chat.py:257` 的注释自己写明了「本切片前端还没消费 code」） | 不影响文案 |

落库侧：失败轮 `status='failed'` + `error_code`（`chat_service.py:801–812`），刷新后历史里是同一句 `failure_message`。

### 9.2 改造后的表达（结论：前端零改动）

| 新的失败点 | 走哪条 | 用户看到 |
|---|---|---|
| 首字前 `DeadlineExceeded`（>90s 没出字） | `error` 帧 | 红色 alert：「生成失败：上游响应超时，请稍后重试」——前提是 §7 风险 1 那条 `failures.py` 的分类改到位 |
| 首字前 `UpstreamError`（重试 3 次都失败） | `error` 帧 | 同上 |
| 已出字后 `DeadlineExceeded` / `UpstreamError` | `error` 帧 | 红色 alert + 气泡里半截正文。**与「连接中断」区分得开**：`interrupted` 只有 `catch` 分支才置位（`notebooks.ts:616`），`error` 帧不进 `catch`，所以显示的是 `chat-box__error` 而不是 `chat-box__interrupted` |

需要显式确认的两条不变式：
1. **不新增帧类型、不新增字段**。中途中止已经能被「收到过 token、没收到 done、收到 error」三者组合识别，加一个 `partial: true` 只会让前端多写一个分支。
2. **不重放**。`api/chat.ts:208–209` 的注释已经写明「流打开后任何失败都不重试」，客户端侧的首字前重试发生在**服务端**，前端看不到第二次请求。

**frontend 的 `code` 消费**：评审未列入本轮，保持「前端零改动」。是否让 `upstream_timeout` 渲染成带「重试」按钮的提示，留作独立一片（需要 UI 决策），见 §10 第 5 条。

---

## 10. 仍未定（八条已裁决，剩下的是带条件的收尾项）

已裁决的八条见 §0.1 处置表，不重复。这里只列「必须有人跟到底」的：

| # | 事项 | 现在的状态 | 关闭条件（谁、看什么） |
|---|---|---|---|
| 1 | 三个估数回填（210 / 150 / 120） | 先上，标了依据强度 | c1 数据到手一周内回填 §4 末段那张表。c5 的验收包含这一项，不填不算做完 |
| 2 | `glm-4` 走 `create_chat_client` 的等价性 | 待验证 | c4 提交说明贴一次真 key 输出：`choices[0].message.content` 是纯文本、`max_tokens=50` 生效、不需要 `response_format` |
| 3 | 单题总闸 540s | 只标记（评审 R13） | c1 第一轮 P99 回来就处理。届时二选一：抬总闸（会超 600s 租约，需 R2 配合）或压内层 2 次重试（改出题行为，需另开单）。**现在不动** |
| 4 | embedding 批量总闸 120s | 估 | `stage="embedding"` 的整批 P99 × 1.5 |
| 5 | 前端是否消费 `error.code` | 不做 | 独立一片，需要 UI 决策；本单的验收标准是「前端零改动」 |
| 6 | `_IMPORT_ALLOWED` 能否再缩到 1 条 | 现在 2 条（`chat.py` / `config.py`） | c4 之后若 `llm/chat.py` 也不再直接 `import openai`（改用 httpx），可缩到 1 条。不在本单 |
| 7 | 单题总闸与「最多 6 次调用」的算术 | 平均每次只剩 90s | 若 P99 单次 = 120s，第三次调用就会先撞 540s。与第 3 条同一个决策，合并处理 |
| 8 | `docs/STATUS.md` 的「超时/重试」一行 | 还是旧口径（首字 90 / 分片 90 / 整轮 240） | c6 落地时补上「客户端单次预算」与 503 契约变更，只改那一行 |
