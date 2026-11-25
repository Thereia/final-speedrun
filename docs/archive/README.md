# 历史材料（只读）

这里的文件都**不再维护**，只作为证据与决策溯源保留。当前状态永远看
[../STATUS.md](../STATUS.md)，产品口径看 [../PRODUCT.md](../PRODUCT.md)。

## 内容

| 文件 | 是什么 |
|---|---|
| `agent-audit.md` | 改造前 Phase 0 取证：6 用例 3 通过 / 2 部分 / 1 不通过 |
| `agent-audit-rerun.md` | 改造后同一批用例复跑：6/6 通过 |
| `agent-design-review.md` | 对 A/B/C 三套方案的对抗评审 |
| `agent-plan-v1.md` | ADR-002 的 D1–D13 分片排期与裁定 |
| `e2e-baseline.md` | 真实链路基线：写入语义可靠、证据链断裂 |
| `research-agent-workflows.md` | 调研：agent 工作流形态（ADR-002 的依据之一） |
| `research-learning-products.md` | 调研：学习类产品（产品定位的依据之一） |
| `research-hermes-memory.md` | 调研：Hermes 记忆方案（偏好学习为什么暂停） |
| `review-fresh-user.md` | 陌生用户走查（2026-11-17），三条信任崩塌的原始记录 |
| `roadmap-history.md` | ROADMAP 的历史批次与押后理由 |
| `verification-notebooks.md` | 手工验证：笔记本与文件（T5） |
| `verification-streaming.md` | 手工验证：流式与取消（T6） |
| `verification-data/` | 上述验证的原始 JSON / 帧记录，**成果举证用这一份** |

## 2026-11-25 瘦身删掉的东西

以下内容已过期或与新文档冲突，从仓库删除（历史仍在 git 里）：

- `design-web-frontend.md` —— 卡片墙时代的旧设计，与当时的界面规格冲突，留着会误导
- `handoff-2026-11-23.md` —— 被 STATUS + PRODUCT 取代
- `ui-spec.md` —— 界面已实现并被 STATUS/原型取代，留着会与实现漂移
- `prototype/app-*.png` —— 旧三栏截图，验收截图在 `prototype/after/`
- `python-async-demo.py` —— 一次性讲课 demo
- `review-tester-2.md` / `review-user-2.md` —— 截图从未入库、链接全断，结论已被 `review-fresh-user.md` 覆盖
- `research-retrieval-frameworks.md` / `research-retrieval-oss.md` —— 结论是「不采用」，之后不再回看
- `shots/` —— 2.8 MB 验证截图；验证文档的结论不依赖图，原始数据在 `verification-data/`

## 约定

- 新文档不要再往这里写；历史只增不改。
- 引用这里的内容时，链接写成 `archive/<文件名>`。
