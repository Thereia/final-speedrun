# 选题调度：几个真实系统到底怎么做的 · 调研（机制层）

> 状态：**一手来源调研**，2026-11-29。
> 目的变了：不是「找依据撑我们的设计」，是**学习别人机制上怎么实现**——它持有什么状态、怎么算下一步、怎么在「覆盖」和「补弱」之间分名额。
> 采信规则：只采信官方文档、官方代码、论文原文、产品方工程博客。**没有公开公式的写「未公开」，不用二手博客补**。每条给 URL。
> 单位说明：CAT 文献里的「内容领域（content area）/ 子组（subgroup）」对应我们的「节 / 知识点」，机制可直接类比，不等于同一件事。

---

## 0. 索引

| 系统 | 它持有什么状态 | 它怎么定下一次 | 它怎么分「覆盖 vs 补弱」 |
|---|---|---|---|
| 分层随机抽样 | 每层的大小 `N_h`、层内方差 `S_h`、总名额 `n` | 按分配公式把 `n` 拆成 `n_h`，层内**随机**抽 | 分配公式本身（成比例 / 最优 / 等量）就是分名额规则 |
| CAT + 内容平衡（WDM / MPI / Shadow） | 每个内容领域已出题数 `x_j`、目标上下限 `L_j/U_j`、权重 `w_j` | 每个候选题算一个偏差/优先级分数，取分数最好的 | 把「至少 1 题、最多 2 题」写成上下限约束，靠偏差或线性规划满足 |
| CAT + 曝光控制 | 每道题的历史曝光率 `P(A)`、曝光参数 `k_i` | 在最优题附近**随机**挑（randomesque），或按 `k_i` 拦（Sympson-Hetter） | 不处理覆盖，只处理「别老出同一道」 |
| FSRS | `(S, D)` 或 `(S_long, S_short, D)` + 上次复习时间 | 解遗忘曲线求「到期日」 | 不处理覆盖（每张卡各自独立排期） |
| Anki / SM-2 | `interval`、`ease_factor`、`lapses` | 按评分乘 `EF` 出新间隔，算出到期日 | 不处理覆盖 |
| Duolingo | 词级半衰期 `h`（HLR）；练习级「能力 + 难度」（Birdbrain） | HLR 预测召回率；Birdbrain 预测答对概率，交给 Session Generator 挑难度合适的话题 | 官方只公开到「按难度」，覆盖怎么保证**未公开** |
| ALEKS | 知识结构（可行知识状态的全集）+ 每个状态的似然 | 挑「约 50% 答对」的题来切状态集 | 不按名额分；「覆盖」由知识结构的前置关系保证 |

---

## 1. 分层随机抽样与配额分配（A2）

**它持有什么状态**

- 总体按某个辅助变量分成 `H` 层，第 `h` 层有 `N_h` 个单元；
- 第 `h` 层的层内方差（或标准差）`S_h`；
- 总样本量 `n`，要拆成 `n_1 + … + n_H = n`。

**定义**：先把总体切成互不重叠的层，再**在每层内部独立做随机抽样**，然后把各层样本合起来估计总体。它成立的前提是抽样框能分层、且层内抽样是概率抽样（每个单元有已知非零入样概率）。

**三种配额分配的公式**（`N_h` 层大小、`S_h` 层内标准差、`c_h` 单样本成本）：

| 分配法 | 公式 | 什么时候用 |
|---|---|---|
| 成比例分配 proportional | `n_h = n · N_h / N` | 层间方差差不多，只想要一个自加权的样本 |
| 最优分配 optimal（Neyman 分配） | `n_h ∝ N_h S_h / √c_h` | 层间方差差别大：方差大的层多给名额；`c_h` 全相等时 `n_h ∝ N_h S_h` |
| 等量分配 equal | `n_h = n / H` | 只关心层间**比较**、不关心总体估计时 |

**决策规则（伪代码）**

```
for h in 1..H:
    n_h = round(按上表算出的额度，并保证 n_h <= N_h)   # 层不够时缺口要重分配
    sample_h = random.sample(stratum[h], n_h)          # 层内随机，不是层内挑最优
return union(sample_h)
```

**关键一句**：「每层给一个名额上限、池空则顺延」在**统计学的分层抽样术语里没有对应物**。它是**带上下限的配额约束 + 缺口再分配**，属于下一节 CAT 的工程语言（`L_j / U_j` 约束 + `quota left`）。纯统计学只讨论「怎么把 n 按比例/方差/成本拆开」，不讨论「某一层不够怎么办」，因为概率抽样默认层足够大。

**来源**

- Neyman, J. 1934. *On the two different aspects of the representative method: the method of stratified sampling and the method of purposive selection.* JRSS 97(4): 558–625. 最优（Neyman）分配的原始出处。原文 PDF：<https://academic.oup.com/jrsssa/article-pdf/97/4/558/49706846/jrsssa_97_4_558.pdf>，DOI：<https://doi.org/10.1111/j.2397-2335.1934.tb04184.x>
- Cochran, W. G. *Sampling Techniques*（3rd ed., 1977, Wiley, ISBN 047116240X / 978-0-471-16240-7），第 5 章 Stratified Random Sampling（后续第 6 章 Further aspects of stratified sampling）给出上表三种分配的教科书形式：书目与全文入口 <https://archive.org/details/cochran-1977-sampling-techniques>
  注：本文件未逐字核对 Neyman 原文分了哪几节；最优（Neyman）分配的原始出处记在 Neyman 1934，成比例/最优/等量三种写法的选用条件记在 Cochran 第 5 章。

---

## 2. CAT 的内容平衡：把「覆盖」写成约束（B4 + 新增第 4 条）

这是**与我们问题最同构**的一支：一套卷子固定长度 `n`，同时要求「每个内容领域至少 `L_j` 题、最多 `U_j` 题」，且每道题还要适合考生当前水平。公开了数学形式的有三种（WDM / MPI / 影子测试），外加一种成文的分步做法（Kingsbury & Zara）。

**它持有什么状态**：`x_j`（第 `j` 个内容领域已出几题）、`L_j / U_j`（上下限）、`w_j`（该约束的权重）、`I_i(θ)`（题目 `i` 在能力 `θ` 处的信息量）、`g_ij ∈ {0,1}`（题 `i` 是否属于领域 `j`）。

### 2.1 加权偏差法 WDM（Stocking & Swanson 1993）

把「离目标多远」写成带上下限的偏差，取偏差加权和最小的题：

```
minimize   Σ_j w_j·dL_j + Σ_j w_j·dU_j + w_θ·d_θ
subject to Σ_i g_ij·x_i + dL_j - eL_j = L_j        j = 1..J     （欠下限/超下限的偏差）
           Σ_i g_ij·x_i + dU_j - eU_j = U_j        j = 1..J     （欠上限/超上限的偏差）
           Σ_i I_i(θ)·x_i + d_θ - e_θ = 信息量目标
           dL, dU, eL, eU, d_θ, e_θ >= 0 ;  x_i ∈ {0,1}
```

`dL_j`/`dU_j` 是**欠**下限/上限多少，`eL_j`/`eU_j` 是**超**多少。要「每节最多 2 题、每文件至少 1 题」这类规则，直接写成 `U_j = 2`、`L_k = 1`，权重按「哪条更硬」调。

### 2.2 最大优先指数 MPI（Cheng & Chang 2009）

两阶段：先满足下限（Phase 1），再满足上限（Phase 2）。每个候选题算一个优先级：

```
PI_i = I_i · Π_j ( w_j · f_j )^{ c_ij }
其中 c_ij = 1 表示约束 j 与题 i 相关
Phase 1（还没满足下限）: f_j = (L_j - x_j) / L_j
Phase 2（下限已满足）:   f_j = (U_j - x_j) / U_j
选 argmax PI_i
```

**这就是「配额 + 池空则顺延」的成文版本**：`f_j` 是「这个领域还欠多少比例」，欠得越多乘数越小、优先级越高；一旦某领域的 `x_j` 到了 `U_j`，`f_j = 0`，该领域的候选题优先级被乘成 0，实际上退出竞争（除非所有领域都用满）。区别只在它是**逐题贪心**，不是先一次性摊名额。

### 2.3 影子测试 Shadow CAT（van der Linden & Reese 1998；综述见 Diao & Ren 2018）

每一步都重新解一次**最优化（0-1 规划）**，攒出一整套「影子卷」：满足全部约束、包含已出过的题、在当前能力估计下信息量最大；然后只从影子卷里挑信息量最大的一题发出去。（1998 原文称 linear programming model；现在的实现用 MIP 求解器，见下。）

```
maximize  Σ_i I_i(θ̂)·x_i
subject to L_j <= Σ_i g_ij·x_i <= U_j     (内容上下限)
           Σ_i x_i = n                     (固定长度)
           x_i = 1  若题 i 已出过（强制包含）
           x_i ∈ {0,1}
求解 MIP（Gurobi / CPLEX / lp_solve），再 argmax I_i(θ̂) over 未出的 x_i = 1
```

**为什么值得抄这一条**：WDM/MPI 是启发式，可能把「后面的约束」走死（前面把某领域用满，后面就没得选）；影子测试每一步都看全局可行解，因此**不会出现「到第 8 题才发现某领域一题没出」**。代价是每出一题都要跑一次 MIP 求解器。

### 2.4 Kingsbury & Zara（1989）的三步法：最接近「每层先占一个、再补欠得最多的」

catR 的实现文档把 K-Z 的内容平衡写成三步，可直接照抄：

```
1. 还没有任何子组被覆盖 → 随机挑一个子组，取该子组内最优题
2. 还有子组一次都没出过 → 随机挑一个这样的子组，取该子组内最优题
3. 每个子组都至少出过 1 题 → 算各子组「实际比例 - 目标比例」，
   挑差得最多的子组（并列则随机挑一个），取该子组内最优题
```

目标用**比例**（`props`），不是绝对名额；比例不必和为 1，内部会归一化。注意：**层内选的是「最优题」，不是随机题**——层内随机是另一件事（randomesque，见 §3）。

**决策规则（一句话）**：先用「没覆盖的子组」把地板铺满，之后每一步都问「哪个子组的实际占比落后目标最多」，把下一个名额给它，名额分配和选题在同一步里完成。

**来源**

- Diao, Q. & Ren, H. 2018. *Constructing Shadow Tests in Variable-Length Adaptive Testing.* Applied Psychological Measurement 42(7): 538–552. 全文含 WDM/MPI/Shadow 三套公式与 27 条内容约束的实例：<https://pmc.ncbi.nlm.nih.gov/articles/PMC6140307/>
- Stocking, M. L. & Swanson, L. 1993. *A method for severely constrained item selection in adaptive testing.* Applied Psychological Measurement 17(3): 277–292（WDM 原始出处）：<https://doi.org/10.1177/014662169301700308>；同文的 ETS 研究报告版 RR-92-37：<https://www.ets.org/research/policy_research_reports/publications/report/1992/ihkz.html>
- Cheng, Y. & Chang, H.-H. 2009. *The maximum priority index method for severely constrained item selection in computerized adaptive testing.* British Journal of Mathematical and Statistical Psychology 62(2): 369–383（MPI 原始出处，摘要明确写它同时处理 content balancing 与 exposure control）：<https://pubmed.ncbi.nlm.nih.gov/18534047/>
- van der Linden, W. J. & Reese, L. M. 1998. *A model for optimal constrained adaptive testing.* Applied Psychological Measurement 22(3): 259–270（Shadow CAT 原始出处；摘要：「每一步先组一整卷，再取信息量最大的题」）：<https://doi.org/10.1177/01466216980223006>
- Kingsbury, G. G. & Zara, A. R. 1989. *Procedures for selecting items for computerized adaptive tests.* Applied Measurement in Education 2(4): 359–375（三步法原始出处，含 DOI）：<https://doi.org/10.1207/s15324818ame0204_6>
- 上述三步法的**可执行实现说明**（R 包 catR，`nextItem()` 的 `cbControl` / `cbGroup` 参数）：<https://raw.githubusercontent.com/cran/catR/master/man/nextItem.Rd>

---

## 3. CAT 的曝光控制：怎么防止同一道题反复出现（B5）

**它持有什么状态**：每道题被发出过的次数 / 比例 `P(A)`；需要时再加一个曝光参数 `k_i ∈ [0,1]`。

### 3.1 randomesque（Kingsbury & Zara 1989）

最省事的一种：**层内不选唯一的那个最优题，而是选出前 `k` 个最优题，从里面随机抽一个**。

```
candidates = sort(items, key=information(θ̂), desc=True)[:k]   # k 是实现参数
return random.choice(candidates)
```

catR 里就是 `nextItem(..., randomesque = k)`（文档示例用 3）：`k = 1` 退化成「纯取最优」。代价是测量精度略降，收益是**高信息量的题不会永远只发给同一批人**。

### 3.2 Sympson-Hetter（1985）：按曝光参数拦

对每道题预先估一个 `k_i`（由模拟迭代出来），实际出题时：

```
选中的题 i：
    draw u ~ Uniform(0,1)
    if u <= k_i: 发出 i
    else:        屏蔽 i，改选次优的题，重复本步
```

其控制的量是 `P(A) = P(A|S)·P(S)`（`S` = 被选中，`A` = 实际发出），目标是让**所有题的 `P(A)` 都低于阈值 `r`**。`k_i` 不是解析求出的，是跑 CAT 模拟反复迭代调出来的。

### 3.3 其他公开做法（同一问题的不同代价曲线）

| 做法 | 机制 | 出处 |
|---|---|---|
| a-stratified（Chang & Ying 1999） | 把题库**按区分度 `a` 升序分层**，测试分阶段，早期只从低 `a` 层取题、后期从高 `a` 层取；每层**等概率**被抽到 | <https://journals.sagepub.com/doi/10.1177/01466219922031338> |
| progressive / proportional（Barrada 等） | 把「随机」和「按信息量」按一个加速参数混合：测试开头几乎全随机，越到后面越按信息量 | <https://raw.githubusercontent.com/cran/catR/master/man/nextItem.Rd> |

注意 a-stratified 的「分层」是**按题目参数分层**，不是按学生掌握度分层——和我们的分层正交。

**决策规则（一句话）**：选题仍是「按信息量/优先级取最优」，曝光控制只改「最优」的定义——从「唯一的那个」变成「前 k 个里随机」或「按 `k_i` 概率放行」。

**来源**

- Kingsbury & Zara 1989（randomesque 原始出处）：<https://doi.org/10.1207/s15324818ame0204_6>；实现说明见 catR `nextItem` 文档：<https://raw.githubusercontent.com/cran/catR/master/man/nextItem.Rd>
- Sympson, J. B. & Hetter, R. D. 1985. *Controlling item-exposure rates in computerized adaptive testing.* Proceedings of the 27th annual meeting of the Military Testing Association, 973–977（原始出处是会议论文集，无公开 PDF）。机制与 `P(A)=P(A|S)·P(S)` 的成文推导见 ETS 研究报告 Stocking & Lewis 1993, *Controlling item exposure rates in a realistic adaptive testing paradigm* (RR-93-2)，书目条目：<http://mail.iacat.org/content/controlling-item-exposure-rates-realistic-adaptive-testing-paradigm-research-report-93-2>
- Chang, H.-H. & Ying, Z. 1999. *a-Stratified multistage computerized adaptive testing.* APM 23(3): 211–222：<https://journals.sagepub.com/doi/10.1177/01466219922031338>

---

## 4. FSRS：状态是 (S, D)，一切为了算出「到期日」

**它持有什么状态**

- `S`（stability，稳定度）：召回率从 100% 掉到 90% 所需的天数。FSRS-7 拆成 `S_long` / `S_short` 两个；
- `D`（difficulty，难度）：`D ∈ [1, 10]`；
- `R`（retrievability，可召回率）：**不是存的状态**，由 `S` 和「距上次复习多少天 `t`」现算；
- 外加参数向量 `w`（FSRS-6 共 21 个；FSRS-7 共 34 个）。

**更新公式（以 FSRS-4.5 写全，它是官方 wiki 里公式最完整的一版）**

```
# 遗忘曲线：S 的定义就是「R 掉到 0.9 所需天数」
R(t, S) = (1 + FACTOR * t / S) ** DECAY        # 4.5：DECAY = -0.5，FACTOR = 19/81
                                              # 保证 R(t=S) = 0.9
# 反解到期日：给定目标留存率 r（Anki 默认 0.9）
I(r, S) = (S / FACTOR) * ( r ** (1/DECAY) - 1 )

# 第一次复习的初始稳定度
S0(G) = w[G-1]                                # G=1 again … 4 easy

# 答对后（again 之外三档）：S 只增不减
S' = S * ( e^{w8} * (11 - D) * S^{-w9}
           * (e^{w10*(1-R)} - 1)
           * (G==2 ? w15 : 1)
           * (G==4 ? w16 : 1)
           + 1 )

# 答错后（again）：S 降到 min(S, S_fail)
S_fail = w11 * D^{-w12} * ((S+1)^{w13} - 1) * e^{w14*(1-R)}

# 难度（5.x 起的形式）：线性阻尼，越接近 10 改动越小；再向初始难度回归
ΔD  = -w6 * (G - 3)
D'  = D + ΔD * (10 - D) / 9
D'' = w7 * D0(4) + (1 - w7) * D'
```

**版本差异（照抄前必须选一版）**

| 版本 | 参数个数 | 关键改动 |
|---|---|---|
| FSRS-4.5 | 17 | 上面这一整套；遗忘曲线固定 `DECAY=-0.5` |
| FSRS-5 | 19 | 难度用 `D0(G) = w4 - e^{w5(G-1)} + 1`；均值回归目标改 `D0(4)` |
| FSRS-6 | 21 | 遗忘曲线的衰减变成**可训练参数** `w20`：`R = (1 + factor·t/S)^{-w20}`，`factor = 0.9^{-1/w20} - 1`；同日复习单独一条公式 `S' = S·e^{w17(G-3+w18)}·S^{-w19}`；其余同 4.5 |
| FSRS-7 | 34 | S 拆成 `S_long` / `S_short` 两个值（状态变成三个数），两条遗忘曲线再加权合成 `R`；同日复习正式建模；**到期日不能再解析求解，改成迭代** |

三条「记忆定律」写死在公式结构里：`D` 越大 `S` 增幅越小；`S` 越大增幅越小（会饱和）；`R` 越低增幅越大（越接近忘掉时复习收益越大）。

**参数怎么拟合（这才是 FSRS 的关键）**

```
输入：每张卡的复习日志（评分 1..4 + 间隔序列 + 复习时刻）
1. 把同一张卡的日志按时间排序，得到评分序列 r_history 和间隔序列 t_history
2. 用 DSR 模型把历史「展开」成每个时刻预测的 R
3. loss = 二元交叉熵：-[ y·log R + (1-y)·log(1-R) ]，y = 这次是否答对
4. 用 BPTT 对全部 w 求梯度（PyTorch 时间序列模型）
5. 可选：用随机最短路（SSP）在给定复习成本下求最优目标留存率
```

**决策规则**：每张卡独立算 `I(r, S)` 得到到期日；复习时用户按 `again/hard/good/easy` 打分，四档只改变 `S` 的增幅与 `D` 的平移；**没有跨卡的名额分配，也没有覆盖约束**——卡片之间不竞争。

**来源**

- 官方算法全文（含 FSRS-7/6/5/4.5/v4… 每版公式与默认参数）：<https://github.com/open-spaced-repetition/awesome-fsrs/wiki/The-Algorithm>
- 官方优化器机制（MLE + BPTT + SSP）：<https://raw.githubusercontent.com/wiki/open-spaced-repetition/awesome-fsrs/The-mechanism-of-optimization.md>
- 优化器代码与日志 schema：<https://github.com/open-spaced-repetition/fsrs-optimizer>
- 算法源头（DHP 模型，KDD 2022）：<https://www.maimemo.com/paper/>

---

## 5. Anki 的 SM-2 实现：状态只有三个数

先用 SuperMemo 的**原件**（SM-2，Wozniak 1990）当基准，再看 Anki 改了什么。

### 5.1 SuperMemo SM-2 原件

```
状态：EF（easiness factor，初值 2.5，下限 1.3）、当前重复次数 n
间隔：I(1) = 1 天, I(2) = 6 天,  n > 2 时 I(n) = I(n-1) * EF   （小数向上取整）
评分：q ∈ 0..5（5 完美 … 0 完全想不起来）
更新：EF' = EF + (0.1 - (5-q) * (0.08 + (5-q) * 0.02))      # q=4 时 EF 不变
      if EF' < 1.3: EF' = 1.3
失败：q < 3 → 该题从 I(1) 重新开始（EF 不变）
当天收尾：q < 4 的题当天重复，直到都 ≥ 4
```

### 5.2 Anki 的四档（`again / hard / good / easy`）分别改什么

Anki 的 SM-2 分支读起来比公式更清楚，四档的差别只有三处：`ease_factor` 的增量、间隔乘数、是否算 lapse。

```
常量：INITIAL_EASE_FACTOR = 2.5    MINIMUM_EASE_FACTOR = 1.3
      EASE_FACTOR_AGAIN_DELTA = -0.20
      EASE_FACTOR_HARD_DELTA  = -0.15
      EASE_FACTOR_EASY_DELTA  = +0.15
      # 以下是牌组配置项，默认值见 DEFAULT_DECK_CONFIG_INNER：
      hard_multiplier  默认 1.2     easy_multiplier 默认 1.3
      lapse_multiplier 默认 0.0     minimum_lapse_interval 默认 1 天
      learn_steps 默认 [1, 10] 分钟  relearn_steps 默认 [10] 分钟
      leech_threshold 默认 8        desired_retention 默认 0.9（FSRS 用）

current = max(scheduled_days, 1) ; days_late = elapsed_days - scheduled_days

again: lapses += 1 ; EF -= 0.20（下限 1.3）
       interval = max(1, current * lapse_multiplier)  → 进 relearning 步骤
hard : EF -= 0.15（下限 1.3）
       interval = max(scheduled_days + 1, current * hard_multiplier)
good : EF 不变
       interval = (current + days_late/2) * EF
easy : EF += 0.15
       interval = (current + days_late) * EF * easy_multiplier
另外：hard < good < easy 的间隔是**逐级下界**（good >= hard+1，easy >= good+1）
leech：lapses 达到阈值后按半阈值周期重复标记
```

三个值得注意的细节：

1. **`again` 在 Anki 里不是一个新间隔，而是「进 relearning 步骤」**——先 10 分钟再见，重新出来时才按 `lapse_multiplier` 算天。
2. **逾期（`days_late > 0`）会补偿进间隔**：`good` 用 `current + days_late/2`，`easy` 用 `current + days_late`。这是 Anki 相对 SM-2 的实质改动。
3. **`hard` 用乘数（1.2），不用 EF**；SM-2 原件没有「hard」这一档，六档评分被压成四档后必须重新定标。

**决策规则**：`due = last_review + interval`；每天到期队列就是「所有 `due <= today` 的卡」。卡与卡之间不竞争，也没有「今天必须覆盖哪几章」的约束——配额只出现在**每日新卡上限 / 每日复习上限**这两个全局闸门上。

**来源**

- SuperMemo SM-2 原件（Wozniak 1990，含 `EF'` 公式、间隔序列、q<3 重来）：<https://super-memory.com/english/ol/sm2.htm>
- Anki 的 SM-2 实现（间隔公式与四档分支的源码）：<https://raw.githubusercontent.com/ankitects/anki/main/rslib/src/scheduler/states/review.rs>
- Anki 的默认牌组配置（`easy_multiplier 1.3`、`hard_multiplier 1.2`、`lapse_multiplier 0.0`、`leech_threshold 8`、`desired_retention 0.9` 等默认值的定义处）：<https://raw.githubusercontent.com/ankitects/anki/main/rslib/src/deckconfig/mod.rs>
- Anki 现已默认 FSRS，SM-2 分支仍保留在源码中可读；手册入口：<https://docs.ankiweb.net/deck-options>

---

## 6. Duolingo：两套模型，一套管记忆、一套管难度

**这是被传得最乱的一条，先钉事实。**

### 6.1 半衰期回归 HLR（Settles & Meeder, ACL 2016）——词级记忆

**状态**：每个 (学生, 词) 对一个**半衰期** `h`，不存「掌握档位」。

```
# 预测召回率
p_recall = 2 ** (-t / h)          # t = 距上次练习多少天
# 半衰期由特征线性组合后取指数（这就是 "regression" 的含义）
h = 2 ** (Θ · x)                  # 截断到 [15 分钟, 274 天]
# 特征（官方发布代码里的实现）
x = [ sqrt(1 + 历史答对次数), sqrt(1 + 历史答错次数), 1(偏置), 词条 one-hot ]
# 损失
loss = (p_recall - ŷ)²  +  hlwt·(h - ĥ)²  +  l2wt·‖Θ‖²
       hlwt = 0.01, l2wt = 0.1
# 在线 SGD：每个样本一次更新，学习率按特征出现次数衰减
rate = (1/(1+p)) * lrate / sqrt(1 + count[feature])   # lrate = 0.001
```

其中 `ĥ` 是**由观测数据反推的目标半衰期**：`ĥ = -t / log2(p_recall)`。也就是说它同时回归两件事——「预测召回率」和「预测半衰期」，后者起正则作用。

**决策规则**：按 `p_recall` 排序 / 阈值化，决定**哪些词该练、什么时候练**（越接近忘记越该练）。官方发布的 `experiment.py` 里同时给出四个模型：`hlr`（本文方法，可训练）、`lr`（纯逻辑回归，可训练）、`leitner`（固定，拿 `right-wrong` 当难度）、`pimsleur`（固定，拿总复习次数当难度）。**发布代码里没有 Elo**。

### 6.2 Birdbrain——练习级难度

- 它估计**两个量**：学习者当前熟练度、练习的难度；两者合起来给出「这个学习者做对这道题的概率」。
- 用它做什么决策：**把「这道题对这个学习者是否难度合适」交给 Session Generator**，由后者从候选练习池里挑；官方还写明它「会自动跳过你已经掌握的话题」。
- 效果用 A/B 测（学习量与留存），不讲公式。
- **算法内部未公开**：官方博客、官方研究页都没给 Birdbrain 的公式。2016 论文里的 HLR 是**另一套**（词级），博客原文把 Birdbrain 描述为「complement our other personalization system that figures out how well a learner knows each particular word」——即两套并存。

**所以「Birdbrain 是 Elo 还是半衰期回归」这个问法本身要拆开**：
- 半衰期回归是**词级记忆**模型，有论文、有官方代码，与 Birdbrain 是两套并存的东西（官方博客原文即如此）；
- Birdbrain 是**练习级难度**模型，官方只给到「估计熟练度 + 估计难度 → 预测答对概率 → 交给 Session Generator」，**没有公开公式**，也没有任何官方材料称它为 Elo。把它写成「Birdbrain 用 Elo」的说法在二手文章里很常见，但**没有一手来源**，不要引用。
- 另外，Birdbrain V2 的存在与「近实时更新」在官方日文/中文转载与第三方文章中反复出现，但我没找到对应的英文官方原文，故本文件不引用其架构细节（LSTM / 40 维向量之类）。

**来源**

- Settles, B. & Meeder, B. 2016. *A Trainable Spaced Repetition Model for Language Learning.* ACL 2016: 1848–1858：<https://aclanthology.org/P16-1174/>
- 官方发布的代码与数据（含 `predict` / `train_update` / 特征构造，以及 leitner、pimsleur 基线）：<https://github.com/duolingo/halflife-regression>，脚本：<https://raw.githubusercontent.com/duolingo/halflife-regression/master/experiment.py>
- Bicknell, K. & Brust, C. 2020. *Learning how to help you learn: Introducing Birdbrain!*（官方工程博客，Birdbrain 的定性机制与它交给 Session Generator 的那一步）：<https://blog.duolingo.com/learning-how-to-help-you-learn-introducing-birdbrain/>

---

## 7. ALEKS / Knowledge Space Theory：不按名额，按前置关系

**它持有什么状态**

- 一个**知识结构**：所有「可行知识状态」的集合 `K`（一个知识状态 = 该学生已掌握的问题类型子集）。官方给的量级：Algebra 1 约 400–500 个核心问题类型，对应「几万亿」个可行状态。
- 每个状态的**似然**（评估过程中不断更新）。
- 两个派生集合：**inner fringe**（刚学会、最不稳固的）与 **outer fringe**（在当前状态下**可以立刻学**的、即加上它仍构成可行状态的那些项）。

**更新与选题（伪代码）**

```
状态：P(K) for K in 知识结构         # 每个可行状态的似然
每次作答后：对所有包含/不包含该题的 K，按答对/答错更新 P(K)（贝叶斯）
选题：
    从尚未确定的题里，挑「按当前 P(K) 估计约 50% 概率答对」的那一题   # 最"有信息"
    观察作答 → 更新 P(K) → 重复
停止：20–25 题后给出一个知识状态（ALEKS 官方口径）
学习模式（Learning Mode）：
    不在系统里选题，而是把 outer fringe（Ready to Learn）列给学生，由学生自己选
```

**关键差别（对我们要紧）**：

1. 「该考哪个知识点」不是靠**配额**解决的，而是靠**前置关系**：只有 outer fringe 里的项才允许出现，所以不可能出现「考一个学生根本没学过的点」。
2. 选题目标是**信息量最大**（约 50% 正确率），不是覆盖均衡；覆盖是知识结构本身的副产品。
3. 学习阶段**把选择权交回学生**（Ready to Learn 列表 + Learning Path；McGraw Hill 官方 FAQ 说 Learning Path 里 Ready to Learn 的话题「按从易到难排序」自动加载）。它不是「系统按档位配额自动排」。

**来源**

- Doignon, J.-P. & Falmagne, J.-C. 1985. *Spaces for the assessment of knowledge.* International Journal of Man-Machine Studies 23(2): 175–196（KST 原始论文，含「知识空间 ↔ AND/OR 图」的一一对应）：<https://doi.org/10.1016/S0020-7373(85)80031-6>
- ALEKS 官方 *Research Behind ALEKS*（知识空间、400–500 个问题类型、几万亿状态、20–25 题评估）：<https://www.aleks.com/about_aleks/research_behind>
- ALEKS 官方 *Validity in Learning Spaces*（「每一步挑一题约 50% 答对」「答对/答错如何整体更新似然」的成文描述）：<https://www.aleks.com/paper_psych/Validity_in_L_Spaces.pdf>
- ALEKS 教师手册（§9.2.4 inner/outer fringe 的定义与学习模式用法）：<https://www.aleks.com/manual/pdf/educators-acycle.pdf>
- McGraw Hill 官方 FAQ（Learning Path 里 Ready to Learn 话题自动加载、按从易到难排序）：<https://www.mheducation.com/prek-12/support/knowledge/aleks-frequently-asked-questions-faq-for-students.html>

---

## 8. 结论：有没有一个系统，面对的问题和我们完全一样

**有。是「带内容约束的自适应测验（constrained CAT）」这一支，具体是 §2 的那三套：WDM、MPI、Shadow CAT，加 §3 的曝光控制。**

它要同时满足下面这几件事，和我们完全同构：

| 我们的要求 | CAT 的对应物 |
|---|---|
| 覆盖全部知识点（每节至少出到、每份文件至少 1 题） | 内容约束的**下限** `L_j`（Kingsbury-Zara 的三步法里就是「每个子组先出 1 题」） |
| 别在一节上出太多（每节最多 2 题） | 内容约束的**上限** `U_j` |
| 补弱（错得多的节优先） | 自适应选题：按 `I_i(θ̂)` 或优先级 `PI_i` 偏向「当前能力附近」的题 |
| 不重样（同一知识点别反复出、同一套里别重复） | 曝光控制：randomesque 的层内随机 + Sympson-Hetter 的 `k_i` 拦截 + `out` 集合排除已出题 |
| 一次定 N 题、N 是固定的 | 固定长度 `Σx_i = n` |

它们的解法（可照抄的骨架）：

1. **把每一条「覆盖」写成显式约束**：`L_j <= Σ g_ij x_i <= U_j`，别写成排序键。排序键（「错得多的排前面」）只能表达偏好，表达不了「必须至少 1 题」。
2. **要「先摊名额再选题」，用 K-Z 三步法**：没覆盖的子组先各占 1 → 再按「实际比例 vs 目标比例的缺口」补齐 → 层内取最优。这就是我们的「每层名额上限 + 池空顺延」的成文原型，只是它用比例、不用绝对名额。
3. **要「不会走到死路」，用 Shadow CAT**：每出一题解一次 MIP，全局可行；代价是必须有求解器。
4. **要「层内不总是同一道」，叠 randomesque**：层内取前 `k` 个最优再随机。
5. **「最近 K 次错误率」在 CAT 里没有对应物**——CAT 用的是能力估计 `θ̂`（一个考生一个数），不是滑动窗口的逐领域错误率。这一条在 §2/§3 里找不到成文依据，属于我们自己的做法。

**但要说清一处差别（别把 CAT 当成完全对等物）**：CAT 的「适合当前水平」是**考生级一个 `θ̂`**，我们的「补弱」是**逐节一个错误率**。要把两者严格对上，得把每一节的错误率当作该内容领域的局部能力估计——这一层对应关系是我们自己接的，CAT 文献里没有「逐节错误率」这个量。

另外两支**不解决**我们的问题，别拿它们当依据：

- **FSRS / Anki / SM-2**：调度单位是**单张卡**，卡与卡不竞争名额，也没有覆盖约束。它们解决「这张卡什么时候该再看」，不解决「这一套题该出哪几个知识点」。
- **ALEKS**：用前置关系（outer fringe）替代配额，把「学哪个」交给学生。它的「覆盖」是靠知识结构保证的，不是靠分配算法。
- **Duolingo**：HLR 解决「哪个词快忘了」，Birdbrain 解决「这道题难度合不合适」。**它怎么保证一节课覆盖该覆盖的话题，官方未公开**——这是它唯一可能和我们同构的地方，但没有一手材料。
