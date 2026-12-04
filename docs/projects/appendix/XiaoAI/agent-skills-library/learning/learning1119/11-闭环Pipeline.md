# 11 · 闭环 Pipeline：模块与子智能体怎么串起来的

前面学了每个模块的内部逻辑,本篇把它们**串成一台完整的机器**。
理解的关键是三条线:

- **状态线**(横向): 状态机怎么把 12 个模块串成不能跳步的流水线
- **数据线**(纵向): 每个模块产出什么文件、下一个模块怎么消费它
- **智能体线**(辅助): 三个子智能体环节在哪发力、主会话怎么编排

三条线交叉锁死,任何一处断裂都会被哈希链拦住。

---

## 一、全景图:一台 7 步 + 3 个子智能体的流水线

```
                        ┌────────── 状态机(横向,不能跳步)──────────┐
                        │                                           │
 created → baseline_frozen → evidence_ready → proposal_ready → candidate_ready
             │                  │                 │                │
         [snapshot]       [analyze]          [propose]        [compile]
             │           prepare+collect          │                │
             ▼                  ▼                 ▼                ▼
 ┌───────────────────────────────────────────────────────────────────────┐
 │                      数据流(纵向,文件传递)                              │
 │                                                                       │
 │ skill_manifest.json ─┐                                                │
 │ split_manifest.json ─┤→ evidence_pack.json → analysis_draft.json      │
 │ eval_export/ ────────┘        │                   │                   │
 │                               ▼                   ▼                   │
 │                        evidence_set.json ←── validate                 │
 │                               │                                       │
 │              ┌────────────────┤                                       │
 │              ▼                ▼                                       │
 │    [子智能体: 逐case归因]  [子智能体: 多视角propose]                     │
 │    case-analyst ×N         propose-lens ×5                            │
 │    badcase_attribution     lens-outputs/ ×5                           │
 │              │                │                                       │
 │              ▼                ▼                                       │
 │         analysis_draft    edit_proposal.json                           │
 │                               │                                       │
 │                               ▼                                       │
 │                        candidates/<id>/skill/                         │
 │                               │                                       │
 │                        compare_selection.json                         │
 │                               │                                       │
 │                        gate_decision.json                             │
 │                               │                                       │
 │                        compare_holdout.json                           │
 │                               │                                       │
 │                        holdout_decision.json                          │
 │                               │                                       │
 │              ┌────────────────┤                                       │
 │              ▼                ▼                                       │
 │    [子智能体: 补丁信号]   stage_record.json                            │
 │    patch-effect-analyst        │                                      │
 │    patch_effects.json          ▼                                      │
 │    patch_ledger.jsonl   promotion_receipt.json                        │
 └───────────────────────────────────────────────────────────────────────┘

 → gated → holdout_confirmed → staged → promoted
   ↕ blocked (任何守卫失败, resume 回退)
```

**一句话概括**:快照锁版本 → 分析找病灶(子智能体逐 case 归因) → 提案开药方
(子智能体多视角选策略) → 编译造新药 → mini 集快反 → 补丁信号验证(子智能体判因果)
→ 全量考试 → 门禁把关 → 留出验证 → 归档 → 上线。

---

## 二、状态线:状态机是"不可跳步的流程章"

状态机定义在 [runctl.py](../../iot-skill-autoresearch/autoresearch/runctl.py) 的
`TRANSITIONS` 表,只有表里写的迁移才合法:

```python
TRANSITIONS = {
    ("created",           "snapshot"):    "baseline_frozen",
    ("baseline_frozen",   "analyze"):     "evidence_ready",
    ("evidence_ready",    "propose"):     "proposal_ready",
    ("proposal_ready",    "compile"):     "candidate_ready",
    ("candidate_ready",   "gate"):        "gated",
    ("candidate_ready",   "gate_reject"): "rejected",
    ("gated",             "holdout"):     "holdout_confirmed",
    ("gated",             "gate_reject"): "rejected",
    ("holdout_confirmed", "stage"):       "staged",
    ("staged",            "promote"):     "promoted",
}
# 通配事件: block → blocked, cancel → cancelled
# resume: blocked → 进入前的状态
```

**关键**：三个子智能体环节**不改变状态机**——它们是主工作流各步骤内部的
"加速器"（并行分析/策略生成/因果判定），状态推进仍由 `analyze collect`、
`propose`、`gate` 等正式命令执行。

---

## 三、子智能体线:三个环节在哪里发力

### 子智能体全景

| 环节 | 用在哪一步 | 子智能体定义 | 模型 | 干什么 |
|---|---|---|---|---|
| **逐 case badcase 归因** | 步骤 2（analyze 之前/之中） | [case-analyst.md](../../iot-skill-autoresearch/agents/case-analyst.md) | haiku ×N | 逐 case 四分类归因（误路由/业务/评测器/环境） |
| **propose 多视角** | 步骤 3（propose 之前） | [propose-lens.md](../../iot-skill-autoresearch/agents/propose-lens.md) | 1 强 + 4 haiku | 5 个视角独立提补丁策略候选 |
| **补丁信号验证** | 步骤 5.5（compare 之后） | [patch-effect-analyst.md](../../iot-skill-autoresearch/agents/patch-effect-analyst.md) | haiku ×N | 逐 case 判定修复是补丁之功还是环境/噪声 |

### 为什么要子智能体？三层原因

**① 成本**：逐 case 归因是 N 个独立任务，用主模型逐个跑太贵。
便宜模型（haiku/flash）并行跑，主会话只做编排汇总。

**② 防偏见**：单提案流会自我强化"只加不减"（AutoSFT 论文的动作空间塌缩）。
5 个视角**独立**提策略候选，天然覆盖不同动作类型。

**③ 分辨因果**：评测器只给分数不给因果——修复可能是补丁之功、环境恢复或噪声。
便宜模型逐 case 判定机制证据，避免被 26-35% 的噪声翻转带拖着走。

### 环节 ①: 逐 case badcase 归因（analyze 步骤内的并行分析）

```
输入: eval_export/cases/<case_id>/ (eval_result.json + trajectory.json)
      + 可选技能规则文档 (SKILL.md / references/)

      ┌──────────────────────────────────────────────┐
      │ 初筛 (0 LLM 成本, scripts/prefilter_env.py)    │
      │ 确定性剔除环境硬信号 case                       │
      └──────────────────┬───────────────────────────┘
                         ▼
      ┌──────────────────────────────────────────────┐
      │ 逐 case 子智能体 (general-purpose + haiku)     │
      │ 每个 agent 只分析一个 case, 每批 ≤ 8           │
      │ 提示词 = agents/case-analyst.md 正文            │
      │ 输出 = 四分类归因 JSON                         │
      │   误路由 / 业务问题 / 评测器问题 / 环境问题     │
      └──────────────────┬───────────────────────────┘
                         ▼
      ┌──────────────────────────────────────────────┐
      │ 聚合 (确定性, scripts/aggregate_case_analysis.py)│
      │ → badcase_attribution.json                     │
      │   逐 case 记录 + 四分类分桶 + 统计 + 校验告警   │
      └──────────────────────────────────────────────┘
```

产物 `badcase_attribution.json` 作为 `analysis_draft.json` 的**语义输入**——
主会话基于它起草失败模式、缺陷事实、章节映射。

### 环节 ②: propose 多视角（策略候选并行生成）

```
输入: evidence_set.json + 归因记录 + 规则原文 + 受保护契约 + 历史台账

      ┌──────────────────────────────────────────────┐
      │ 摇模型指派 (0 LLM 成本, scripts/roll_lens_models.py)│
      │ 随机分配: 1 个强模型 + 4 个 haiku               │
      │ 指派表落盘 lens_model_roll.json (可 --seed 复现) │
      └──────────────────┬───────────────────────────┘
                         ▼
      ┌──────────────────────────────────────────────┐
      │ 打包简报 (0 LLM 成本, scripts/pack_propose_briefs.py)│
      │ 归因记录 + 规则原文切片 + 契约 + 通过用例       │
      │ + 历史台账/上轮补丁                             │
      └──────────────────┬───────────────────────────┘
                         ▼
      ┌──────────────────────────────────────────────┐
      │ 5 个视角子智能体并行 (general-purpose)          │
      │ ① rule-text:    规则本体缺陷                    │
      │ ② failure-chain: 行为链断点与最小干预           │
      │ ③ consistency:  体系一致性、否决叠例外          │
      │ ④ adversarial:  反例回归、敢质疑评测器          │
      │ ⑤ history:      台账欠账与动作分布              │
      │ 每个视角天然偏向不同动作类型, 防分布塌缩         │
      └──────────────────┬───────────────────────────┘
                         ▼
      ┌──────────────────────────────────────────────┐
      │ 主会话整合 (meta agent)                         │
      │ 交叉验证 → 逐簇策略选优 (≥2 策略, 含改/删)      │
      │ 落选写迭代日志 → 起草 EditProposal              │
      │ → bin/ar propose 校验落盘                       │
      └──────────────────────────────────────────────┘
```

**两层操作空间**（区别"为什么改"和"怎么改字"）：

| 层 | 字段 | 分类 | 用途 |
|---|---|---|---|
| 第 1 层·补丁策略 | `patch_strategy` | add_rule / fix_rule / rewrite_rule / strengthen_rule / delete_rule / revert_patch | 修复**意图** |
| 第 2 层·文本操作 | `operation` | replace / insert_after / insert_before / delete | 改字**机制** |

按失败性质 `failure_nature` 选策略：
`rule_gap→add` / `rule_incomplete→fix` / `rule_conflict→rewrite|delete`
/ `rule_weak→strengthen` / `rule_harmful→rewrite|delete` / `non_rule→不打补丁`

**核心纪律**：禁止默认"只增不删不改"。"Agent 严格遵守了规则但结果不对、
评测器批评得有道理"= 规则本身有问题 → **改规则，不加约束**。

### 环节 ③: 补丁信号验证（补丁打完后的因果判定）

```
输入: 基线评测导出 + 候选评测导出 + edit_proposal.json

      ┌──────────────────────────────────────────────┐
      │ 初筛 (0 LLM 成本, scripts/prefilter_patch_effect.py)│
      │ 翻转方向标注 + 环境硬信号自动标注                │
      │ 分析集 = 靶点∪回归∪修复例(全量翻转面)           │
      └──────────────────┬───────────────────────────┘
                         ▼
      ┌──────────────────────────────────────────────┐
      │ 逐 case 子智能体 (general-purpose + haiku)      │
      │ 提示词 = agents/patch-effect-analyst.md 正文    │
      │ 判定 patch_effect 八分类:                       │
      │   patch_fixed / patch_harm / patch_ineffective  │
      │   / patch_miss / env_fixed / env_harm            │
      │   / noise_flip / undetermined                   │
      │ 机制证据是补丁类判定的门槛!                      │
      └──────────────────┬───────────────────────────┘
                         ▼
      ┌──────────────────────────────────────────────┐
      │ 聚合与台账 (确定性, scripts/aggregate_patch_effect.py)│
      │ → patch_effects.json (逐 case 判决 + 逐 edit 裁决)│
      │ → patch_ledger.jsonl (跨轮台账, 下轮 propose 必读)│
      └──────────────────────────────────────────────┘
```

**逐 edit 裁决表**（决定补丁去留）:

| 信号组合 | 裁决 | 下轮动作 |
|---|---|---|
| patch_harm>0 | **revert** | 撤销该 edit |
| patch_fixed>0 且 miss+ineffective=0 | **keep** | 无 |
| patch_fixed>0 且 miss+ineffective>0 | **keep_with_rework** | 保留+改写欠账入台账 |
| patch_fixed=0 且 miss+ineffective>0 | **revert** | 撤销或重设计 |
| 无信号 | **unverified** | 保留下轮观察 |

---

## 四、数据线:每个模块的"进出口"

| # | 模块/环节 | 命令/脚本 | 消费(读) | 产出(写) | 状态迁移 |
|---|---|---|---|---|---|
| 0 | runctl | `run create` | config.json | run_state.json | → created |
| 1 | snapshot | `snapshot` | target-skill/, split_manifest.json | skill_manifest.json | → baseline_frozen |
| 2a | analyze | `analyze prepare` | eval_export/, 上游 manifest | evidence_pack.json | 不迁移 |
| 2b | **子智能体①** | case-analyst ×N | eval_export/cases/ | badcase_attribution.json | 不迁移 |
| 2c | analyze | `analyze collect` | evidence_pack + analysis_draft | evidence_set.json, report.md | → evidence_ready |
| 3a | **子智能体②** | propose-lens ×5 | evidence_set + 简报 | lens-outputs/ ×5 | 不迁移 |
| 3b | propose | `propose` | edit_proposal.json + evidence_set | proposals/<cid>/edit_proposal.json | → proposal_ready |
| 4 | compile | `compile` | edit_proposal.json | candidates/<cid>/skill/, compile_record.json | → candidate_ready |
| 4b | mini 迭代 | `build_mini_set.py` + 远程评测 | 候选技能 | mini 集评测结果 | 不迁移 |
| 5 | **子智能体③** | patch-effect-analyst ×N | 双侧评测 + edit_proposal | patch_effects.json, patch_ledger.jsonl | 不迁移 |
| 6 | compare | `compare` | 评测目录 | compare_selection.json | 不迁移 |
| 7 | gate | `gate` | compare_selection.json | gate_decision.json | → gated/rejected/blocked |
| 8 | compare | `compare --split holdout` | 评测目录 | compare_holdout.json | 不迁移 |
| 9 | holdout | `holdout` | compare_holdout.json | holdout_decision.json | → holdout_confirmed/rejected |
| 10 | stage | `stage` | 两份判定 | stage_record.json | → staged |
| 11 | promote | `promote --apply` | stage_record + 技能 | backup/, 回执 | → promoted/blocked |

**注意 2a、4b、5、6、8 的"不迁移"**——这些是**只算不推**的中间步骤，
状态迁移留给 collect / propose / gate / holdout / stage / promote。

---

## 五、大小迭代节奏:小样本快反 + 全量收敛

传统做法每次都跑全量评测——对稳定 goodcase 是**纯成本**。当前设计改为两级:

### 小迭代（mini 集快反）

```
┌─────────────────────────────────────────────────────────┐
│ mini 集 (scripts/build_mini_set.py 确定性采样)            │
│                                                          │
│  业务类待修 badcase  → 全量 (在修的失败簇成员)            │
│  环境类 badcase      → 少量 4 例 (防环境冒充补丁之功)     │
│  goodcase            → 少量 6 例 (回归护栏, 同场景优先)   │
│                                                          │
│  → 上传评测平台 → 15 分钟出结果                          │
│  → 补丁信号验证先行 → keep/revert 裁决 → 连续小修        │
│                                                          │
│  ⚠ mini 不进形式门禁 (compare/gate/holdout 只认全量)     │
└─────────────────────────────────────────────────────────┘
```

### 大迭代（全量收敛）

```
进入条件: ① 业务 badcase 清空 ② 连续 2 轮无新增 ③ 人工要求
  │
  ▼
全量评测 (与基线同口径) → compare/gate/holdout 形式门禁
  │
  ▼
全量翻转面复核小迭代的补丁信号裁决
  │
  ▼
最终报告 (render_patch_summary.py):
  逐 edit 原文 + 靶点 + 是否解决 + 有无负面影响 + 否决方向
```

**一个大迭代 = 若干小迭代 + 一次全量收敛。**

---

## 六、哈希链:数据线的"防伪胶带"

```
snapshot 写 skill_manifest.json (skill_hash: sha256:xxx)
    │
    ▼ prepare 重验: 逐文件重算, 对不上 → exit 2
    ▼ prepare 写 evidence_pack.json (含 upstream.skill_hashes)
    │
    ▼ collect 重验: 重算所有哈希, 对不上 → exit 2
    ▼ collect 写 evidence_set.json (含 analysis_input_hash)
    │
    ▼ propose 校验: analysis_input_hash 一致 (防过期)
    │              parent_skill_hash == current_skill (防漂移)
    │              proposal_hash 自绑定 (防篡改)
    │
    ▼ compile 写 compile_record.json (candidate_skill_hash)
    │
    ▼ compare 校验: 候选目录哈希 == compile_record (防篡改)
    │
    ▼ gate 写 gate_decision.json (含 upstream 哈希)
    │
    ▼ promote 校验: expected_current_hash == live == 磁盘 (三重对账)
```

子智能体的产物虽然不推进状态机，但**它们的输出经过同样的校验**——
比如归因 JSON 被 `analysis_draft` 引用时走引用闭环校验，
lens 输出被 propose 消费时走证据闭合校验。

---

## 七、三个"环":从回路视角看闭环

### 环 1: 实验环（主循环）

```
snapshot → analyze → propose → compile → [mini→补丁信号] → compare → gate
    ▲                                                              │
    └──────────── 拿到新技能, 开下一轮 run ──────────────────────────┘
```

### 环 2: 拒绝环（反馈闭环）

```
gate(reject) → rejections.jsonl
                     │
                     ▼
     下一轮 propose 的 history 视角参考它
     "上一轮这么改没效果, 别重蹈覆辙"
```

### 环 3: 补丁台账环（多轮迭代飞轮）

```
补丁打完 → 补丁信号验证 → keep/revert 裁决
                              │
                              ▼
                    patch_ledger.jsonl (跨轮台账)
                              │
                              ▼
                    下一轮 propose 前必读
                    (history 视角消费它, revert 编辑也从这里来)
```

**这个环是新增的**——它让多轮迭代不再"每次都从零想"，
而是带着"哪些补丁有效/有害/该撤"的历史记忆。

---

## 八、想自己验证?画一张你的 Pipeline 图

合上文档,试着回答:

1. 三个子智能体分别在哪个步骤发力?它们各自输出什么文件?
2. `analyze prepare` 为什么不推进状态?谁来推进?
3. propose 多视角的 5 个视角为什么天然防"只加不减"?
4. 补丁信号验证的 `patch_effect` 八分类里,判 `patch_fixed` 需要什么证据?
5. mini 集为什么不进形式门禁?
6. `patch_ledger.jsonl` 在闭环里扮演什么角色?

<details><summary>答案</summary>

1. ①case-analyst → 步骤 2 (analyze 之前), 输出 badcase_attribution.json;
   ②propose-lens → 步骤 3 (propose 之前), 输出 lens-outputs/ ×5;
   ③patch-effect-analyst → 步骤 5.5 (compare 之后), 输出 patch_effects.json + patch_ledger.jsonl.

2. prepare 只产出"给 Agent 看的材料"(证据包), 是半成品。collect 校验草稿、
   正式 EvidenceSet 落盘后才推进 `baseline_frozen → evidence_ready`。

3. 5 个视角各自偏向不同动作类型: rule-text 偏"改规则本体", consistency 偏
   "删冲突规则", adversarial 偏"质疑评测器", failure-chain 偏"最小干预",
   history 偏"撤销坏补丁"。**互补视角打破动作空间塌缩**。

4. **机制证据**——必须逐字指认候选轨迹里补丁规则被触发的证据。
   无机制证据的修复不得记补丁之功(可能是环境恢复或噪声翻转)。

5. mini 集的 case 集合 ≠ 冻结三切分 → 进 compare 必然 fail-closed。
   而且 mini 分数是快反信号, 样本量小统计不可靠, 不得当大迭代结论。

6. **跨轮记忆**——记录每个补丁的"声明→判决→动作→下轮欠账",
   下一轮 propose 前必读。它让多轮迭代带着历史记忆, 不重复犯错,
   也为 revert 编辑提供依据。

</details>

> 上一篇：[10-badcase归因分析.md](10-badcase归因分析.md) —— analyze.py 逐函数拆解。
> 相关：[04-工作流与命令.md](04-工作流与命令.md) —— 命令表速查。
