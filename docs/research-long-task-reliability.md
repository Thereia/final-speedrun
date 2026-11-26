# 长耗时任务在中断、重试、并发、部分失败下的可靠性做法

> 状态与来源
>
> - 调研范围：官方文档、设计文档、源码、规范。标签 `[官方]` 指厂商或项目官方文档，`[源码]` 指官方仓库代码或规范原文，`[第三方]` 指个人或社区作者的技术文章，`[未找到]` 指检索后没有找到官方表述。
> - 引用均为原文摘录，英文保持原样。凡是原文没有明说、由我推导的结论，全部放在第 8 节「我的推断」，正文不混入。
> - 文档版本以抓取时为准：PostgreSQL 19 文档、Kubernetes v1.37 文档站、Temporal 文档站 2026 版、Celery 5.7、Kafka trunk、gRPC A6 提案、RFC 9110。
> - 本次只做调研，未修改代码、未起服务、未连数据库。

## 0. 结论速览

| 问题 | 业界主流的答案 | 关键来源 |
| --- | --- | --- |
| 少量长任务用什么编排 | 有 Postgres 就用「表即队列」：一行一个任务，状态机 + 租约 + 唯一键 + 同事务入队。专用工作流引擎只在需要跨服务、跨天、可重放时才回本 | [Temporal](https://docs.temporal.io/evaluate/why-temporal) [pgmq](https://github.com/pgmq/pgmq) |
| 卡死怎么回收 | 租约 + 心跳 + 常驻周期扫描（level-triggered 控制循环），不是事件驱动的一次性清扫 | [Kubernetes 控制器](https://kubernetes.io/docs/concepts/architecture/controller/) |
| 心跳与租约的比例 | 心跳间隔不超过租约的 1/3，实际生产系统常见 1/3 到 1/4 | [Kafka 源码](https://raw.githubusercontent.com/apache/kafka/trunk/clients/src/main/java/org/apache/kafka/clients/CommonClientConfigs.java) |
| 部分失败怎么写不坏 | 产物与完成标记同事务；跨不进同一事务的步骤，产物带唯一键用 `ON CONFLICT` 去重，状态由数据推导 | [que](https://github.com/que-rb/que) [PG INSERT](https://www.postgresql.org/docs/current/sql-insert.html) |
| 重试 | 只重试超时、5xx、429，退避带 jitter，有次数上限和配额；非幂等写要么带 idempotency key 要么不重试 | [AWS](https://docs.aws.amazon.com/sdkref/latest/guide/feature-retry-behavior.html) [Stripe](https://docs.stripe.com/api/idempotent_requests) |
| 关停 | 停止接新任务，等在途任务跑完，超时强杀。uvicorn 默认不设超时，Kubernetes 默认给 30 秒 | [uvicorn 源码](https://raw.githubusercontent.com/encode/uvicorn/master/uvicorn/server.py) [k8s](https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/) |

## 1. 少量长任务的编排该用什么

### 1.1 进程内后台任务能撑到多大

FastAPI 自己的文档给了边界条件。它把 `BackgroundTasks` 定位成轻量场景，并在 Caveat 里明确写了换挡信号：

> If you need to perform heavy background computation and you don't necessarily need it to be run by the same process (for example, you don't need to share memory, variables, etc), you might benefit from using other bigger tools like Celery. They tend to require more complex configurations, a message/job queue manager, like RabbitMQ or Redis, but they allow you to run background tasks in multiple processes, and especially, in multiple servers. [官方]

这段话给的是一个具体判据：**是否需要跨进程或跨机器**。不需要，就在进程内；需要，就换。

关停语义要看源码，文档没有讲清楚的部分全在这里。

`BackgroundTasks` 会在请求协程里被 `await` 掉，所以它跑在 uvicorn 的请求任务之内：

> `class BackgroundTasks(BackgroundTask): ... async def __call__(self) -> None: for task in self.tasks: await task()` [源码 starlette/background.py](https://raw.githubusercontent.com/encode/starlette/master/starlette/background.py)

uvicorn 关闭时只等待它自己登记在 `server_state.tasks` 里的任务，超时就取消：

> `async with asyncio.timeout(self.config.timeout_graceful_shutdown): await self._wait_tasks_to_complete()` ... `logger.error("Cancel %s running task(s), timeout graceful shutdown exceeded", len(self.server_state.tasks))` ... `t.cancel(msg="Task cancelled, timeout graceful shutdown exceeded")` [源码 uvicorn/server.py](https://raw.githubusercontent.com/encode/uvicorn/master/uvicorn/server.py)

`--timeout-graceful-shutdown` 的默认值是 `None`：

> `@click.option("--timeout-graceful-shutdown", type=int, default=None, help="Maximum number of seconds to wait for graceful shutdown.")` [源码 uvicorn/main.py](https://raw.githubusercontent.com/encode/uvicorn/master/uvicorn/main.py)

结论分两层。`await` 型后台任务（`BackgroundTasks`）会被关停等到，因为它在请求任务内部。`asyncio.create_task` 型不算，因为应用层没有任何 API 能把它登记进 `server_state.tasks`，那个集合由 HTTP protocol 持有（`self.tasks = server_state.tasks`，见 [h11_impl.py](https://raw.githubusercontent.com/encode/uvicorn/master/uvicorn/protocols/http/h11_impl.py)）。

### 1.2 数据库当队列

PostgreSQL 官方文档对 `SKIP LOCKED` 的定性写得很谨慎，这句是全部相关讨论的源头：

> With `SKIP LOCKED`, any selected rows that cannot be immediately locked are skipped. Skipping locked rows provides an inconsistent view of the data, so this is not suitable for general purpose work, but can be used to avoid lock contention with multiple consumers accessing a queue-like table. [官方 SELECT](https://www.postgresql.org/docs/current/sql-select.html)

pgmq 把这件事做成了一个扩展，语义是「可见性超时」，也就是租约：

> pgmq guarantees exactly once delivery of a message within a visibility timeout. The visibility timeout is the amount of time a message is invisible to other consumers after it is read. [官方 pgmq README](https://github.com/pgmq/pgmq)

它的 `read` 实现是一条 SQL，把「谁拿了」写进行里，把到期时间写进 `vt` 字段，把投递次数写进 `read_ct`：

> （节选）`WITH cte AS ( SELECT msg_id FROM pgmq.%I WHERE vt <= now() ... ORDER BY msg_id ASC LIMIT $1 FOR UPDATE SKIP LOCKED ) UPDATE pgmq.%I m SET last_read_at = clock_timestamp(), vt = clock_timestamp() + %L, read_ct = read_ct + 1 FROM cte WHERE m.msg_id = cte.msg_id RETURNING ...` [源码 pgmq.sql](https://raw.githubusercontent.com/pgmq/pgmq/main/pgmq-extension/sql/pgmq.sql)

这段 SQL 同时回答了两个问题。「任务被谁拿了」看 `vt` 是否被推后。「拿的人死了怎么办」等 `vt` 过期，消息重新可见，任何人可以再拿，`read_ct` 记下发过几次。没有额外的锁表，也没有协调服务。

que 走了另一条路，用 advisory lock，卖点是和数据共享同一套事务语义：

> Que is a high-performance job queue that improves the reliability of your application by protecting your jobs with the same ACID guarantees as the rest of your data. ... manages jobs using advisory locks, which gives it several advantages over other RDBMS-backed queues: Concurrency - Workers don't block each other when trying to lock jobs, as often occurs with "SELECT FOR UPDATE"-style locking. [源码 que README](https://github.com/que-rb/que)

Oban 的差异化在「插入即触发」和唯一约束：

> **Triggered Execution** - Insert triggers ensure that jobs are dispatched on all connected nodes as soon as they are inserted into the database. **Unique Jobs** - Duplicate work can be avoided through unique job controls. [官方 Oban README](https://github.com/oban-bg/oban)

River 的文档把「事务性入队」单列成一篇（[Transactional enqueueing](https://riverqueue.com/docs/transactional-enqueueing)），功能清单里另有 Job retries、Resumable jobs、Dead letter queue。这几页正文没有抓到可引用段落，此处只记功能存在，不引用措辞 [未找到]。

`LISTEN/NOTIFY` 是信号，不是队列。官方的两条约束决定了它的位置：

> The `NOTIFY` command sends a notification event together with an optional "payload" string to each client application that has previously executed `LISTEN channel` for the specified channel name in the current database. [官方 NOTIFY](https://www.postgresql.org/docs/current/sql-notify.html)

> if a `NOTIFY` is executed inside a transaction, the notify events are not delivered until and unless the transaction is committed. [官方 NOTIFY](https://www.postgresql.org/docs/current/sql-notify.html)

只在线的监听者收得到，断开就丢。所以它适合用来缩短轮询延迟，不能用来承载任务状态。

### 1.3 专用工作流引擎解决什么

Temporal 官方对「为什么不能只用队列」给出的原话，是把队列列进了一串手工零件里：

> A process crashes halfway through a payment. An API times out on the third of five calls. A step waits three days for a person to approve it. The usual answer is retry logic, a state table, a message queue, a scheduler, and a reconciliation job — code that has nothing to do with the problem you set out to solve, and that you have to test and operate forever. [官方 Why Temporal](https://docs.temporal.io/evaluate/why-temporal)

它替换掉的东西列成了表，这张表本身就是「引擎解决的核心问题」清单：

| 问题 | 没有引擎 | 有引擎 |
| --- | --- | --- |
| 一步失败 | 每个调用点自己写重试和退避 | Retry Policy 由服务执行 |
| 进程中途崩溃 | 状态表、检查点列、恢复任务 | Event History 与 Replay |
| 一步要等几天 | 调度器、轮询任务、超时清扫 | Workflow 里的 Timer，跨重启有效 |
| 事务半完成 | 手写补偿和清理 | 普通控制流里的 Saga |

（表格内容摘自 [官方 Why Temporal](https://docs.temporal.io/evaluate/why-temporal)）

可重放执行的表述：

> Temporal runs your application code as a Durable Execution. Once a Workflow starts, it runs to completion, whether that takes a second or a year. If the process running it crashes, the Temporal Service hands the work to another process, which replays the Event History and resumes at the point where it stopped. [官方 Understanding Temporal](https://docs.temporal.io/evaluate/understanding-temporal)

Temporal 的 worker 拉模式也写得很直接：

> Workers do not receive work; they ask for it. Each Worker polls one or more named Task Queues, and the Temporal Service matches pending Tasks to the Workers polling that queue. Nothing is pushed to a Worker. [官方 Understanding Temporal](https://docs.temporal.io/evaluate/understanding-temporal)

同类引擎的说法基本一致。AWS Step Functions 把重试做成状态机里的声明式字段，默认 `IntervalSeconds` 1、`MaxAttempts` 3、`BackoffRate` 2.0，并且状态报错时默认整条执行失败：

> When a state reports an error, Step Functions defaults to failing the entire state machine execution. [官方 Step Functions](https://docs.aws.amazon.com/step-functions/latest/dg/concepts-error-handling.html)

> `MaxAttempts` (Optional) A positive integer that represents the maximum number of retry attempts (3 by default). ... `BackoffRate` ... By default, the `BackoffRate` value increases by 2.0. [官方 Step Functions](https://docs.aws.amazon.com/step-functions/latest/dg/concepts-error-handling.html)

Azure Durable Functions 的定位句：

> The Durable Functions runtime manages state, checkpoints, retries, and recovery so your workflows can run reliably for long periods. [官方 Durable Functions](https://learn.microsoft.com/en-us/azure/azure-functions/durable/durable-functions-overview)

Restate 的定位句：

> Durable execution: Code automatically stores completed steps and resumes from where it left off when recovering from failures. [官方 Restate](https://docs.restate.dev/)

引入成本不在 API 上，在运维上。Temporal 需要一个服务端集群加一队 worker 进程，Restate 需要它的 runtime，Step Functions 与 Durable Functions 把执行交给云厂商。共同的代价是：业务代码要么可重放（Temporal 要求确定性），要么被平台托管（云函数），两者都改变部署形态。

### 1.4 档位判断

| 档位 | 适用条件 | 主要代价 |
| --- | --- | --- |
| 进程内 `asyncio` / `BackgroundTasks` | 单进程、任务秒级到分钟级、重启丢任务可接受 | 关停即丢，没有重放，没有租约 |
| 表即队列（同一 Postgres） | 已有一个可靠的库、任务分钟级到小时级、需要「拿了就记下、死了能重拿」 | 要自己写轮询、租约、回收、幂等，约几百行 |
| 工作流引擎 | 跨服务、跨天、需要人工审批、需要可重放补偿 | 新运行时/新进程，代码受确定性约束 |

对「单体 FastAPI + PostgreSQL、两个长任务、没有消息队列、也没有 Redis 队列」这个规模，第三档的收益用不上（我们不跨服务、不需要重放几天前的状态），第一档已经证明不够（重启就会丢在途任务）。第二档是当前的形状，因为生产者和消费者本来就在同一个库里，入队可以和业务写入放进同一个事务，而这一点用外部队列反而做不到。

## 2. 租约、心跳、卡死回收

### 2.1 租约与心跳的典型参数

| 系统 | 租约 | 心跳/续期间隔 | 比例 | 来源 |
| --- | --- | --- | --- | --- |
| Kafka consumer group | `session.timeout.ms` | `heartbeat.interval.ms` | 官方明写「不超过 1/3」 | [源码 CommonClientConfigs.java](https://raw.githubusercontent.com/apache/kafka/trunk/clients/src/main/java/org/apache/kafka/clients/CommonClientConfigs.java) |
| Kubernetes kubelet node lease | `NodeLeaseDurationSeconds` 40s | `NodeStatusUpdateFrequency` 10s | 1/4 | [源码 defaults.go](https://raw.githubusercontent.com/kubernetes/kubernetes/master/pkg/kubelet/apis/config/v1beta1/defaults.go) |
| client-go leader election | `LeaseDuration` 15s | `RenewDeadline` 10s，`RetryPeriod` 2s | 续期窗口 2/3，重试 1/7.5 | [源码 leaderelection.go](https://raw.githubusercontent.com/kubernetes/client-go/master/tools/leaderelection/leaderelection.go) [文档](https://pkg.go.dev/k8s.io/client-go/tools/leaderelection) |
| pgmq | `vt` 秒数，每次 read 重设 | 每次 `read` 就是一次续期 | 由调用方定 | [源码 pgmq.sql](https://raw.githubusercontent.com/pgmq/pgmq/main/pgmq-extension/sql/pgmq.sql) |
| Temporal Activity | `Heartbeat Timeout` = 两次心跳的最大间隔 | 由 Activity 代码显式 heartbeat | 由调用方定 | [官方](https://docs.temporal.io/encyclopedia/detecting-activity-failures) |

唯一一条写成规则的官方表述来自 Kafka 的配置注释：

> Heartbeats are used to ensure that the consumer's session stays active ... the value must be set lower than session.timeout.ms, but typically should be set no higher than 1/3 of that value. [源码](https://raw.githubusercontent.com/apache/kafka/trunk/clients/src/main/java/org/apache/kafka/clients/CommonClientConfigs.java)

Temporal 把两个概念分开了，这一点比「一个租约包打天下」更精确。「执行花了多久」和「进程是不是还活着」是两件事：

> The Temporal Server doesn't detect failures when a Worker loses communication with the Server or crashes. Therefore, the Temporal Server relies on the Start-To-Close Timeout to force Activity retries. [官方](https://docs.temporal.io/encyclopedia/detecting-activity-failures)

> A Heartbeat Timeout is the maximum time between Activity Heartbeats. [官方](https://docs.temporal.io/encyclopedia/detecting-activity-failures)

另外一条容易被忽略的官方建议：`Start-To-Close` 必须大于该 Activity 可能的最长执行时间，否则正常的长任务会被当成卡死反复重试。

### 2.2 回收扫描由谁做、多久一次

**反面教材有官方原文，就在 Celery 的 Redis 文档里。** 它描述的正是「租约短于实际耗时」的后果：

> If a task isn't acknowledged within the Visibility Timeout the task will be redelivered to another worker and executed. This causes problems with ETA/countdown/retry tasks where the time to execute exceeds the visibility timeout; in fact if that happens it will be executed again, and again in a loop. To remediate that, you can increase the visibility timeout to match the time of the longest ETA you're planning to use. [官方 Celery](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html)

Redis transport 的默认可见性超时是 3600 秒，也就是一小时。任何超过一小时的 Celery 任务在默认配置下会被重复投递。

**「扫描」这件事的可靠性模型，Kubernetes 控制器给的答案最清楚。** 它不是扫一次，而是一个永不结束的循环：

> In the context of Kubernetes, a control loop is a non-terminating loop that regulates the state of a system. Here is one example of a control loop: a thermostat in a room. When you set the temperature, that's telling the thermostat about your desired state. The actual room temperature is the current state. The thermostat acts to bring the current state closer to the desired state. [官方 Controllers](https://kubernetes.io/docs/concepts/architecture/controller/)

> The controller(s) for that resource are responsible for making the current state come closer to that desired state. [官方 Controllers](https://kubernetes.io/docs/concepts/architecture/controller/)

差别在于「期望状态 vs 实际状态」是每轮重新计算的。事件驱动的一次性清扫依赖「那条事件没丢」，而进程崩溃、消息重投、时钟跳变都会让事件丢。控制器模式不依赖任何一个事件，只依赖当前快照。所以重启之后不需要补事件，下一轮扫描自然会看见所有不符合期望的行。

Lease 在 Kubernetes 里同时承担两件事，节点心跳和 leader 选举：

> Lease objects in the coordination.k8s.io group are used for system-critical capabilities such as node heartbeats and component-level leader election. ... Kubernetes also uses Leases to ensure only one instance of a component is running at any given time. [官方 Leases](https://kubernetes.io/docs/concepts/architecture/leases/)

字段就是租约需要的那三个：

> `spec: holderIdentity: ... leaseDurationSeconds: 3600 renewTime: "2023-07-04T21:58:48.065888Z"` [官方 Leases](https://kubernetes.io/docs/concepts/architecture/leases/)

至于「多久扫一次」，没有官方数值规定。可参照的量级是租约本身：kubelet 的 `NodeStatusUpdateFrequency` 默认为 10 秒，节点租约 `NodeLeaseDurationSeconds` 默认为 40 秒，一次漏检的容忍窗口是 4 个周期。扫描周期和租约同数量级即可，比租约短很多只会增加空转查询。

### 2.3 fencing token

定义和必要性来自 Kleppmann 对分布式锁的分析。他的论点是租约到期不代表持有者停止动作：

> You simply cannot make any assumptions about timing, which is why the code above is fundamentally unsafe, no matter what lock service you use. ... The fix for this problem is actually pretty simple: you need to include a fencing token with every write request to the storage service. In this context, a fencing token is simply a number that increases (e.g. incremented by the lock service) every time a client acquires the lock. [第三方 Kleppmann](https://martin.kleppmann.com/2016/02/08/how-to-do-distributed-locking.html)

他的例子是一个拿到租约后长时间停顿（GC pause）的进程，醒来后仍然会把自己的写请求发到存储层，此时租约早已归别人。

必需的场景只有一个：**旧持有者在租约过期后仍然有能力写同一份数据**。这与「谁有权执行」无关，只与「谁能写」有关。如果所有写入都带上租约标识做条件更新（`WHERE id = :id AND lease_token = :token`），存储层自己就完成了 fencing，不需要额外发号。

不需要的场景同样清楚：任务只往自己的行里写、租约字段本身就参与 `WHERE` 条件时，重复执行最多是浪费一次调用，不是数据损坏。

## 3. 幂等与「完成标记与产物同事务」

### 3.1 三种手段的适用边界

| 手段 | 解决什么 | 不解决什么 | 来源 |
| --- | --- | --- | --- |
| Transactional outbox | 业务写库与「对外发布事件」的原子性 | 事件消费者自身的幂等 | [Debezium](https://debezium.io/documentation/reference/stable/transformations/outbox-event-router.html) [microservices.io](https://microservices.io/patterns/data/transactional-outbox.html) |
| Idempotency key | 客户端重试同一个请求不产生第二次副作用 | 服务端崩溃后的恢复 | [Stripe](https://docs.stripe.com/api/idempotent_requests) |
| Unique constraint / `ON CONFLICT` | 单库内同一业务键只允许一份产物 | 多次调用外部服务的重复计费 | [PostgreSQL](https://www.postgresql.org/docs/current/sql-insert.html) |

Debezium 对 outbox 的动机写得很直接：

> The outbox pattern is a way to safely and reliably exchange data between multiple (micro) services. An outbox pattern implementation avoids inconsistencies between a service's internal state (as typically persisted in its database) and state in events consumed by services that need the same data. [官方 Debezium](https://debezium.io/documentation/reference/stable/transformations/outbox-event-router.html)

Stripe 的边界条件是「重试」而不是「恢复」，它把第一次的响应存下来复用：

> The API supports idempotency for safely retrying requests without accidentally performing the same operation twice. ... For API v1, Stripe saves the status code and body of the first request made with a given idempotency key after endpoint execution begins. Retries with the same key return the saved response, including 500 errors. [官方 Stripe](https://docs.stripe.com/api/idempotent_requests)

> For API v1, you can remove keys from the system automatically after they're at least 24 hours old. ... we suggest using V4 UUIDs. [官方 Stripe](https://docs.stripe.com/api/idempotent_requests)

注意「包括 500 错误也返回存的响应」，也就是说 key 的语义是「这个请求执行过」，不是「这个请求成功过」。

唯一约束是三者里最便宜的一个，PostgreSQL 把它写成了语法：

> `ON CONFLICT` can be used to specify an alternative action to raising a unique constraint or exclusion constraint violation error. [官方 INSERT](https://www.postgresql.org/docs/current/sql-insert.html)

### 3.2 「业务写成功但状态标记没写」

业界的解法有三种，按成本从低到高：

1. **同事务**。两者在同一个库，就一起提交。que 的整个卖点就是这个：
   > protecting your jobs with the same ACID guarantees as the rest of your data. [源码 que README](https://github.com/que-rb/que)
2. **状态由数据推导**。不单独存「完成了几题」，而是每次 `count(*)` 产物行。这样不存在两份真相，也就不存在不一致。
3. **reconciliation**。Temporal 把它列为「没有引擎时你必须自己写的那部分」：
   > The usual answer is retry logic, a state table, a message queue, a scheduler, and a reconciliation job. [官方](https://docs.temporal.io/evaluate/why-temporal)

### 3.3 有没有官方明确说「完成标记必须与产物同事务」

没有找到这句话的原文 [未找到]。找到的是三条等价的间接表述：que 的 ACID 声明、Debezium 对 outbox 动机的表述、pgmq 的 `read` 把「拿走」和「到期时间」写进同一条 `UPDATE`（[源码](https://raw.githubusercontent.com/pgmq/pgmq/main/pgmq-extension/sql/pgmq.sql)）。

反例方向也有据可查。Celery 的可见性超时机制本身就是「状态标记（ack）与产物分开写」的直接后果：worker 跑完但 ack 没到，任务被重投，副作用发生第二次（见 2.2 引文）。

## 4. 重试与超时

### 4.1 错误分类与退避

AWS SDK 的默认模式是分类退避加配额，这是目前文档最完整的实现说明：

> Standard mode retries failed requests using exponential backoff with jitter. It uses shorter delays for transient errors (such as network timeouts) and longer delays for throttling errors (such as `ThrottlingException`). Standard mode includes a retry quota, a token bucket that deducts tokens for each retry and replenishes tokens when requests succeed. When the available tokens are exhausted, the SDK returns the error without retrying. [官方 AWS](https://docs.aws.amazon.com/sdkref/latest/guide/feature-retry-behavior.html)

模式选择也有明确的适用条件：

| 模式 | 适用 |
| --- | --- |
| `standard`（默认） | 所有工作负载 |
| `adaptive` | 单资源、限流重、能容忍延迟 |
| `legacy` | 仅为向后兼容 |

（摘自 [官方 AWS](https://docs.aws.amazon.com/sdkref/latest/guide/feature-retry-behavior.html)）

Google 的说法更严格，重试要同时满足两个条件，并且列出了反模式：

> You should generally use exponential backoff with jitter to retry requests that meet both the response and idempotency criteria. ... Retrying without backoff: Retrying requests immediately or with very short delays can lead to cascading failures. ... Unconditionally retrying non-idempotent operations: Repeatedly executing operations that are not idempotent can lead to unintended side effects. [官方 Google Cloud](https://cloud.google.com/storage/docs/retry-strategy)

幂等的规范定义在 RFC 9110：

> A request method is considered "idempotent" if the intended effect on the server of multiple identical requests with that method is the same as the effect for a single such request. [规范 RFC 9110 §9.2.2](https://www.rfc-editor.org/rfc/rfc9110.html#section-9.2.2)

各家的默认参数可以直接拿来当起点：

| 系统 | 初始间隔 | 上限 | 倍数 | 次数上限 | 不可重试错误 |
| --- | --- | --- | --- | --- | --- |
| Temporal Activity 默认 Retry Policy | 1s | 100s | 2.0 | 0 = 无限 | 默认没有 |
| Step Functions Retry | 1s | `MaxDelaySeconds` | 2.0 | 3 | 由 `ErrorEquals` 指定 |
| AWS SDK standard | jitter 内的指数退避 | 由模式定 | 由模式定 | 由配置定 | 非瞬时错误不重试 |

（Temporal 数据见 [官方 Retry Policies](https://docs.temporal.io/encyclopedia/retry-policies)，Step Functions 见 [官方](https://docs.aws.amazon.com/step-functions/latest/dg/concepts-error-handling.html)，AWS 见上引文档）

Temporal 的两个默认值值得单独盯一下，因为它们是「不安全默认」，在自研系统里照抄会出事：

> By default, the maximum attempt of retries are set to zero which is evaluated as unlimited and non-retryable errors default to none. [官方](https://docs.temporal.io/encyclopedia/retry-policies)

无限重试在一个有 event history、有可视状态、有人盯着的平台上可以接受。在没有这些设施的自研系统里，它等于让一个死循环永远转下去。

### 4.2 超时预算与 deadline 传播

gRPC 的定义和「服务端也要响应取消」这条约束：

> A deadline is used to specify a point in time past which a client is unwilling to wait for a response from a server. ... A gRPC server deals with this situation by automatically cancelling a call (CANCELLED status) once a deadline set by the client has passed. Please note that the server application is responsible for stopping any activity it has spawned to service the RPC. If your application is running a long-running process you should periodically check if the RPC that initiated it has been cancelled and if so, stop the processing. [官方 gRPC](https://grpc.io/docs/guides/deadlines/)

这段的重点是最后一句。取消信号只到协程边界，不会自动杀掉你派出去的后台工作。长任务必须自己周期性检查上游还在不在。

传播要求：

> Your server might need to call another server to produce a response. In these cases where your server also acts as a client you would want to honor the deadline set by the original client. [官方 gRPC](https://grpc.io/docs/guides/deadlines/)

Google 的实践版本更具体，把整体预算和重试绑在一起：

> Use context timeouts to set an overall deadline on the call, including retries. [官方 Google Cloud](https://cloud.google.com/storage/docs/retry-strategy)

「每一层各设超时导致上游超时被下游放大」这个坑，机制上就是上面两条的反面：如果每一层都重新从「现在」起算自己的超时，那么最外层给了 30 秒，内层可以合法地花掉 30 秒，再下一层又是 30 秒。上游早就放弃了，下游还在算。正确的做法是传绝对截止时间（deadline），不是传相对时长，并且每层用「剩余时间」判断。

### 4.3 重试风暴与幂等要求

gRPC 用 token bucket 做重试限流，参数是明确写出来的：

> `"retryThrottling": { "maxTokens": 10, "tokenRatio": 0.1 }` ... Every failed RPC will decrement the `token_count` by 1. Every successful RPC will increment the `token_count` by `tokenRatio`. If `token_count` is less than or equal to the threshold, defined to be `(maxTokens / 2)`, then RPCs will not be retried until `token_count` rises over the threshold. [源码 gRFC A6](https://raw.githubusercontent.com/grpc/proposal/master/A6-client-retries.md)

这就是「重试预算」的实现形态。失败越多，可用重试额度越低，成功率低于阈值后直接停止重试，让错误快速冒到上层。AWS 的 retry quota 是同一思路。（[官方 gRPC Retry](https://grpc.io/docs/guides/retry/) 也提到 `retry throttling` 与 `server push back`。）

非幂等操作重试的标准防护有两条，都有官方出处。入口带 idempotency key（Stripe），或者干脆不重试（Google 与 RFC 9110 的幂等定义）。在此基础上，重试次数上限、jitter、配额三者缺一不可。

## 5. 优雅关停与在途任务

| 系统 | 停止接新任务 | 等在途完成 | 超时处理 | 来源 |
| --- | --- | --- | --- | --- |
| uvicorn | 关闭所有连接（`connection.shutdown()`） | 等 `server_state.tasks` 里的任务 | 超时后逐个 `cancel`，日志 `timeout graceful shutdown exceeded` | [源码 server.py](https://raw.githubusercontent.com/encode/uvicorn/master/uvicorn/server.py) |
| Kubernetes Pod | EndpointSlice 移除，发 SIGTERM | `terminationGracePeriodSeconds` | 默认 30 秒后强杀 | [官方](https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/) |
| Celery | TERM 起 warm shutdown | `finish all currently executing tasks before it actually terminates` | QUIT 起 cold shutdown，立刻停 | [官方](https://docs.celeryq.dev/en/stable/userguide/workers.html) |
| Sidekiq | TSTP（quiet）停止取新任务 | 继续跑当前 job | TERM 按 `-t` 超时关 | [官方 Sidekiq Signals](https://github.com/sidekiq/sidekiq/wiki/Signals) |

原文：

> When the worker receives the TERM signal, it will initiate a warm shutdown. The worker will finish all currently executing tasks before it actually terminates. ... Cold shutdown is initiated when the worker receives the QUIT signal. The worker will stop all currently executing tasks and terminate immediately. [官方 Celery](https://docs.celeryq.dev/en/stable/userguide/workers.html)

> TSTP tells Sidekiq to "quiet" as it will be shutting down at some point in the near future. It will stop fetching new jobs but continue working on current jobs. Use TSTP + TERM to guarantee shutdown within a time period. Best practice is to send TSTP at the start of a deploy and TERM at the end of a deploy. [官方 Sidekiq](https://github.com/sidekiq/sidekiq/wiki/Signals)

> A Pod is granted a term to terminate gracefully, which defaults to 30 seconds. [官方](https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/)

**关停超时给多长，取决于最长的那一个不可中断单元，不取决于任务总时长。** 顺序是：先停接新任务（这一步必须瞬时），再给在途任务足够的余量跑完「一个最小的可中断单元」，最后强杀。所以这个值的下限是一次外部调用（例如一次 LLM 请求加一次批量 embedding 的最坏耗时），上限是编排层的强杀时间（Kubernetes 默认 30 秒）。两次超时要对齐，否则编排层强杀会先发生，应用层的 drain 永远等不到。

## 6. 主流明确不做的事

| 做法 | 主流为什么不做 | 来源 |
| --- | --- | --- |
| 通用兜底重试包装，一个装饰器套所有调用 | 重试决策依赖两件事：错误类型（429/5xx/超时 vs 4xx）和幂等性。这两者只有调用点自己知道，包装层拿不到 | [Google](https://cloud.google.com/storage/docs/retry-strategy) [AWS](https://docs.aws.amazon.com/sdkref/latest/guide/feature-retry-behavior.html) |
| 自研分布式锁来替代数据库约束 | 没有 fencing token 的租约锁在任意时钟与网络假设下都不安全；而在同一个库里，唯一约束和行锁已经具备事务语义 | [Kleppmann](https://martin.kleppmann.com/2016/02/08/how-to-do-distributed-locking.html) [que](https://github.com/que-rb/que) |
| 长任务里长期持有一个数据库连接或事务 | PostgreSQL 专门提供了 `idle_in_transaction_session_timeout`，官方说明它的用途就是防止空闲会话占着锁；默认值为 0 意味着不设防 | [官方 PG](https://www.postgresql.org/docs/current/runtime-config-client.html) |
| 用 `LISTEN/NOTIFY` 当队列 | 只投给当前在线监听者，事务提交才发。它缩短延迟，不保存状态 | [官方 PG](https://www.postgresql.org/docs/current/sql-notify.html) |
| 用「重启再跑一遍」代替幂等 | 只在「重跑不产生额外副作用」或「产物可覆盖/可由数据推导」时才成立。控制器模式成立是因为它每轮重算期望状态；不满足时重跑等于双写 | [官方 k8s Controllers](https://kubernetes.io/docs/concepts/architecture/controller/) |
| 事件驱动的一次性清扫（只在启动时扫一遍） | 依赖事件不丢，而崩溃、重投、时钟跳变都会丢事件；level-triggered 每轮重算实际状态，不依赖任何单个事件 | [官方 k8s Controllers](https://kubernetes.io/docs/concepts/architecture/controller/) [Celery 可见性超时](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html) |
| 无上限重试 | Temporal 的「0 = 无限」默认值是给有 event history、可查询、可人工终止的平台用的；没有这些设施时，无限重试等于让死循环常驻 | [官方 Temporal](https://docs.temporal.io/encyclopedia/retry-policies) |
| 每层各自从「现在」起算超时 | 上游放弃后下游仍在算，总耗时按层数相乘而不是相加 | [官方 gRPC](https://grpc.io/docs/guides/deadlines/) |

## 7. 长任务 code review checklist

| # | 一条规则 | 来源 |
| --- | --- | --- |
| 1 | 任务是一个有显式状态机的行，字段至少有 `status`、`owner`、`lease_expires_at`、`attempt` | [pgmq](https://raw.githubusercontent.com/pgmq/pgmq/main/pgmq-extension/sql/pgmq.sql) |
| 2 | 拿任务用一条 `UPDATE ... WHERE status = 'pending' ... RETURNING`，不做「先查后改」两步 | [PG SELECT](https://www.postgresql.org/docs/current/sql-select.html) |
| 3 | 心跳间隔不超过租约的 1/3 | [Kafka 源码](https://raw.githubusercontent.com/apache/kafka/trunk/clients/src/main/java/org/apache/kafka/clients/CommonClientConfigs.java) |
| 4 | 回收扫描常驻周期运行，周期与租约同数量级，而不是只在启动时扫一次 | [k8s Controllers](https://kubernetes.io/docs/concepts/architecture/controller/) |
| 5 | 租约必须大于该任务最坏单步耗时，否则正常任务会被判死并重复执行 | [Celery](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html) |
| 6 | 产物与完成标记在同一事务里提交 | [que](https://github.com/que-rb/que) |
| 7 | 跨不进同一事务的步骤，产物带业务唯一键，写入用 `ON CONFLICT` 去重 | [PG INSERT](https://www.postgresql.org/docs/current/sql-insert.html) |
| 8 | 计数与进度由产物行推导，不单存一份计数 | [Debezium outbox 动机](https://debezium.io/documentation/reference/stable/transformations/outbox-event-router.html) |
| 9 | 每次外部调用都有超时，并且整条链路共享一个 deadline（传绝对时间，不传剩余时长） | [gRPC Deadlines](https://grpc.io/docs/guides/deadlines/) |
| 10 | 只重试超时、5xx、429；4xx 不重试 | [Google](https://cloud.google.com/storage/docs/retry-strategy) |
| 11 | 退避是指数加 jitter，且有次数上限与失败配额 | [AWS](https://docs.aws.amazon.com/sdkref/latest/guide/feature-retry-behavior.html) [gRFC A6](https://raw.githubusercontent.com/grpc/proposal/master/A6-client-retries.md) |
| 12 | 非幂等写要么带 idempotency key，要么不重试 | [Stripe](https://docs.stripe.com/api/idempotent_requests) [RFC 9110](https://www.rfc-editor.org/rfc/rfc9110.html#section-9.2.2) |
| 13 | 后台任务登记到应用自己维护的可等待集合，关停时 drain，不只是 `create_task` 就完事 | [uvicorn 源码](https://raw.githubusercontent.com/encode/uvicorn/master/uvicorn/server.py) [Celery warm shutdown](https://docs.celeryq.dev/en/stable/userguide/workers.html) |
| 14 | 关停超时 ≥ 最长单步耗时，且小于编排层的强杀时间 | [k8s Pod 生命周期](https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/) |
| 15 | 长任务不在持有连接或事务的状态下等外部 IO | [PG `idle_in_transaction_session_timeout`](https://www.postgresql.org/docs/current/runtime-config-client.html) |

## 8. 我的推断

以下不是任何文档的原话，是从上文机制推出来的判断。

1. `asyncio.create_task` 起的长任务在 uvicorn 默认配置下既不会被等待也不会被取消。`server_state.tasks` 只有 protocol 能写，应用层没有登记入口，所以默认的关停路径对这类任务是「进程退出，任务消失」，中间没有日志也没有状态回收。要补救只有两条路：自己维护任务集合并挂到 lifespan 的 shutdown 上，或者把关停超时显式设成一个有限值，让 uvicorn 至少走到 `cancel` 那一支。
2. 两个长任务落在第 1.4 节的第二档，不需要工作流引擎。判断依据是 Temporal 那张替换表里的四行（重试、崩溃恢复、等待、补偿）。我们只有前两行的需求，而这两行用「表即队列 + 同事务写 + 常驻扫描」就能覆盖，第三第四行根本不存在。
3. 「部分失败」这个终态必须有产物行支撑，否则它退化成一个无法验证的断言。如果状态是 `partial`，那么 `count(产物) > 0` 且 `count(产物) < 期望` 应当永远成立，这可以写成一条断言而不是靠人工核对。
4. Kubernetes 默认 30 秒的 grace period 对任何包含一次 LLM 调用的关停路径都偏短。要么把 grace period 提到单次 LLM 调用的 p99 以上，要么让在途任务在收到终止信号时立刻把租约交还，让下一次扫描重新捡起来。
5. 在这个规模上，唯一值得加的「引擎特性」是 Temporal 的 Start-To-Close 语义，也就是把「执行超时」和「心跳超时」分成两个字段。两者合一（只有一个租约）会让长任务和卡死任务看起来一样。

## 9. 未找到官方说明的部分

| 事项 | 状态 |
| --- | --- |
| 「心跳间隔 = 租约/3」作为通用法则 | 只找到 Kafka 单个项目的官方 1/3 表述，没有跨项目的规范性来源 [未找到] |
| 某公司因「只在启动扫一次过期任务」导致事故的公开事后分析 | 检索未得到可引用的事后分析，正文只用机制性论证（Celery 与 k8s 的官方描述）[未找到] |
| 「完成标记必须与产物同事务」的规范原句 | 没有这句话的原文，只有 que 的 ACID 声明与 Debezium 的动机表述 [未找到] |
| Oban 内部使用 `SKIP LOCKED` 的官方说明 | README 未提，未读其查询源码 [未找到] |
| River 文档正文（Transactional enqueueing、Job retries 等页） | 页面导航可取，正文未能抓取，只记录功能存在 [未找到] |
| Step Functions、Durable Functions 的关停语义 | 未找到相关章节，两者把执行生命周期托管给平台 [未找到] |
| uvicorn 官方文档站 | 抓取时 TLS 握手失败，关停语义改用源码引用 [未找到] |

## 10. 来源清单

官方文档

- [FastAPI Background Tasks](https://fastapi.tiangolo.com/tutorial/background-tasks/)
- [PostgreSQL SELECT（含 SKIP LOCKED）](https://www.postgresql.org/docs/current/sql-select.html)
- [PostgreSQL NOTIFY](https://www.postgresql.org/docs/current/sql-notify.html)
- [PostgreSQL INSERT（ON CONFLICT）](https://www.postgresql.org/docs/current/sql-insert.html)
- [PostgreSQL 客户端连接默认值（idle_in_transaction_session_timeout）](https://www.postgresql.org/docs/current/runtime-config-client.html)
- [pgmq](https://github.com/pgmq/pgmq)
- [que](https://github.com/que-rb/que)
- [Oban](https://github.com/oban-bg/oban)
- [River Docs](https://riverqueue.com/docs) / [Transactional enqueueing](https://riverqueue.com/docs/transactional-enqueueing)
- [Temporal Understanding Temporal](https://docs.temporal.io/evaluate/understanding-temporal)
- [Temporal Why Temporal](https://docs.temporal.io/evaluate/why-temporal)
- [Temporal Detecting Activity failures](https://docs.temporal.io/encyclopedia/detecting-activity-failures)
- [Temporal Retry Policies](https://docs.temporal.io/encyclopedia/retry-policies)
- [AWS Step Functions 错误处理](https://docs.aws.amazon.com/step-functions/latest/dg/concepts-error-handling.html)
- [Azure Durable Functions 概览](https://learn.microsoft.com/en-us/azure/azure-functions/durable/durable-functions-overview)
- [Restate](https://docs.restate.dev/)
- [Kubernetes Controllers](https://kubernetes.io/docs/concepts/architecture/controller/)
- [Kubernetes Leases](https://kubernetes.io/docs/concepts/architecture/leases/)
- [Kubernetes Pod 生命周期](https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/)
- [client-go leaderelection](https://pkg.go.dev/k8s.io/client-go/tools/leaderelection)
- [AWS SDK 重试行为](https://docs.aws.amazon.com/sdkref/latest/guide/feature-retry-behavior.html)
- [Google Cloud 重试策略](https://cloud.google.com/storage/docs/retry-strategy)
- [gRPC Deadlines](https://grpc.io/docs/guides/deadlines/)
- [gRPC Retry](https://grpc.io/docs/guides/retry/)
- [Celery Workers（warm/cold shutdown）](https://docs.celeryq.dev/en/stable/userguide/workers.html)
- [Celery Redis transport（可见性超时）](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html)
- [Celery 配置](https://docs.celeryq.dev/en/stable/userguide/configuration.html)
- [Sidekiq Signals](https://github.com/sidekiq/sidekiq/wiki/Signals)
- [Stripe 幂等请求](https://docs.stripe.com/api/idempotent_requests)
- [Debezium Outbox Event Router](https://debezium.io/documentation/reference/stable/transformations/outbox-event-router.html)

源码与规范

- [uvicorn server.py](https://raw.githubusercontent.com/encode/uvicorn/master/uvicorn/server.py) / [main.py](https://raw.githubusercontent.com/encode/uvicorn/master/uvicorn/main.py) / [h11_impl.py](https://raw.githubusercontent.com/encode/uvicorn/master/uvicorn/protocols/http/h11_impl.py)
- [Starlette background.py](https://raw.githubusercontent.com/encode/starlette/master/starlette/background.py) / [responses.py](https://raw.githubusercontent.com/encode/starlette/master/starlette/responses.py)
- [pgmq.sql](https://raw.githubusercontent.com/pgmq/pgmq/main/pgmq-extension/sql/pgmq.sql)
- [Kafka CommonClientConfigs.java](https://raw.githubusercontent.com/apache/kafka/trunk/clients/src/main/java/org/apache/kafka/clients/CommonClientConfigs.java)
- [kubelet 配置默认值 defaults.go](https://raw.githubusercontent.com/kubernetes/kubernetes/master/pkg/kubelet/apis/config/v1beta1/defaults.go)
- [client-go leaderelection.go](https://raw.githubusercontent.com/kubernetes/client-go/master/tools/leaderelection/leaderelection.go)
- [gRPC A6 client retries 提案](https://raw.githubusercontent.com/grpc/proposal/master/A6-client-retries.md)
- [RFC 9110 §9.2.2 幂等方法](https://www.rfc-editor.org/rfc/rfc9110.html#section-9.2.2)

第三方

- [Martin Kleppmann, How to do distributed locking](https://martin.kleppmann.com/2016/02/08/how-to-do-distributed-locking.html)
- [microservices.io, Pattern: Transactional outbox](https://microservices.io/patterns/data/transactional-outbox.html)
