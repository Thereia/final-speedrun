# final-speedrun

## 进度与待办先读 docs/ROADMAP.md

`docs/ROADMAP.md` 是本项目**唯一的待办台账**：当前路线 / 已完成 / 押后（含押后理由）/ 已知债务。

接手任何工作前先读它，不要凭记忆推断进度。**押后的事项不要当成遗漏重复决定一次**——那里写清了为什么押后。

完成工作或改变优先级后，同步更新该文件。

## 交差前必须跑验证（prove-it）

说「做完了」之前，下面三条至少跑过对应的那些，并在回复里贴命令与结果：

```bash
cd backend && .venv/Scripts/python.exe -m pytest -q                 # 默认套件
cd backend && .venv/Scripts/python.exe -m pytest -q -m integration  # 碰库的用例
cd frontend && pnpm test && pnpm exec vue-tsc --noEmit              # 单测 + 类型
```

**改了用户看得见的界面**，还要跑真浏览器用例并留下截图：

```bash
cd frontend && BASE_URL=http://localhost:5173 node e2e/quiz-history-verify.mjs
# 截图输出到 frontend/e2e/shots/quiz-history/
```

| 规则 | 由什么拦住 |
|---|---|
| 交差前跑通测试、贴结果 | `pytest` + `pnpm test`（命令见上） |
| 界面改动要在真浏览器里过一遍 | `frontend/e2e/quiz-history-verify.mjs` + 截图 |
| 前端依赖要用 pnpm 装 | 仓库只有 `pnpm-lock.yaml`；用 npm 装会写出 package-lock 并解析失败 |

**踩过的坑（别再犯）**：

- `vue-router` 必须 `^4.5`（4.0.0 无 `exports` 字段，Vite 下整站白屏，报 `exports is not defined`）。
- Playwright 的 `page.route` 若用 glob `**/api/**`，会连 Vite 的 `/src/api/*.ts` 模块一起拦掉，页面白屏；用 `(url) => url.pathname.startsWith('/api/')` 这种谓词。
- 本机没有 Chrome，浏览器用例用 Playwright 自带 chromium（`chromium.launch()`，不要 `channel: 'chrome'`）。
- 服务单例在测试里必须换成测试 `session_factory`（见 `tests/notebook_test_utils.py` 的 `make_client`），否则连全局引擎那条连接绑在别的 event loop 上，报 `Event loop is closed`。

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

## 长期记忆约定（OpenViking）

- **唯一「当前」记忆**：`viking://user/default/memories/entities/项目/final-speedrun.md`。可变状态只写这里，用 `write` 覆盖同一个 URI，不要用 `remember` 抽取生成新的状态文件。
- **历史事件只留指针**：第一行写 `状态：历史`，正文只写「已被 <当前 URI> 取代」，不写测试数字、不写下一步计划。
- **仓库是事实源**：`docs/STATUS.md` 与 `docs/ROADMAP.md` 优先于记忆；记忆与仓库冲突时以仓库为准，并当轮修正记忆。
- **路线变化的顺序**：先改 `docs/ROADMAP.md`（决策与候选），再更新当前记忆，最后把旧记忆降级或 `forget` 删除。
- **会话开始**：先读 `docs/STATUS.md` / `docs/ROADMAP.md`；记忆只用来补上下文，不当作进度证据。
