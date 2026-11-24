# final-speedrun

## 进度与待办先读 docs/ROADMAP.md

`docs/ROADMAP.md` 是本项目**唯一的待办台账**：已完成 / 进行中 / 押后（含押后理由）/ 未排期 / 已知债务 / 决策记录。

接手任何工作前先读它，不要凭记忆推断进度。**押后的事项不要当成遗漏重复决定一次**——那里写清了为什么押后。

完成工作或改变优先级后，同步更新该文件。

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

图数据在本地 `graphify-out/`（**不入库**，随代码变动会过时）：查之前先按上面的命令重建，
`GRAPH_REPORT.md` 只用于整体架构浏览，不要当成当前事实。
文档/图片的语义抽取需要 LLM 后端 Key（当前环境只有智谱 key，graphify 不支持），因此不要尝试建语义图。
