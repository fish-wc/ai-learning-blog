# propose 环节设计正本：操作空间 + 多视角子智能体

> 动机：人工复盘发现 propose 阶段"只会加约束、加补充说明"——规则冲突（矩阵包含
> 不全却要求严格遵循）时，Agent 严格遵守了规则、评测器打低分且批评得有道理，
> 正确动作是**改规则**，但历史补丁全在叠例外/加守卫。与 AutoSFT 论文
> （`learning/learning1119/15-论文学习-AutoSFT.md`）单智能体"动作空间塌缩"
> 同病。本文件是三项对策的设计正本：①语义操作空间；②失败性质定性；
> ③多视角子智能体（随机强模型）。

## 一、操作空间为什么不能只用"增删改"

`operation`（`replace` / `insert_after` / `insert_before` / `delete`）是**文本机制**，
"增删改"分类的是"怎么改字"，不是"为什么改、改什么"。三个缺口：

1. **同一机制承载不同修复意图**："改"（replace）既可以是"修矩阵闭集"（对），
   也可以是"改写冲突规则"（对），还可以是"把单行兜底扩成三行守卫+例外"（错——
   实为叠例外）。意图不入字段，就只能靠提示词祈祷。
2. **崩溃的是意图分布不是机制分布**：历史补丁全是"加约束"意图。只列增删改，
   不告诉 Agent **什么失败性质该用什么意图**，LLM 默认走风险最低的"加"。
3. **校验没有抓手**：意图进字段，"禁止只增不减"才能 fail-closed 成硬闸门。

因此定义**两层操作空间**（口径唯一实现：`autoresearch/lib/taxonomy.py`）：

### 第 1 层 · 补丁策略（`patch_strategy`，修复意图，6 类）

| 策略 | 中文 | 适用失败性质 | 锚点要求 |
| --- | --- | --- | --- |
| `add_rule` | 补缺新增 | `rule_gap` | 相邻规则/章节 |
| `fix_rule` | 修规则本体（扩闭集/补项/修步骤） | `rule_incomplete` | **缺陷规则/矩阵行/召回表本体** |
| `rewrite_rule` | 改写（消解冲突/纠偏/放宽） | `rule_conflict` / `rule_harmful` | 被改写规则原文 |
| `strengthen_rule` | 收紧（弱约束改强制/补检查点） | `rule_weak` | 弱约束原文 |
| `delete_rule` | 删除（有害/冗余/冲突方） | `rule_conflict` / `rule_harmful` | 待删条款原文 |
| `revert_patch` | 撤销历史补丁 | 台账欠账（`patch_harm`） | anchor=补丁后，content=补丁前 |

映射（`failure_nature → patch_strategy`）：gap→add；incomplete→**fix**（不是 add！
这是"改本体 vs 叠例外"的分水岭）；conflict→rewrite/delete/fix；weak→strengthen；
harmful→rewrite/delete；non_rule/unknown→**不打补丁**。

### 第 2 层 · 文本操作（`operation`，机制，4 类，schema 原有）

合法组合与失败性质校验在 `propose.py` fail-closed：

- 策略×操作组合非法（如 `delete_rule` 配 `insert_after`）→ exit 2；
- `failure_nature=non_rule` 生成技能补丁 → exit 2（评测器误伤/环境问题改技能=错误补丁）；
- `rule_conflict` / `rule_harmful` 配 `add_rule` → exit 2（**禁止只增不减**）;
- 编辑定性与证据簇（EvidenceSet cluster）定性不一致 → exit 2；
- 全部编辑为新增类 → 软提醒（不拦截——有时确实只需加规则）。

## 二、失败性质（`failure_nature`）：分析 → 提案的桥

`analysis_draft` 的每个失败模式（pattern）必填 `failure_nature` +
`recommended_actions`（采纳 AutoSFT 学习笔记"建议 2"），经 `analyze collect`
校验后随簇传播进 EvidenceSet，`propose` 核对编辑定性：

```
rule_gap(缺规则) | rule_incomplete(内容不全) | rule_conflict(规则冲突)
rule_weak(约束弱) | rule_harmful(规则有害) | non_rule(非规则问题) | unknown
```

判别心法（写进 `prompts/failure-analysis.md`）：

- **Agent 严格遵守了规则、结果不对、评测器批评得有道理** → 规则本身有问题
  （`rule_incomplete` / `rule_conflict`），改规则，不加约束；
- **Agent 合规、评测器口径与规则相反/虚构事实** → `non_rule`（评测器问题），
  不打补丁，禁止虚构业务缺陷迎合评测器。

校验不变量（`lib/taxonomy.check_cluster_nature`，analyze/evidence 两侧同口径）：
rule_* 必须映射到缺陷规则本体（status=mapped）且给非空 `recommended_actions`；
non_rule/unknown 必须 `recommended_actions=[]`；conflict/harmful 的建议必须含
改/删类策略。

## 三、多视角子智能体（防动作塌缩的结构）

单提案流会自我强化近期选择（论文根因 2）；对策是**多个互补视角独立提策略候选**，
主会话做 meta agent 整合（论文药方 3 的映射）。视角定义正本：
`agents/propose-lens.md`（5 视角共享契约 + 各自必答问题）。

| 视角 | 盯什么 | 天然倾向的动作类型 |
| --- | --- | --- |
| ① rule-text 规则本体 | 矩阵/召回表/条款哪里不全、矛盾、与任务相悖 | fix / rewrite / delete |
| ② failure-chain 失败链路 | 行为链断点、最小干预点 | 精准 fix / strengthen / add |
| ③ consistency 体系一致性 | 新文本与既有规则打不打架、闭集完备性 | 消解冲突（rewrite/delete）、否决叠例外 |
| ④ adversarial 反例回归 | 归因对不对、会不会是评测器/环境问题、伤谁 | 否决 / 保守 / 不打补丁 |
| ⑤ history 历史台账 | 之前试过什么、动作分布塌缩没、欠账 | revert / 未试过的动作类型 |

设计原则：**每个视角天然偏向不同动作类型**，汇总后动作分布不会塌缩到"加"；
"不打补丁"（adversarial 判评测器问题）与"落选策略"同样是有效产出。

### 模型指派：随机一个强模型，其余 haiku

固定让某视角用强模型会把"视角差异"与"模型能力"耦合。每批用
`scripts/roll_lens_models.py` 随机指派：**恰好一个视角**用强模型（跟随主会话模型），
其余 `model: haiku`（便宜后端）。同 `--seed` 指派可复现，落盘
`lens_model_roll.json` 供审计；长期看每个视角都获得强模型覆盖，单批只多一次
强模型调用。注意：便宜模型路由须以账单/流式 `message_start` 核验
（见 memory「便宜模型子 agent 路由」），环境强制改写路由时要在实验记录里如实标注。

### 流程（编排者=主会话）

```bash
# 0. 摇模型指派（可审计）
python3 -I scripts/roll_lens_models.py --seed <optional> --out <exp>/lens_model_roll.json

# 1. 打包简报（确定性；归因 + 规则原文切片 + 保护契约 + 通过用例 + 历史材料）
python3 -I scripts/pack_propose_briefs.py <evidence_set.json|analysis_draft.json> \
    --skill-root <baseline_skill_dir> --out <exp>/briefs \
    [--attr badcase_attribution.json] [--attr-cases <dir>] \
    --cluster-ids <P?>... --extra-file references/scene-inference-strategy.md \
    --protected-contracts references/iot-contracts.md --pass-ids <file> \
    [--patch-text ...] [--proposal ...] [--ledger ...] [--rejections ...]

# 2. 并行激活 5 个视角子智能体（general-purpose；指派表决定 model: haiku 与强模型）
#    提示词 = agents/propose-lens.md 正文 + 简报路径 + 输出路径；每视角一个 JSON

# 3. 主会话整合：交叉验证 → 逐簇定性与策略选优 → EditProposal 草稿
#    （落选策略与理由写迭代日志）→ bin/ar propose 校验落盘
```

## 四、子智能体要什么信息（"只给归因分析够不够"的答案）

**不够。** `pack_propose_briefs.py` 的材料清单就是答案（实验对照见
`propose-exp-1201/`）：

| 材料 | 为什么必须 | 缺了会怎样 |
| --- | --- | --- |
| badcase 归因记录（root_cause/rule_coverage/evidence_quote） | 语义输入本体 | 无的放矢 |
| **规则原文切片**（章节映射 ±N 行 + 小文件全文；**要够完整**——实验显示漏一句 5.4 特例原句就足以翻案，大文件建议 --extra-file 整文件或加大 --window） | anchor 逐字来源；"改本体 vs 叠例外"要看见原文才能判 | 写不出 exact_unique 锚点，只能出"补个例外"级意见；切片面不全会直接扭曲定性 |
| 受保护契约（iot-contracts.md） | adversarial 知道什么不能动 | 可能建议放宽安全/确认条款 |
| 通过用例清单（pass_ids，**必须是评测 usable 通过集**，不能传 prefilter 的 pass 集——那只是"非环境问题"集，含 badcase 本身） | 回归风险估计 | 补丁伤到通过面而不知 |
| 历史材料（台账/上一轮补丁/拒绝记录） | history 视角防重复叠例外、驱动 revert | 重复犯"只加" |
| case 材料索引（trajectory/eval_result 目录） | 按需复核逐字证据 | 只能信归因转述 |

原则：**归因分析是"诊断书"，改规则需要"病历原件"（规则原文）与"用药史"（台账）**。

## 五、与现有机制的关系

- `prompts/propose-patch.md`：操作空间的提示词形态（起草人必读）；
- `prompts/failure-analysis.md`：失败性质判别口径；
- 多策略选优（SKILL.md 步骤 3）：视角候选天然是"≥2 个策略"的来源；
- 补丁台账（`references/patch-signal-design.md`）：`revert_patch` 策略与
  keep/revert 裁决衔接；台账欠账是下一轮 history 视角的输入；
- 门禁不变：多视角只改变"提案从哪来"，`propose/compile/gate` 的状态机与
  校验链不变（新增的是定性/策略字段的 fail-closed 校验）。
