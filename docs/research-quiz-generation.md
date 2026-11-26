# 同类产品怎么做「根据资料自动出题」· 调研

> 状态：**一手来源调研**，2026-11-26。用于验证我们「勾选资料 → 取样 → 提知识点 → 一题一知识点 → 难度校验 → 异步生成」这套机制是不是主流。
> 方法：只采信官方帮助文档、官方 blog/产品公告、官方产品页、开源仓库代码与文档。每条结论后给链接并标 `[官方]` / `[开源]` / `[第三方]`。查不到的写「未公开」，推断全部集中在 §9，不与事实混写。
> 采集方式：直连官方域名（Google 帮助中心、Zendesk/Freshdesk 帮助中心 API、Blogger feed、GitHub raw）。两家帮助中心（Quizizz、国内产品）抓不到正文，已在 §11 记录，不是「查了没有」而是「取不到」。

---

## 0. 结论速览

| 对象 | 输入 | 有没有「先提知识点」 | 覆盖策略 | 逐题溯源 | 难度 / 去重 |
|---|---|---|---|---|---|
| Gemini Notebook（原 NotebookLM） | 笔记本 sources（可整本或选中子集）+ 可选 prompt（能写 outline） | 未公开（大纲由用户写在 prompt 里） | 未公开；只有 fewer/standard/more 题量档 | 未公开（quiz 帮助页无引用说明；只有 chat 有引用） | 难度 easy/medium/hard 有；去重未公开 |
| Quizlet Practice Tests | 粘贴笔记 / 上传文件 / 卡组 | 未公开（只有 Study Guide 明确先出 outline） | 未公开（只给题量选择） | 未公开 | 难度无档位；去重未公开 |
| Quizlet Study Guides | 上传或粘贴资料 | **有**：outline + flashcard set | 未公开 | 未公开 | 未公开 |
| Kahoot! AI | 主题 / PDF（≈154 页、300k 字符，可选页）/ URL / Wikipedia / Slides / DfE 教材 | 无 | 无（题数由「Kahoot length」定） | 无 | 难度 Beginner/Intermediate/Advanced 有；去重无说明 |
| Quizizz / Wayground | 未公开（帮助中心取不到正文） | 未公开 | 未公开 | 未公开 | 未公开 |
| Google Forms + Gemini | prompt，可引用 Drive 文件（Docs/Slides/PDF）作来源 | 无 | 无 | 无 | 无难度档；去重无说明 |
| Microsoft Forms Copilot | 仅 prompt（官方明说不联网、只用训练数据） | 无 | 无 | 无 | 无 |
| Khanmigo | 学生：无输入（课程图谱）；教师：主题 | 无 | 学生侧**绑知识图谱**（Mastery Challenge 固定 6 题覆盖 3 技能） | 无 | 难度由掌握度等级驱动；去重无说明 |
| 夸克/豆包/通义/作业帮/猿辅导 | — | — | — | — | — 机制全部**未公开** |
| OpenTest（开源） | 课程资料文件夹（PDF/MD/txt） | **有**：topic + KeyConcept 清单（heading/TOC 提取，老师可改） | **有**：一个 KeyConcept 一次检索一次出题；教材先切章 | **有**：每题的 evidence chunks + 页码锚点写进 GenerationSession | 难度**由语料信号合成 + 本语料分位数标定**；人审 |
| RAG-Quiz-Generator（开源） | PDF | 无（按难度 seed query 抽样） | 难度配比 33/33/33 | 未做（有 chunk 透明度文件） | 难度按 few-shot 强制；去重 = MD5 + 语义余弦 0.85 |

**一句话**：我们「先提知识点再一题一知识点」这条路，在商业产品里**没有一家公开承认这么做**，唯一同构的实现是开源项目 OpenTest；主流商业产品的做法是**「整份资料 → 一次批量出题 → 人工勾选/编辑」**，覆盖面靠用户自己调 prompt 和题量。

---

## 1. Gemini Notebook（原 NotebookLM）

### 1.1 名称现状

- `support.google.com/notebooklm` 现在 **301 跳转到 `support.google.com/gemininotebook`**，帮助中心标题全部是「Gemini Notebook Help」——实测跳转是第一手证据。`[官方]` <https://support.google.com/gemininotebook/>
- 官方产品页 FAQ：「NotebookLM is now Gemini Notebook as of July 2026. It is the same product…」`[官方]` <https://notebook.google/>

### 1.2 上线与能力时间线

| 时间 | 事件 | 来源 |
|---|---|---|
| 2025-09-11 | Flashcards 与 Quizzes 上线，「grounded only in your source materials」 | `[官方]` <https://workspaceupdates.googleblog.com/2025/09/flashcards-quizzes-reports-notebook-lm-google-education.html> |
| 2026-09-18 | 题型扩到 short answer / multiple choice / fill in the blank；可**增删编辑题目**；Reports 下有 interactive learning overviews | `[官方]` <https://workspaceupdates.googleblog.com/2026/09/new-back-to-school-features-and-learning-tools-available-in-Gemini-Notebook.html> |
| 2026-11-24 | Flashcards 增强：**自动从上传资料取图**、秒表、移动端提醒 | `[官方]` <https://workspaceupdates.googleblog.com/2026/11/new-study-enhancements-for-flashcards-in-Gemini-Notebook.html> |

### 1.3 五个问题逐条

1. **输入**：notebook sources（可整本，也可只用选中子集——「Sources: Always used in either the entire set or **the subset you select**」`[官方]` <https://support.google.com/gemininotebook/answer/16269187>），外加可选 prompt：「Input a prompt to describe the flashcards or quizzes you want to create. You can add a **high-level outline**…」`[官方]` <https://support.google.com/gemininotebook/answer/16958963>
2. **中间步骤**：**未公开**。官方没有「先提知识点清单」这一步；它能接受用户自己写的大纲——**大纲是人给的，不是系统提的**。
3. **覆盖策略**：**未公开**。只公开题量三档「fewer / standard / more」。
4. **可追溯性**：**未公开**。Quiz 帮助页没提来源角标、页码或原文引用；引用承诺只针对 chat。
5. **难度与去重**：难度 easy/medium/hard `[官方]`；**去重未公开**。

### 1.4 两个工程细节

- **后台生成**：「Your study aids will be generated in the background, so you can continue working in your notebook.」——和我们异步套卡同一思路。`[官方]`
- **人工可介入**：生成后可加/改题（2026-09 起）；质量门在**生成后的人工编辑**，不是生成前的自动校验。

---

## 2. Quizlet

### 2.1 Magic Notes 的现状

- Zendesk 搜索 API 检索 `"Magic Notes"` **命中 0 条**；`Q-Chat` 也已无条目，取而代之是 **Ask Quizlet** / Audio Notes / Practice Tests / Study Guides。`[官方]` <https://help.quizlet.com/api/v2/help_center/articles/search.json?query=%22Magic+Notes%22>
- 结论：**Magic Notes 作为产品名已不在官方文档里**；现在入口叫 **Generate**。

### 2.2 Practice Tests

`[官方]` <https://help.quizlet.com/hc/en-us/articles/25946589648013-Studying-with-Practice-Tests>

- 输入：**粘贴笔记 / 上传文件 / 选卡组**；粘贴至少 300 字符。
- 可控项：**题量、题型（multiple-choice / written）、时限**。
- 范围限制：**仅 sciences and humanities**（学科白名单）。
- 中间步骤 / 覆盖策略 / 溯源 / 去重：**均未公开**。

### 2.3 Study Guides（唯一明确「先出大纲」的官方证据）

「Upload or paste your course materials to generate a study guide equipped with **an outline**, flashcard set, and more」`[官方]` <https://help.quizlet.com/hc/en-us/articles/18312306436365-Studying-with-Study-Guides>

- 这就是「先提炼知识点」在商业侧的对应物，但**它把 outline 当交付物给用户看**，不是内部中间步。

### 2.4 难度与自适应

Learn 模式：「Answer questions that get **progressively harder**… personalized study sequence based on your familiarity」`[官方]` <https://help.quizlet.com/hc/en-us/articles/360030841732-Studying-on-Quizlet>
—— 难度是**运行时按表现调**，不是生成时打标。这和我们「生成时按难度出题」是两条路线。

### 2.5 文件上传边界

Ask Quizlet：一次最多 3 个文件，`.pptx/.docx/.pdf/.png/.jpg/.jpeg`，移动端 ≤25MB；可「generate quizzes」`[官方]` <https://help.quizlet.com/hc/en-us/articles/42790350723725-Studying-with-Ask-Quizlet>

---

## 3. Kahoot! 与 Quizizz

### 3.1 Kahoot!

来源 `[官方]` <https://support.kahoot.com/hc/en-us/articles/40803785990675-How-to-generate-a-kahoot-with-AI>、<https://support.kahoot.com/hc/en-us/articles/40988856361747-How-to-generate-Kahoot-questions-with-AI>

1. **输入**：Topic / **PDF（≈154 页、约 300k 字符，可选页）** / URL / Wikipedia / Slides / DfE 教材；PDF 支持「Extract questions」直接抽取已有题（仅 Quiz 题型）。模型写的是 GPT-4。
2. **中间步骤**：无。
3. **覆盖策略**：无说明，只有「Kahoot length」。
4. **可追溯性**：无。
5. **难度与去重**：Skill level（Beginner/Intermediate/Advanced）+ tone；**去重未公开**。生成后流程是「列出建议题 → 默认全选 → 取消不要的 → Add」，**人工筛选入库**，并免责要求作者复核准确性。

### 3.2 Quizizz / Wayground —— 未公开（取不到）

- 已改名 **Wayground**（官方站标题即「Wayground (formerly Quizizz)」）`[官方]` <https://wayground.com/>
- 但帮助中心是 Freshdesk SPA：所有路径返回同一个 74KB 空壳；Zendesk 风格 API 返回 **406**；`/en/ai` 等路径落到兜底页。`[官方，但正文取不到]`

---

## 4. Google Forms + Gemini / Microsoft Forms Copilot

### 4.1 Google Forms（2026-07 上线）

`[官方]` <https://workspaceupdates.googleblog.com/2026/07/use-gemini-in-google-forms-to-quickly-create-a-new-quiz.html>、<https://support.google.com/docs/answer/16346789>

1. **输入**：一句 prompt；**prompt 里可引用 Drive 文件当来源**——「Your prompt can reference Google Drive files like Docs, Slides or PDFs」；实验版还可勾选 Drive/Chat/网页/Gmail 作上下文。
2. **中间步骤**：无。
3. **覆盖策略**：无。
4. **可追溯性**：无。
5. **难度与去重**：无难度档；去重无说明。会自动标正确答案并给分、题型可混排。

### 4.2 Microsoft Forms Copilot（反面参照）

`[官方]` <https://support.microsoft.com/en-us/forms/frequently-asked-questions-about-copilot-in-forms>

- 输入：**只有 prompt**。「Copilot **does not search online**… only uses the data it's been trained on」——**它不读你的资料**。
- 另一条独立路径是 **Quick Import**：把已有 Word/PDF 题**转换**进 Forms，给出三类复核提示（Missing content / Uncertain conversion / Unsupported type）——解析存量题，不是生成新题。

---

## 5. Khanmigo

两条互不相通的线：

1. **学生侧练习 = 绑课程知识图谱** `[官方]` <https://support.khanacademy.org/hc/en-us/articles/360037127892-What-are-Mastery-Challenges-in-course-mastery>
   - Mastery Challenge：**固定 6 题、覆盖 3 个 skill、每 skill 2 题**；按「距上次复习时间 + 掌握度」个性化；两题全对升一级、全错降一级；每 12 小时一次。
   - 也就是说：**练习不是生成的，是从知识图谱按掌握度和遗忘时间挑的。**
2. **教师侧 = 自由生成** `[官方]` <https://support.khanacademy.org/hc/en-us/articles/14799047733645-What-teacher-tools-are-available-on-Khanmigo>
   - 「Multiple Choice Assessment: create multiple-choice assessments on a variety of topics」——**不接地任何上传文档**。

---

## 6. 国内产品：夸克 / 豆包 / 通义 / 作业帮 / 猿辅导

**机制全部未公开。** 公开材料只有能力级/营销级描述。实际核到的（`[官方]`）：

| 产品 | 官方页面能看到什么 | 机制 |
|---|---|---|
| 夸克 <https://www.quark.cn/> | OCR、文件扫描、转 Office、证件照等工具能力 | 未公开 |
| 作业帮 <https://www.zuoyebang.com/> | 品牌/课程页 | 未公开 |
| 猿辅导 <https://www.yuanfudao.com/> | 产品矩阵，提「智能练习」一词 | 未公开 |
| 豆包 <https://www.doubao.com/> | 纯前端应用壳，`/help` 无正文 | 未公开 |
| 通义 <https://tongyi.aliyun.com/> | 活动页，`/help` 404 | 未公开 |

---

## 7. 开源实现

### 7.1 OpenTest（与我们机制同构，且多两层）

仓库 `[开源]` <https://github.com/felipepov/opentest>，架构 <https://github.com/felipepov/opentest/blob/main/docs/ARCHITECTURE.md>

```
init:     discover → prepare → infer(role+topic+gates) → review → index
generate: retrieve(向量+gate+scope) → stem → answer(接地) → distractor → merge
```

- **中间步骤（有，核心）**：每个 topic 下的 **KeyConcept 清单**——「a heading string (or TOC bullet text) representing a prominent standalone section…」，存 `TopicRecord.key_concepts`，老师可整份替换，`MAX_KEY_CONCEPTS` 封顶。
- **覆盖策略（有）**：**每个 KeyConcept 单独检索、单独出题**；再用 doc role 的 generation gate + scope filter 排除「考核说明」这类文档当证据。
- **可追溯（有）**：`GenerationSession` 逐题记 stems/answer/explanation/**cited evidence chunks**/review 状态/难度因子。
- **难度（明确反对 LLM 自评）**：由 7 个可观测语料信号合成（证据整合数、概念负荷、否定/例外、Bloom 动词、概念稀有度、干扰项相似度、解释长度），再用**本语料 33/66 分位**切档；理由是 LLM 自评不可靠（引 arXiv:2512.18880），且自述「the generator labelled almost every question 'easy'」。
- **质量门**：两处人工接缝（文档角色确认、逐题 accept/reject/edit）。

### 7.2 RAG-Quiz-Generator（批量 + 去重）

`[开源]` <https://github.com/manMp07/RAG-Quiz-Generator>

- 流程：PDF → 900 词/50 重叠分块 → MiniLM → FAISS → seed query → Llama 3.3 70B + 难度专属 few-shot → 去重校验 → 人工改。
- **难度**：按配比 33/33/33，并按难度换 seed query（Easy「key facts」、Hard「numerical data」）+ few-shot 强制。
- **去重（值得抄）**：MD5 指纹防完全相同；题干 embedding 余弦 > **0.85** 丢弃。

### 7.3 Open Notebook

`[开源]` <https://github.com/lfnovo/open-notebook>（★42k）：README 明确「Right now the focus is on… before adding new product surfaces」——**quiz 不在其列**。

---

## 8. 横向对照

1. **商业产品的质量门在「生成之后的人工筛选」**：Kahoot（建议题默认全选→取消→Add）、Gemini Notebook（可增删改题）、Microsoft Quick Import（低置信度标记 + 人工 Resolve）、OpenTest（逐题 accept/reject/edit）。我们目前是「生成 → 自动难度校验 → 直接进卡」，**没有逐题人审**。
2. **「先提知识点」在商业侧只有 Quizlet Study Guide 以「outline 交付物」形式出现**，开源侧只有 OpenTest 以内部 KeyConcept 形式出现。我们的做法属于 OpenTest 那一支，**不算歪路，但不是商业主流**。
3. **凡是认真做了难度的产品都不让 LLM 自评**：Kahoot = 档位参数；Quizlet = 运行时按表现递进；Khan = 掌握度等级；OpenTest = 语料信号 + 分位标定；RAG-Quiz-Generator = few-shot 强制 + 难度专属检索词。

---

## 9. 推断（非事实）

1. Gemini Notebook 很可能有内部覆盖逻辑，但零公开说明。
2. Quiz 大概率不做逐题溯源（chat 侧引用写得很细，quiz 页一句没有）。仍是推断。
3. **「一题一知识点」真正稀缺的不是这个思路，而是「知识点从哪来」**：OpenTest 用 heading/TOC，Quizlet 用 outline，本质都是**文档结构**；我们用「抽样片段 + LLM 提炼」，检索的是语义而不是结构——这可能是覆盖不稳的根因。
4. 异步生成不是差异化点（Gemini Notebook 原文就有 background generation）。

---

## 10. 对我们设计的启示

### 10.1 该抄（按收益排序）

**① 知识点从「文档结构」来，不是从「抽样片段」来。**
我们的 `quiz-gen-from-materials.md` §3.1 按页码等分抽 5 个 chunk 再让模型「提炼」，只保证位置均匀、不保证概念均匀；抽到的页若是过渡页/例题页，知识点就退化，`chapter` 只能「未标注」。
改成：解析 TOC/heading 层级 → 小节清单即知识点候选 → 抽样降级为「在小节内选证据片段」。

**② 难度改成可标定的客观度量。**
我们现在的「难度校验」是让模型自己按 easy/medium/hard 出题、再让另一个模型判——OpenTest 的论证很硬（自家标定几乎全标 easy）。最小可抄版本：人工标 30–50 道本课程题做锚，用「证据整合数 / 概念 IDF 稀有度 / 否定例外词 / Bloom 动词 / 干扰项相似度」合成分数，按本语料 33/66 分位切档。标定不出来，就先**别声称有难度校验**，降级为「难度标注」。

**③ 加「逐题人审 + 跨批语义去重」两道闸。**
- 人审：最便宜的形态是套卡详情页每题一个「不要这题」，删掉的不进统计。
- 去重：MD5 指纹 + 题干 embedding 余弦 > 0.85 丢弃，比对范围从「本批」扩到「该 notebook 近 N 套」——现在只防同批，用户连点两次出题很可能拿到近义题。

### 10.2 我们已经在做、且被证明是主流的

| 我们的做法 | 证据 |
|---|---|
| 后台异步生成 + 灰卡 | Gemini Notebook「generated in the background」 |
| 只选题中的资料（`file_ids`） | Gemini Notebook「the subset you select」；Google Forms 可选 Drive 文件 |
| 题量档位 | Gemini Notebook fewer/standard/more；Kahoot length |
| 难度三档 | Gemini Notebook 三档；Kahoot Skill level |
| 喂「已生成题干」防重复（方向对） | RAG-Quiz-Generator 两层去重（我们缺跨批与语义层） |
| 出处数据照存、界面不显示角标 | Gemini Notebook quiz 也不给角标；OpenTest 把溯源写审计记录 |
| 不做课件+试卷混选 | Kahoot 把「生成新题」与「抽已有题」做成两个动作 |

### 10.3 证明我们做错了（三条）

**① 「按页码分层抽样」被当成了覆盖策略，它不是。**
位置均匀 ≠ 概念均匀：一段 3 页讲 1 个概念、另一段 3 页讲 4 个概念，抽样后两段权重相同。挤不挤取决于那 5 个 chunk 恰好落在哪。

**② 「让模型自己按难度出题」是已被公开证否的路。**
我们把 `difficulty` 直接写进出题 prompt 并以此做「难度校验」，等于用被证否的信号做质量门。

**③ 我们把「自动校验」当质量门，行业把「人审」当质量门。**
我们端到端唯一的质量门是「模型按难度出 + JSON 能解析」，没有一处让人看一眼。

---

## 11. 查证方法与缺口

**做过的**：Google 帮助中心 30 篇逐篇取标题、精读 quiz/flashcards 与 FAQ；Workspace Updates Blogger feed（按 `q=` 检索 4 篇）；Docs Editors 16346789；Quizlet/Kahoot/Khan 三家 Zendesk `articles/search.json` + `articles/{id}.json`；Microsoft forms 3 篇；GitHub Search API + 4 个仓库的 README/ARCHITECTURE/CONTEXT。

**取不到的（不是「没有」）**：

| 缺口 | 原因 |
|---|---|
| Quizizz/Wayground 帮助中心 | Freshdesk SPA，全路径同一空壳；Zendesk API 406 |
| 国内五家机制 | 只有营销页；帮助中心无正文或 404 |
| NotebookLM quiz 是否逐题溯源 | 官方确实没写 |
| 通用搜索引擎 | 本机 Bing 结果与 query 无关；DDG/Startpage/Brave/Ecosia 分别 202/空/429/403 —— 本报告**没有一条结论来自搜索引擎** |

**建议补的**：Quizizz 需带真实 UA + cookie 的服务端渲染抓取，或人工截图。
