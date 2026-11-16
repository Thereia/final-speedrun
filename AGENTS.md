# final-speedrun

## 推荐方案时：只给主流、经过大众验证的选项

- 当用户问"有没有 X 工具 / 插件 / App / 方案"时，**默认给普及开来、有大众验证的东西**
- **不要**把 GitHub 小仓库、个人 skill、犄角旮旯的开源项目当作主推答案。这类小众仓库的 star 数、维护状态、是否有人真的在用都无法验证，用户拿到手大概率踩坑。

## 提问与执行：只回答，不猜意图

- 当用户提问时，只回答当前问题本身，而不要直接猜测意图并执行操作，只在用户要求执行时才执行操作。

## 多代理协作：同一任务复用同一个子代理

- 子代理是有上下文的会话，不是一次性调用。
- 任务内的追加、修正、追问都发回原来那个继续，不要另开。
- 只有需要独立视角时（对抗审查、交叉验证）才另起一个。

## Skill 使用约定

skill 目录只是清单，不会自动加载。下面这些时机主动调用 skill 工具；规则只放一处，另一处放指针。

### 交付时

你说「做完了 / 改好了 / 可以了」→ `prove-it`

### 新功能 / 修 bug 开工

你说「帮我写 / 实现 / 新增 / 加一个功能 / 修个 bug」→ `tdd`

### 前端去 AI 味

你说「去 AI 味 / 界面像 AI 做的 / 前端不好看 / 一眼 AI 生成」→ `de-slop`

### 方案压力测试

你说「这个方案怎么样 / 有没有坑 / 压力测试 / 挑刺」→ `grilling`

### 代码复核

你说「审一下 / review 一下 / 复核这批改动」→ `code-review`

### 写给 Agent 的文档

写或改 skill、AGENTS.md 时 → `writing-for-agents`

### 用户点名

用户点名任意 skill 时 → 优先加载它，按它的流程走

## graphify（代码知识图谱）

查代码结构时先跑图谱，再 grep / 读源文件：

```bash
graphify query "<问题>" --budget 400   # 检索相关子图
graphify explain "符号名"               # 某符号的全部连接 + 行号
graphify path "A" "B"                  # 两符号间最短调用路径
graphify god-nodes --top 10            # 连接最多的符号（改动影响面）
```

代码改过之后、或结果明显过时时，先重建再查（纯 AST，不调 LLM，免费）：

```bash
graphify extract . --code-only && graphify cluster-only . --no-label
```

图数据在 `graphify-out/graph.json`，`graphify-out/GRAPH_REPORT.md` 用于整体架构浏览。
文档/图片的语义抽取需要 LLM 后端 Key（当前环境只有智谱 key，graphify 不支持），因此不要尝试建语义图。
