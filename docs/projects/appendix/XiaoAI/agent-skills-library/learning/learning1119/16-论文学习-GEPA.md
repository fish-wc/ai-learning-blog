# 16 · 论文学习：GEPA —— 反思式提示词进化 vs 强化学习

> 论文：**GEPA: Reflective Prompt Evolution Can Outperform Reinforcement
> Learning**（UC Berkeley/MIT/Stanford 等,ICLR 2026 Oral）
> 本地文件：`learning/papers/2507.19457v2.pdf`（96 页）
> 核心主张：**用自然语言反思来优化提示词，比 RL 更高效（少 35 倍 rollout）**

---

## 一、这篇论文在说什么？

一句话：**不要用 RL（黑箱梯度）来优化 LLM 系统，用"自然语言反思 + 进化搜索"更好。**

GEPA（Genetic-Pareto）的工作循环：

```
运行系统 → 收集执行轨迹+评测反馈 → LLM 反思"哪里对了/错了"
→ 提出提示词修改 → 在子集上测试 → 更好就保留 → 从 Pareto 前沿选下一个候选 → 循环
```

**这和 autoresearch 的闭环一模一样**——Rollout → Reflect → Update → Evaluate → Gate。
GEPA 证明了这条路比 RL 更高效，而且**改进的可解释性远超梯度**。

---

## 二、核心数据：为什么"反思"比"梯度"好？

| 方法 | IFBench 成绩 | 用的 rollout 数 | 样本效率 |
|---|---|---|---|
| Baseline（原始提示词） | 36.90 | — | — |
| GRPO（RL） | 35.88 | 24,000 | 1x |
| MIPROv2（SOTA 提示词优化） | 36.22 | ~24,000 | 1x |
| **GEPA** | **38.61** | **3,593** | **~7x** |
| **GEPA+Merge** | **38.61** | **3,593** | **~7x** |

> GEPA 用 **1/7 的样本量**，超过 RL **+2.7 分**。
> 在 HotpotQA 上更是 **+19%**，且只用 **1/35 的 rollout**。

**六个任务平均：GEPA +9.62%，GEPA+Merge +7.17%，GRPO 只有 +3.68%。**

---

## 三、三个核心机制（和 autoresearch 逐一对比）

### 机制 1：反思式提示词变异（Reflective Prompt Mutation）

GEPA 的关键创新：不是用梯度更新参数，而是**让 LLM 读执行轨迹，用自然语言反思，提出针对性修改**。

```
输入：
  - 当前提示词
  - 执行轨迹（LLM 的推理链、工具调用、输出）
  - 评测分数 + 文字反馈（μ_f：评分理由、编译错误、失败原因）
  │
  ▼ LLM 反思
"这个 case 失败了，因为提示词第 3 节说 X，但执行时实际做了 Y——
 应该把 X 改成 Z，或者删掉这句因为它和第 5 节冲突"
  │
  ▼
修改后的提示词 → 子集测试 → 更好就进候选池
```

**对比 autoresearch**：

| GEPA | autoresearch |
|---|---|
| 执行轨迹 | `trajectory.json` |
| 评测反馈（分数+文字） | `eval_result.json`（评分理由） |
| LLM 反思 | Agent 起草 `analysis_draft.json` |
| 提示词修改 | `edit_proposal.json`（受限补丁） |
| 子集测试 | `compare --split selection` |
| Pareto 前沿 | `gate` 门禁判定 |

**论文的发现直接支持 autoresearch 的设计**：
> "natural language traces offer rich visibility into the behavior and
> responsibilities of each module... They provide substantial **diagnostic
> value**, allowing practitioners to trace errors or successes back to
> **specific decisions** made at the module level."

这正是 autoresearch "先看轨迹再下结论"的理论基础。

### 机制 2：Pareto 候选选择（打破局部最优）

**这是对你"只加不减"问题最有启发的部分。**

论文发现：如果总是选"当前最好的候选"来变异，会陷入局部最优：

> "once a dominant strategy is found, it becomes difficult to surpass,
> and the optimizer exhausts its budget without learning new,
> potentially better strategies."

Figure 6 的对比：
- **SelectBestCandidate**（总是选最好的）：找到一个策略后反复微调，很快停滞
- **Pareto 采样**（从非支配前沿随机选）：保持多样性，找到更平衡的搜索树

Pareto 选择策略的算法（Algorithm 2）：

```
1. 对每个任务实例，记录所有候选中得分最高的
2. 保留至少在一个任务上最优的候选（Pareto 前沿）
3. 淘汰被完全支配的候选
4. 按"在多少个任务上领先"的概率随机采样一个候选来变异
```

**映射到你的 propose 环节**：

| GEPA 的问题 | 你的问题 | 解法 |
|---|---|---|
| 总选最好的候选 → 反复 reweight | 总选最安全的操作 → 只 insert | **Pareto 选择：保持操作类型多样性** |
| 单一策略耗尽预算 | 一种操作类型打天下 | **从非支配候选中采样，探索不同修改方向** |

### 机制 3：反馈函数 μ_f（不只是分数）

GEPA 把评分从"一个数字"扩展成"分数 + 文字反馈"：

```python
# 传统 RL 的反馈
reward = 0.72  # 一个数字，什么都不知道

# GEPA 的反馈函数 μ_f
feedback = {
    "score": 0.72,
    "text": "编译错误：第 42 行缺少 import；测试用例 3 的期望输出是 'A' 但实际输出 'B'，
             因为提示词说'用大写'但没有说明字母范围"
}
```

**对比 autoresearch**：`eval_result.json` 的评分理由（reasoning）就是 μ_f——
它不只是分数，还告诉 Agent **为什么扣分**。这正是 badcase 归因的原料。

---

## 四、关键实验发现（Observations 1-6）

### Obs 1：反思进化比 RL 高效 35 倍

> GEPA matches GRPO's best validation score after only 243, 402, 330,
> 1143, 1179, and 306 rollouts—**up to 78× greater sample efficiency**.

启示：autoresearch 每次评测 rollout 很贵（远程评测、部署验证），**样本效率至关重要**。

### Obs 2：纯指令优化 > 指令+少样本联合优化

> GEPA consistently outperforms MIPROv2 in all settings, achieving margins
> as high as **11.1% for GPT-4.1 mini**.

启示：**改规则文本本身**（改 SKILL.md）比加示例更有效——这支持你的"改规则而不是加约束"直觉。

### Obs 3：候选选择策略决定成败

> Pareto-based selection yields **+12.44%** improvement, significantly
> outperforming **+6.05%** (greedy) and **+5.11%** (beam search).

启示：propose 环节不能只挑"最安全的补丁"——要**主动探索 delete/replace**。

### Obs 4：反思进化的提示词更短更好

> GEPA prompts are up to **9.2× shorter** than MIPROv2's.

启示：好的技能规则**简洁精准**，不是堆砌约束。"只加不减"会让技能越来越臃肿。

### Obs 5：System-aware crossover（合并互补策略）

GEPA+Merge 把不同进化路径的**最佳模块**组合起来：

> "identify distinct optimization lineages that have learned complementary
> strategies... merging them by picking the best version of different modules"

启示：一个失败簇的修复方法可能和另一个的合并后更好——propose 阶段可以考虑**跨簇合并**。

### Obs 6：跨模型泛化

在 Qwen3-8B 上优化的提示词，拿到 GPT-4.1 Mini 上**直接用**：
> +9.00% aggregate improvement, outperforming all baselines optimized
> **directly for** GPT-4.1 Mini.

启示：**好的技能规则是通用的**，不绑定特定模型版本——validate 时的
holdout 三切分就是验证这一点。

---

## 五、映射到 autoresearch：具体可落地的改进

### 改进 1：Pareto 多样性选择 → propose 阶段

**现状**：Agent 一次提交一个 `edit_proposal`，且倾向只 insert。

**GEPA 启发**：维护**候选池**，每个候选是一个不同的修改策略，按 Pareto 前沿采样：

```
候选池 P = {
  cand-0001: {操作: [insert],    解决: case-001 的工具报错},
  cand-0002: {操作: [replace],   解决: case-002 的规则冲突},
  cand-0003: {操作: [delete],    解决: case-003 的冗余规则},
}
Pareto 前沿: cand-0002 在 case-002 上最好, cand-0001 在 case-001 上最好
→ 按覆盖率采样，而不是总选"改动最小的"
```

**落地方式**：在 `prompts/propose-patch.md` 中增加：

```markdown
## 提案多样性要求（Pareto 原则）
对每个失败簇，不要只想到"加规则"这一个方案。
必须评估至少两类操作：
- rule_gap（缺规则）→ insert
- rule_conflict（规则冲突）→ replace / delete
- rule_weak（约束不足）→ replace（加强现有规则）
- rule_redundant（规则冗余）→ delete

如果评测器反馈"Agent 严格遵守了规则但结果不对"，
这通常意味着规则本身有问题 → 优先 replace / delete。
```

### 改进 2：反馈函数 μ_f → enrich eval_result 消费

**现状**：autoresearch 已经在用评分理由（reasoning），但只做了七层路由。

**GEPA 启发**：把评分理由**深度利用**为反思信号——不只是归因到哪层，
还要识别"哪条规则被严格执行了但导致了差结果"（规则冲突信号）。

**落地方式**：在 `analyze.py` 的轨迹事实提取中增加：

```python
# 新增信号：规则冲突检测
# 如果评测器 reasoning 包含"严格遵守/遵循/按照" + "但是/然而/不过" + 负面词
# → 标记 rule_conflict_suspected
```

### 改进 3：System-aware merge → 跨失败簇合并

**现状**：一轮 run 只优化一个候选（MVP 限制）。

**GEPA 启发**：如果两个失败簇的修复方案各自有效但方向不同，
合并它们的**最佳部分**可能更好。GEPA+Merge 平均多赚 +2%。

**落地方式**：propose 允许一个提案包含**多个失败簇**的编辑
（每个编辑独立证据引用），只要总预算不超限。

### 改进 4：验证集瘦身

**GEPA 发现**：大部分 rollout 预算花在验证上。如果只跟踪子集的分数，
样本效率还能再提升。

**落地方式**：compare 的 selection 切分可以动态选子集（比如只比对
失败用例 + 采样几个成功用例），减少评测开销。

---

## 六、GEPA vs AutoSFT：两种思路的对比

| | AutoSFT（15 篇） | GEPA（本篇） |
|---|---|---|
| 优化对象 | 训练数据（行） | 提示词（文本） |
| 核心问题 | 动作空间塌缩 | 样本效率 + 局部最优 |
| 解法 | 多子代理 + 动作空间 | 反思进化 + Pareto 前沿 |
| 学习信号 | 执行日志 | 执行轨迹 + 文字反馈 |
| 选择策略 | meta agent 综合 | Pareto 非支配采样 |
| 和 autoresearch 的关系 | 类比 propose 的动作空间 | 直接类比整条闭环 |

**两篇论文互相补充**：
- AutoSFT 说"要覆盖**所有动作类型**"（不能只 insert）
- GEPA 说"要从**多角度候选**中采样"（不能只选最安全的）
- 两者都强调"**自然语言反思**比黑箱梯度更有用"

---

## 七、自测

1. GEPA 为什么比 GRPO 样本效率高 35 倍？
2. Pareto 候选选择解决什么问题？和你"只加不减"的关联是什么？
3. GEPA 的反馈函数 μ_f 和传统 RL 的 reward 有什么区别？
4. Obs 2 说"纯指令优化 > 指令+少样本联合优化"，对技能优化有什么启示？
5. GEPA+Merge 的"system-aware crossover"怎么应用到 autoresearch？

<details><summary>答案</summary>

1. 因为 GEPA 用**自然语言反思**来提取学习信号——每条执行轨迹都包含丰富的
   诊断信息（推理链、工具调用、错误原因），LLM 能从中提炼"下次该怎么改"。
   RL 只得到一个标量 reward，大部分信息丢失了。

2. 总选最好的候选 → 陷入局部最优（反复微调同一策略）。Pareto 选择保持多样性，
   从非支配前沿采样——对应到你：不能总是选"最安全的 insert"，
   要主动探索 replace/delete，才能跳出"只加不减"的局部最优。

3. μ_f = 分数 + 文字反馈（评分理由、编译错误、失败原因）。标量 reward 只说
   "好/不好"，文字反馈说"为什么好/不好"——后者才能指导**针对性修改**。
   autoresearch 的评分理由（reasoning）就是 μ_f。

4. **改规则本身**比加示例更有效——改几行 SKILL.md 比写 10 个少样本示例效果更好
   且更简洁。这支持你的"规则冲突时应该改规则，而不是加新约束"的直觉。
   GEPA 进化出的提示词比 MIPROv2 的**短 9.2 倍**但效果更好。

5. 两个失败簇各自演化出修复方案后，取各自"最有效的部分"合并——
   比如 case-001 的 replace 修复 + case-002 的 delete 修复合并成一个提案。
   GEPA+Merge 用这个策略多赚了 +2%。对应 autoresearch：propose 允许
   一个提案包含多个失败簇的编辑（每个独立证据引用）。

</details>
