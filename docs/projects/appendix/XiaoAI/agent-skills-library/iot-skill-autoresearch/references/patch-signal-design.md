# 补丁信号验证与补丁台账（迭代飞轮设计 v1）

> 定位：给多轮迭代装上"真实补丁信号"环节——补丁打完、评测回来后，用便宜模型
> 子智能体逐 case 判定**修复是不是补丁机制之功**（还是环境恢复/噪声），
> 据此做 keep / revert 裁决，并把欠账带进下一轮。本文是设计正本；
> 运行契约见 `agents/patch-effect-analyst.md` 与 SKILL.md「补丁信号验证
> （子智能体并行）」一节。

## 0. 问题与目标

评测器只给分数，不给因果。一次修复（bad→usable）可能是：
- **补丁机制真生效**（新规则在候选轨迹里被触发并导致修复）→ 该保留；
- **环境恢复**（基线侧故障话术/未计分，本轮环境正常）→ 与补丁无关；
- **噪声翻转**（既无机制证据也无环境证据）→ 不构成补丁贡献。

同理，回归（usable→bad）可能是补丁致害（新规则引发错误行为）或环境/噪声。
没有这个区分，迭代飞轮会被环境噪声（实测 26-35% 翻转带）拖着走：
本轮（loop-1130）就出现过"全量 +11.9pp 但 selection 门禁 reject、
3 个直接靶点全落在噪声不利侧、真正机制证据在 2 个边界 case 上"的局面。

**目标**：把"补丁声明"（改了什么、预期什么）与"补丁判决"（机制是否兑现）
配对归档，形成逐 edit 的 keep/revert 欠账台账，驱动下一轮。

## 1. 三件套与文档定位

| 产物 | 生成方式 | 定位 |
|---|---|---|
| `candidates/<id>/skill_diff_text.md` | `bin/ar compile` 确定性生成 | **补丁假设书**：逐修改点（edit_id）修复前/后原文 + 根因 + 预期 + 风险 |
| `candidates/<id>/patch_effect/patch_effects.json` | `scripts/aggregate_patch_effect.py` 确定性聚合 | 结构化判决数据（逐 case 归因 + 逐 edit 裁决表） |
| `candidates/<id>/patch_effect/patch_effect_report.md` | 主会话撰写 | **验证判决书**：逐 edit 机制验证结论 + keep/revert 裁决 + 证据链 |
| `<artifact_root>/patch_ledger.jsonl` | 聚合脚本追加（`--ledger`） | 跨轮台账：edit 声明 → 判决 → 动作 → 下轮欠账（下一轮 propose 前必读） |

连接键是 **edit_id**（`edit-0001` ↔ 假设书「修改点 1」）。
假设书是"声明"，判决书是"验证"，台账把两者跨轮串起来。

## 2. patch_effect 判定口径（子智能体，逐 case）

输入三份材料：**基线**（eval_result + trajectory）、**候选**（同）、
**补丁声明**（该 case 涉及的 edit 的修复前/后原文 + hypothesis）。
翻转方向由初筛脚本确定性给出（usable = score≥3）。

判定优先级（高→低，环境硬规则沿用 case-analyst 口径）：

1. **环境硬信号**：用户所见=故障话术 / 未计分 / 会话未建立 →
   按方向判 `env_fixed` / `env_harm`，判此即止；
2. **机制触发核查**（必须有候选轨迹逐字证据，否则不得判补丁类）：
   - 修复 + 机制触发且因果成立 → `patch_fixed`
   - 回归 + 机制触发且新行为致错 → `patch_harm`
   - 双失败 + 机制触发但未达成 → `patch_ineffective`
   - 双失败 + 机制未触发/被绕过 → `patch_miss`
3. 修复但机制未触发 → 基线侧环境故障则 `env_fixed`，否则 `noise_flip`；
4. 回归但机制未触发 → 候选侧环境故障则 `env_harm`，否则 `noise_flip`；
5. 证据不足 → `undetermined`（escape=reasoning_insufficient，保持低置信）。

要点：**机制证据是补丁类判定的门槛**（"补丁修好了 case"必须指认候选轨迹里
补丁规则被触发的逐字片段）；根因≠症状；evidence_quote 逐字摘录禁止转述。

## 3. 逐 edit 裁决表（确定性聚合）

分析集（默认全量翻转面）= **提案靶点 case（edits.evidence_refs 基名）∪ 全部回归
case ∪ 全部修复例**——修复例里"机制溢出受益例"（不在靶点里但被补丁修好，
如 loop-1130 的 cf7363cd/321f334b）是最强的 patch_fixed 证据，只有全量模式
能覆盖；`--tier1-only` 收窄为 靶点∪回归（预算受限时）。
环境硬信号在初筛自动标注（0 LLM 成本）：实测一轮 79 例分析集自动消化 64 例，
仅 15 例进子智能体——全量默认几乎没有额外成本。

对每个 edit 统计 `fixed_by_patch / ineffective / miss / harm / env_fixed /
noise / undetermined`，按默认裁决表（阈值可配）：

| 信号组合 | 裁决 | 含义与下轮动作 |
|---|---|---|
| harm>0 | **revert** | 补丁致害，默认撤销该 edit；harm≥2 或全量可用率下降 → 建议部署层整体回滚 |
| fixed_by_patch>0 且 miss+ineffective=0 | **keep** | 机制兑现，保留 |
| fixed_by_patch>0 且 miss+ineffective>0 | **keep_with_rework** | 生效但有欠账：保留 + 改写欠账入台账 |
| fixed_by_patch=0 且 miss+ineffective>0 | **revert** | 未生效（该修没修/修了没用），撤销或重设计 |
| fixed_by_patch=0 且 miss+ineffective=0 且 env_fixed+noise>0 | **reconsider** | "修复非补丁之功"：下一轮复测一次，仍无机制证据则撤销 |
| 无任何信号 | **unverified** | 靶点本轮无翻转：保留下轮观察 |

与形式化门禁的关系：gate/holdout 是统计口径（小样本噪声大），补丁信号是机制口径；
**keep/revert 裁决 = 机制信号为主、全量配对为辅、gate/holdout 作参考**。
本轮实例：gate reject（selection Δ-0.08）但机制证据 2 例 + 全量 +11.9pp
→ 按本表应裁 keep_with_rework 而非否决。

## 4. 撤销（revert）机制

1. **逐 edit 反向补丁**（常规）：下一轮 EditProposal 含 revert 编辑——
   `operation=replace`、`anchor=补丁后原文`、`content=补丁前原文`，
   `root_cause` 标注 `revert:edit-XXXX@<run_id>:<裁决理由>`。
   注意 propose 的证据闭合只认**新 run** 的 EvidenceSet：revert 编辑的
   evidence_refs 引用新轮分析里的对应失败簇/用例，台账引用写进 root_cause。
2. **部署层整体回滚**（应急）：harm 严重/全面掉点时直接回滚部署版本
   （旧镜像 tag，Matrix 有版本历史），再在下一轮走精细 revert。

## 5. 飞轮全流程

```
本轮 run：
  snapshot → analyze（badcase 归因入草稿）→ propose → compile
    →【产出假设书 skill_diff_text.md】
  构建/部署 → 评测 → compare（配对翻转）
    →【新】补丁信号验证：
        prefilter_patch_effect.py   # 翻转方向+环境硬信号+分析集（0 成本）
        patch-effect-analyst 子智能体（model: haiku，逐 case 并行 ≤8/批）
        aggregate_patch_effect.py   # 逐 edit 裁决表 + 台账追加
    → 主会话写 patch_effect_report.md（判决书）
  综合结论 = 裁决表（机制）+ 全量配对（统计）+ gate/holdout（形式化）

下一轮 run：
  输入 = patch_ledger.jsonl（rework 欠账 + revert 清单）
  analyze 起草时纳入台账欠账 → propose 可含 revert 编辑 → ...
```

## 6. 成本与参数（默认值可调）

- 分析集默认全量翻转面（靶点∪回归∪修复例）：环境初筛自动消化绝大部分
  （实测 79→15 进 LLM/轮）；`--tier1-only` 时 ≈ 靶点(≤8)+回归(≈20-25)；
- 子智能体：model: haiku（deepseek-v4.1-flash 实测生效），每批 ≤8；
- 裁决表阈值：harm 撤销阈值默认 1（可配）、reconsider 复测次数默认 1。

## 7. 与现有契约的边界

- 三脚本（prefilter / aggregate 及 badcase 两件）**不属于 bin/ar 状态机**，
  不推进状态、不写 gate 决策；产物按约定落候选目录，供主会话裁决与人审；
- 状态机、gate-policy 不改动（v1）；若后续要把"机制信号"喂给 gate facts，
  再走 gate 的 `--facts` 通道扩展，不在本设计内。
- 分析材料严格隔离：补丁信号验证只读 analysis 之外的**评测对比材料**
  （评测后行为），不回流进本轮反思（避免评估泄漏）；它只影响下一轮输入。
