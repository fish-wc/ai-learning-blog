---
name: iot-skill-autoresearch
description: >-
  为 XiaoAIClaw 技能（如 iot-control / iot-automation）提供受控、可审计的
  基于评测结果的技能优化。当用户要求分析物联网技能评测结果、读取交互轨迹文件
  `trajectory` / 评测结果文件 `eval_result`、根据评测证据生成技能 SKILL.md 或
  references 的受限补丁、运行基线与候选对比、执行反思分析和门禁判断时必须使用本技能。
  目标技能由配置 `project.target_skill` 单点指定；远程评测与部署委托配置声明的外部技能
  （如 `agent-eval-pipeline`、`claw-iot-deploy`）；问题分析直接基于规范化产物中的
  交互轨迹与配置指定评测器的评分理由，不调用 analyze-xiaoaiclaw-eval-results。
  不在 SkillOpt 项目仓库中开发适配代码，不默认修改目标技能、提交远程评测、部署或推送分支。
compatibility: "需要 Python 3.10+、Git；远程评测和部署按配置声明的外部委托技能的前置条件执行（MVP 阶段不真实调用）。不依赖 analyze-xiaoaiclaw-eval-results。"
allowed-tools: Bash(python3 *) Bash(git *) Bash(find *) Bash(ls *) Bash(cp *) Bash(mkdir *) Bash(diff *) Bash(cat *) Read Glob Grep Skill Agent
---
# 技能自动研究与优化（`AutoResearch`，精简方案 v0.12 最小闭环）

本技能是一个**技能级别的优化编排器**，不是 SkillOpt 项目仓库的代码适配层。核心循环：
**Rollout（外部执行）→ Reflect（只读反思）→ Aggregate/Select（聚簇与选择）→
Update（受限编辑）→ Evaluate（外部评测）→ Gate（门禁决定保留）**。技能（Markdown）
是可训练状态，受限编辑是学习率，门禁决定候选去留。目标技能为配置指定的**单个技能**。

## 运行时形态

SKILL.md 只保留路由；所有确定性逻辑在自包含的 `autoresearch/` Python 包内
（纯标准库；仅 YAML 配置需要 PyYAML，JSON 配置无第三方依赖），经 `bin/ar` 进入：

```bash
bin/ar run create --config config.json --run-id run-20261019-0001   # 创建 run（配置 fail-closed 校验 → created）
bin/ar snapshot --run <run_dir> --split-manifest <file>             # 冻结技能与三切分快照（→ baseline_frozen）
bin/ar analyze prepare --run <run_dir> --eval-dir <dir>             # 只读分析①：归一化 + 确定性证据包（不推进状态）
bin/ar analyze collect --run <run_dir> --draft <file>               # 只读分析②：校验 Agent 草稿并落盘 EvidenceSet（→ evidence_ready）
bin/ar propose --run <run_dir> --draft <file>                       # 校验 EditProposal 草稿并落盘（→ proposal_ready）
bin/ar compile --run <run_dir> --candidate <id>                     # 唯一锚点应用 + 候选编译 + lint（→ candidate_ready）
bin/ar compare --run <run_dir> --candidate <id> --split selection --baseline-eval <dir> --candidate-eval <dir> [--binding-proof <file>]  # 配对比较（不推进状态）
bin/ar gate --run <run_dir> --candidate <id>                        # selection 门禁（派生模式；也可用 --facts <file>）
bin/ar compare --run <run_dir> --candidate <id> --split holdout --baseline-eval <dir> --candidate-eval <dir> [--binding-proof <file>]     # gate accept 后才允许
bin/ar holdout --run <run_dir> --candidate <id>                     # holdout 判定（→ holdout_confirmed / rejected）
bin/ar stage --run <run_dir> --candidate <id>                       # 暂存（更新 best_skill → staged）
bin/ar promote --run <run_dir> --candidate <id> --apply --approval ID --expected-current-hash sha256:<hex>  # 受控发布（→ promoted）
bin/ar run show|events --run <run_dir>                              # 只读辅助
```

统一 exit code：`0` 成功；`1` 业务结论成立但不通过；`2` 契约 / 数据失败；
`3` 前置状态不满足或非法状态迁移。完整命令表见 `references/cli-contract.md`，
12 状态转移见 `references/state-transitions.md`。

已实现能力：

- **阶段 0（运行时骨架）**：run 创建与最小配置校验、技能 / 三切分快照冻结
  （`skill_manifest.json` 单技能清单 + `split_manifest.json`）、
  current_skill / best_skill / live_skill 分离的 run_state、事件日志、
  断点恢复幂等（语义哈希）、fail-closed 12 态状态机。
- **阶段 1（数据基础）**：归一化并入 `analyze prepare`（不再独立成命令）——
  evaluator 严格取自 run 配置（`evaluation.evaluator`，绝不回退为第一个
  criterion）、usable 由配置 `metrics.usable_rule`（如 `score_gte_3`）判定、
  `parse_failed` 确定性规范化、文件缺失 / JSON 损坏 / 读取失败三类质量标记、
  空评测目录 fail-closed（exit 2，不推进状态）、同目录哈希幂等复用、来源漂移
  拒绝覆盖。候选静态检查库 `autoresearch.lint.lint_candidate` 产出经
  `schemas/lint_report.schema.json` 校验的正式报告。
- **阶段 2（只读分析）**：`bin/ar analyze prepare` + `bin/ar analyze collect`
  两步完成“脚本准备证据 → Agent 起草语义分析 → 脚本校验落盘”。prepare 重验
  上游哈希链（split / skill manifest）、归一化并执行**严格 analysis 切分门禁**
  （评测目录用例集与冻结 analysis 清单精确相等，不符 exit 2 不写产物不推进
  状态），产出确定性证据包 `analysis/evidence_pack.json`：逐用例路由到七类
  确定性根因层次，评测器 `attribution_node` 只作辅助证据不参与路由；截断轨迹
  不得断言缺最终回复；证据质量与层次正交；`analysis.reflect_on_success` 决定
  成功用例是否进入反思并计入输入哈希。固定安全常量
  （`max_trace_events_per_case=200`、`unknown_on_missing_evidence=true`）在
  配置中给出不同取值时 fail-closed。Agent 起草 `analysis_draft.json`，
  collect 校验合并落盘 `analysis/evidence_set.json`（schema + 15 条语义
  一致性校验）、`evidence_index.jsonl`、`report.md`；同输入同草稿幂等复用，
  不同草稿拒绝覆盖 exit 2。**只读取 analysis 切分结果，不读取
  selection / holdout 结果。**
- **阶段 3（提出修改与候选编译）**：Agent 基于 EvidenceSet 的正式章节映射
  起草 EditProposal 草稿，`bin/ar propose --draft` 校验落盘
  （schema、`proposal_hash` 自绑定、父版本 / 证据集哈希绑定、证据引用闭合、
  预算确定性重算与 `optimization.*` 上限、整文件重写须显式开关；MVP 一次
  一候选）；`bin/ar compile --candidate` 在 `candidates/<id>/skill/` 内按
  `exact_unique` 锚点应用编辑（命中 0 / 多次、空操作候选一律 exit 2），
  lint 不过则报告落盘后 exit 2 不迁移；成功写 `skill.diff`（可查看）、
  `skill_diff_text.md`（逐修改点「修复前 / 修复后」原文对比，每候选必产的
  人读审查材料，由 compile 确定性生成）、`lint_report.json`、
  `compile_record.json`（含 `candidate_skill_hash` 与 `diff_text_ref`），
  可逐字节幂等重复编译，**不触碰当前生效技能**。
- **阶段 4（配对比较与 selection 门禁）**：候选的远程评测由外部委托流程
  完成；导出目录回到本地后 `bin/ar compare --split selection` 归一化双侧、
  严格切分门禁、usable 翻转配对比较，产出 `compare_selection.json`
  （不推进状态机）；`--binding-proof` 传入实际加载哈希证明——缺失时
  `binding.verified=false`（门禁只能 blocked），不一致 exit 2。
  `bin/ar gate --candidate` 派生模式由比较产物构建事实进行三分流：
  硬检查（绑定 / lint / 基础设施 / 评分覆盖率）不过只能 `blocked`
  （exit 2，不伪造业务结论）；候选在 selection 上**严格改善**当前版本才
  `accept`（exit 0，holdout 待确认）；证据完整但未改善即 `reject`
  （exit 1，追加 `rejections.jsonl`——拒绝也是反馈）。
- **阶段 5（holdout 泛化确认与受控发布）**：gate accept 后才允许
  `bin/ar compare --split holdout`；`bin/ar holdout --candidate` 消费
  `compare_holdout.json`——confirmed → `holdout_confirmed`，regressed →
  `rejected`（exit 1，入拒绝记录）。`bin/ar stage` 要求 gate accept +
  holdout confirmed，把候选记为 best_skill（current / live 不变，
  三者分离）。`bin/ar promote --apply` 在审批 ID + 当前生效哈希校验 +
  磁盘漂移检查 + 候选哈希匹配 + 内部环境锁的完整守卫链下，先备份核验
  再逐文件原子写入候选内容（写后校验失败自动从备份恢复并 blocked），
  成功写 promotion 回执（`mode=applied`、`applied=true`、`backup_ref`、
  `rollback_pointer`）并把 live_skill 更新为候选哈希——**`--apply`
  与人工审批缺一不可，没有自动生产发布**。

## 术语说明

本文中的英文主要有两类：一类是为了与外部工具、文件字段和接口保持一致的机器名称；另一类是项目方法名。
除代码字段、状态值、文件名、目录名和外部技能名称外，正文优先使用中文。首次出现的常用术语约定如下：

- **技能**：可被 Agent 调用的一组 Markdown 指令、参考文档和辅助资源。
- **评测用例（case）**：一条待执行、待评分的输入样本。
- **交互轨迹（trajectory）**：一次执行过程中产生的消息、工具调用、工具结果和最终回复的完整记录。
- **评测器 `evaluator`**：根据执行结果打分并给出评分理由的程序。
- **评测配置（`recipe`）**：固定数据集、评测器、模型、环境、设备和数据切分的一组参数。
- **静态检查（`lint`）**：不运行远程任务，只检查候选文件结构、引用、受保护契约和敏感信息。
- **差异（`diff`）**：基线版本与候选版本之间的文件变化。
- **哈希（`hash`）**：用于确认评测或发布时实际使用了哪个文件版本的摘要值。
- **分析切分（`analysis`）**：只读反思使用的切分（反思只基于当前生效版本的失败）。
- **选择切分（`selection`）**：候选门禁比较使用的切分。
- **留出切分（`holdout`）**：不参与候选生成、只在 selection 资格满足后用于泛化确认的切分。
- **外部运行条件（`infra`）**：评测流水线、部署、下载、工具服务等外部运行条件；基础设施失败不等于技能失败。
- **数据结构定义（`schema`）**：约束工具参数、文件内容或交换对象字段和类型的结构定义。
- **根因（`root cause`）**：导致当前失败的主要原因，而不是表面的低分现象。
- **失败簇（`failure cluster`）**：共享一个根因或一组相近表现的失败用例集合。
- **受限补丁（`bounded patch`）**：只修改明确文件、明确锚点和有限行数的候选变更。
- **完整重写（`full rewrite`）**：替换整个技能文件的变更方式，默认禁止使用。

常用工程术语（首次出现时保留机器名称并给出中文含义）：

- **代理程序（`Agent`）**：执行任务、调用工具并返回结果的智能程序。
- **基线版本（`baseline`）**：用于与候选版本比较的当前技能版本。
- **候选版本（`candidate`）**：根据评测证据生成、尚未成为当前生效版本的技能副本。
- **当前技能（`current_skill`）**：本轮比较对象（rollout 使用的技能版本）。
- **最优技能（`best_skill`）**：选择切分上通过门禁的候选；只有 stage 才更新。
- **生效技能（`live_skill`）**：当前真实生效的版本；只有 `promote --apply` 受控发布成功后才变化。
- **评分理由（`reasoning`）**：评测器对当前用例给出的文字解释。
- **运行环境（`runtime`）**：实际执行技能、模型和工具的运行环境。
- **数据切分（`split`）**：把评测用例划分为 analysis / selection / holdout 的方式。
- **执行证据（`execution evidence`）**：证明工具确实完成了动作的工具结果或界面证据。
- **文件摘要（SHA-256）**：由文件内容计算出的固定长度摘要，用于核对版本是否一致。

以下名称必须保留为实现契约，但首次看到时按上述中文含义理解：`candidate_id`（候选版本标识）、
`run_id`（本地运行标识）、`availability_rate`（可用率）、`GateDecision`（门禁决策对象）、
`UID`（设备标识）以及配置声明的外部委托技能名称（外部调用名称，必须保留原文）。

## 目标与边界

### 允许做的事

- 读取配置指定的目标技能包：`SKILL.md` 及其 `references/`。
- 读取并归一化评测导出的 `eval_result.json`、`trajectory.json` 与汇总 CSV。
- 识别技能规则盲区、规则空转、规则矛盾、路由问题，并区分工具、运行环境、数据、评测器和评测流水线问题。
- 生成小范围、带证据引用的受限候选补丁或完整候选文件（阶段 3）。
- 对候选版本做静态契约检查、引用检查、差异检查和本地对比分析。
- 生成基线 / 候选对比材料、门禁决策（`GateDecision`）、暂存记录和回滚材料。

### 默认不做的事

- 不修改 `/home/cl/data/projects/SkillOpt` 中的代码。
- 不默认修改目标技能的当前生效文件（只有 `promote --apply` 在审批、哈希校验、
  环境锁与备份核验全部通过后才写入，且自动留备份与回滚指针）。
- 不默认提交（`commit`）、推送（`push`）、部署、提交远程评测任务或覆盖任何环境。
- **不调用 `analyze-xiaoaiclaw-eval-results`**：问题分析直接基于规范化产物中的
  交互轨迹引用、配置指定评测器的评分与评分理由、以及与用例绑定的数据质量信息；
  缺失证据表示为 `unknown` 或数据质量标记，不得据此生成高置信度优化候选。
- 不把工具、运行环境、数据集、评测器和网络故障强行改写成技能规则。
- 不把完整交互轨迹直接全部放入模型上下文；优先使用脚本提取摘要，再按用例加载原始轨迹。
- 不读取 selection / holdout 切分结果做反思（严格切分隔离）；holdout 不参与候选生成。

## 触发后的第一步：解析模式和目标

先从用户输入解析：

1. **目标技能**：配置 `project.target_skill` 指向的单个技能目录（含 `SKILL.md`）。
   2.**运行阶段**：
   - 只读分析现有评测结果（analyze prepare / collect）；
   - 生成候选修改方案（propose / compile）与候选配对比较（compare）；
   - 门禁判定（gate）、holdout 泛化确认（holdout）、暂存（stage）、 受控发布（promote --apply）。
2. **输入**：评测目录、目标技能路径、冻结切分清单、门禁事实，或自然语言需求。
3. **副作用权限**：没有明确要求“提交评测 / 部署 / 推送 / 写入”时，按只读处理。

## 强制安全规则

- **先建立版本快照再分析**：读取目标技能前，冻结文件清单和 SHA-256（`bin/ar snapshot`）。
- **先看交互轨迹再下结论**：评测器评分理由是重要证据，但根因必须能回到交互轨迹、工具结果、最终输出或数据质量记录。
- **候选版本隔离**：所有生成内容写入独立运行产物目录，不在目标技能目录原地生成候选。
- **最小变更**：一轮候选只解决一个共同根因，受 `optimization.max_edits_per_candidate` 与 `max_changed_chars` 约束（编辑预算即学习率）。
- **切分隔离**：反思只读 analysis 切分；候选门禁只用 selection；holdout 只在 selection 资格满足后用于泛化确认，绝不参与候选生成。
- **门禁不伪造结论**：证据或环境不完整一律 `blocked`，不得改写成业务拒绝；证据完整但未改善即 `reject`，并写入 `rejections.jsonl` 供后续反思。
- **受控发布前确认**：promote 必须显式提供 `--apply`、审批 ID 与当前生效文件哈希 （`--approval`、`--expected-current-hash`），哈希漂移立即默认阻断；写入前先完整备份并核验，写后校验失败自动从备份恢复并阻断。
- **不泄漏敏感信息**：报告和候选版本中不得复制真实账号、令牌、设备私有标识， 只保留脱敏引用和哈希。

## 标准工作流

### 步骤 0：创建 run 并冻结实验快照

```bash
bin/ar run create --config <config.json|yaml> --run-id <run_id>
bin/ar snapshot --run <run_dir> --split-manifest <split_manifest.json>
```

`run create` 在写入任何产物前校验最小配置（fail-closed）：目标技能、评测配置、
三切分引用、usable 规则、编辑预算、反思口径、门禁阈值；配置模板见
`config.example.yaml`。`snapshot` 冻结目标技能清单（`skill_manifest.json`，
文件哈希）与数据切分清单（`split_manifest.json`，三切分互斥校验），并把
current_skill / live_skill 冻结为基线（best_skill 为空，尚无候选通过门禁）。

### 步骤 1：准备基线评测结果

优先读取用户提供的已有评测目录。没有基线结果时：只做分析则提示用户提供结果目录；
用户明确要求执行远程评测时，按配置声明的外部委托技能执行（MVP 不在本技能内
实现提交 / 监控 / 导出，不重复造轮子）。

### 步骤 2：只读分析（归一化 + 证据包 + 草稿落盘）

正式入口（唯一，`baseline_frozen → evidence_ready`）：

```bash
bin/ar analyze prepare --run <run_dir> --eval-dir <baseline_eval_dir>
# Agent 基于 analysis/evidence_pack.json 起草 analysis_draft.json
bin/ar analyze collect --run <run_dir> --draft <analysis_draft.json>
```

prepare（确定性，不推进状态）：重验上游哈希链 → 归一化（evaluator 严格取自
配置、usable 由 `metrics.usable_rule` 判定、`parse_failed` 规范化、三类读取
质量标记、空目录 fail-closed）→ **严格 analysis 切分门禁**（评测目录用例集与
冻结 analysis 清单精确相等，多 / 少 / 错位即 exit 2）→ 逐用例路由到七类
确定性根因层次（`evaluator` / `tool` / `orchestration` / `final_reply` /
`infrastructure` / `none` / `unknown`），产出 `analysis/evidence_pack.json`。

Agent 起草 `analysis_draft.json`（`schemas/analysis_draft.schema.json`）：
只引用 `eligible_for_reflection=true` 的用例；证据引用闭环；章节映射精确命中冻结 `skill_sections`（无法映射显式 `unknown`）；一个用例只属一个模式，
成员归属双向一致；证据不足保持 `unknown`，不与轨迹事实对抗（确定性优先，
分歧由 collect 记入 `conflicts[]`）。每个失败模式必填 `failure_nature`
（`rule_gap`/`rule_incomplete`/`rule_conflict`/`rule_weak`/`rule_harmful`/
`non_rule`/`unknown`）与 `recommended_actions`（建议补丁策略；判别口径见
`prompts/failure-analysis.md`）——rule_* 必须映射到缺陷规则本体，conflict/harmful
的建议必须含改/删类，non_rule/unknown 不给建议（不打技能补丁）；该定性随簇传入
EvidenceSet 并由 `propose` 核对编辑定性。逐用例语义归因可按
「badcase 逐 case 归因分析（子智能体并行）」一节由便宜模型子智能体并行完成，
归因结果作为起草 `analysis_draft.json` 的语义输入。

collect 重验上游链路与输入哈希 → 校验草稿 → 合并落盘
`analysis/evidence_set.json`（schema + 15 条语义一致性校验）、
`evidence_index.jsonl`、`report.md`。**不调用
`analyze-xiaoaiclaw-eval-results`**；本技能不维护第二套问题分类体系。

### 步骤 3：生成候选（propose / compile）

```bash
# Agent 基于 analysis/evidence_set.json 起草 EditProposal（多编辑、证据引用闭合、预算声明）
bin/ar propose --run <run_dir> --draft <edit_proposal_draft.json>
bin/ar compile --run <run_dir> --candidate <candidate_id>
```

**补丁动作类型与多策略选优**（人工复盘强化，起草前必读）：

- **两层操作空间**（设计正本 `references/propose-design.md`，口径唯一
  `autoresearch/lib/taxonomy.py`）：第 1 层补丁策略 `patch_strategy`（`add_rule` 补缺 /
  `fix_rule` 修规则本体 / `rewrite_rule` 改写 / `strengthen_rule` 收紧 /
  `delete_rule` 删除 / `revert_patch` 撤销）说明修复意图；第 2 层文本操作
  `operation`（`replace` / `insert_after` / `insert_before` / `delete`）只是机制。
  按证据簇的失败性质 `failure_nature`（`rule_gap` / `rule_incomplete` /
  `rule_conflict` / `rule_weak` / `rule_harmful` / `non_rule` / `unknown`）
  选策略：gap→add；incomplete→**fix（改本体）**；conflict→rewrite/delete/fix；
  weak→strengthen；harmful→rewrite/delete；**non_rule→不打技能补丁**。
- **禁止默认"只增不删不改"**。规则设计缺陷（自相矛盾、场景矩阵/召回表包含不全、
  规则不可执行）应优先**在缺陷规则本体上修改或删除**；在别处叠加例外条款、
  与既有规则（如"严格遵循矩阵"）互相打架的补丁不合格。"Agent 严格遵守了规则
  但结果不对、评测器批评得有道理"= 规则本身有问题（`rule_incomplete`/`rule_conflict`），
  **改规则，不加约束**。`propose` 对 `rule_conflict`/`rule_harmful` 配 `add_rule`
  直接 exit 2，对全新增提案打印软提醒。
- 起草前必须枚举 **≥2 个候选修复策略**（至少含一个"改/删"方案，如：修正矩阵闭集 /
  删除冲突条款 / 新增例外分支），逐个检查与既有规则体系的一致性后选优；
  落选策略与选择理由写进迭代日志，选中策略的取舍写入 `hypothesis` / `risk`。
  多策略候选优先来自「propose 多视角子智能体」一节的并行视角。
- 补丁评价标准是"根因是否被消除、规则体系是否自洽"，不是"评测器是否满意"；
  为迎合评测器错误口径而让 Agent 偏离技能规则的补丁是错误补丁，发现即在下一轮 revert。
- `propose`（`evidence_ready → proposal_ready`）：校验 schema、`proposal_hash`
  自绑定、`parent_skill_hash` == current_skill、`analysis_input_hash` == 证据集、
  证据引用闭合（提案级与逐编辑级）、预算声明 == 确定性重算且不超
  `optimization.max_edits_per_candidate` / `max_changed_chars`；整文件重写须配置
  `optimization.allow_full_rewrite`；MVP 一次只优化一个候选。落盘
  `proposals/<candidate_id>/edit_proposal.json`。
- `compile`（`proposal_ready → candidate_ready`）：在
  `candidates/<candidate_id>/skill/` 内按 `exact_unique` 锚点应用编辑
  （命中 0 次 / 多次 / 空操作候选一律 exit 2，不触碰当前生效技能）→ lint
  （不过则 lint_report 落盘后 exit 2，不迁移）→ 写 `skill.diff` /
  `skill_diff_text.md` / `lint_report.json` / `compile_record.json`
  （`candidate_skill_hash`）。
  候选可查看 diff（机器向）与修复前后原文对比（人读审查），可重复编译
  （逐字节幂等）、候选目录漂移 fail-closed。

### 步骤 4：远程评测与配对比较（compare）

候选的远程评测按配置声明的外部委托技能执行（本技能不重新实现；委托边界见
`references/agent-eval-integration.md`——实际加载技能哈希证明是结果进入
门禁的前置条件，部署回执不能充当加载证明）。**测试节奏优先走「大迭代-小迭代」**
（见「大迭代-小迭代测试节奏」一节）：小迭代用 `scripts/build_mini_set.py` 装配
mini 集快反验证补丁面，收敛后大迭代全量跑一次进 compare/gate/holdout 出最终结论。
导出目录回到本地后：

```bash
bin/ar compare --run <run_dir> --candidate <id> --split selection \
    --baseline-eval <dir> --candidate-eval <dir> [--binding-proof <proof.json>]
```

归一化双侧评测目录 → 严格切分门禁（用例集 ≠ 冻结切分即 exit 2）→ usable
翻转配对比较（wins / losses / ties / unknown）→ 写
`candidates/<id>/compare_selection.json` 与双侧 normalized 产物（**不推进
状态机**）。`--binding-proof` 缺失时 `binding.verified=false`（prescreen
硬检查不过）；证明哈希与候选不一致 exit 2；候选目录哈希漂移 exit 2。

### 步骤 5：门禁判定（gate）与 holdout 泛化确认

```bash
bin/ar gate --run <run_dir> --candidate <id>     # 派生模式：消费 compare_selection.json
bin/ar compare --run <run_dir> --candidate <id> --split holdout \
    --baseline-eval <dir> --candidate-eval <dir> [--binding-proof <proof.json>]
bin/ar holdout --run <run_dir> --candidate <id>
```

gate 决策表（详见 `references/gate-policy.md`）：

| 条件                                                                                                                                                        | action      | exit |
| ----------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------- | ---- |
| 绑定未验证 / lint 未过 / 基础设施失败（`block_on_infra_failure`）/ 覆盖率不足                                                                             | `blocked` | 2    |
| 硬检查全过，且可用率严格改善（`availability_delta > 0` 且 ≥ `min_availability_delta`）、配对净胜 ≥ `min_paired_net_wins`（派生模式 holdout 待确认） | `accept`  | 0    |
| 硬检查全过，但未改善当前版本                                                                                                                                | `reject`  | 1    |

`reject` 追加 `rejections.jsonl`（同语义记录去重）；正式决策禁止覆盖
（语义哈希不一致 exit 2，重判前先人工归档旧决策）；`blocked` 补齐事实后
`resume` 回到 `candidate_ready` 再重判。`--facts <file>` 人工事实文件模式
保留（字段契约 `gate.py:FACTS_SCHEMA`），常规流程用 `--candidate` 派生模式。

holdout 只在 gate accept（`gated`）后允许运行：`compare --split holdout`
产出 `compare_holdout.json`（`holdout_regressed` = availability_delta < 0
或配对净胜 < 0），`holdout` 命令写正式判定
`candidates/<id>/holdout_decision.json`——confirmed → `holdout_confirmed`
（exit 0）；regressed → `rejected`（exit 1，入 `rejections.jsonl`）。
**holdout 不参与候选生成。**

### 步骤 5.5：补丁信号验证与 keep/revert 裁决（多轮迭代）

候选评测结果回来后（步骤 4 的双侧导出目录就绪），执行「补丁信号验证与
补丁台账」一节的三步：逐 case 判定修复是补丁机制之功还是环境/噪声 →
逐 edit 裁决 keep / keep_with_rework / revert / reconsider / unverified →
写判决书 `patch_effect_report.md` 并追加 `patch_ledger.jsonl`。
裁决影响是否进入步骤 6、以及下一轮是否携带 revert 编辑。

### 步骤 6：暂存与受控发布（stage / promote --apply）

```bash
bin/ar stage   --run <run_dir> --candidate <id>
bin/ar promote --run <run_dir> --candidate <id> --apply --approval <id> \
    --expected-current-hash sha256:<hex>
```

- `stage`：要求 `holdout_confirmed` + gate action == `accept` + holdout
  action == `confirmed`；写 `staging/<candidate_id>/stage_record.json`，
  best_skill 更新为该候选（current / live 不变）；
- `promote`：守卫链依次为 best 匹配 → `--apply` → `--approval` →
  `--expected-current-hash` 与 `live_skill.skill_hash` 一致 → 磁盘现哈希无漂移 → 候选目录哈希 == best → 内部环境锁（按 `evaluation.publish_env` 串行化）；任一守卫失败即迁移 `blocked`（exit 2，不自动重试，修复后
  `resume`）。通过后先完整备份 live 技能并核验
  （`staging/<candidate_id>/backup/`），再逐文件原子写入候选内容；写后校验
  失败自动从备份恢复并 `blocked`。成功写
  `staging/<candidate_id>/promotion_receipt.json`（`mode=applied`、
  `applied=true`、`backup_ref`、`rollback_pointer`——回滚所需的全部材料），
  **live_skill 更新为候选哈希**。`--apply` 与人工审批缺一不可。

## badcase 逐 case 归因分析（子智能体并行）

目的：逐 case 语义归因由便宜模型子智能体并行完成，主会话只做编排与汇总，
显著降低主模型成本。

### 子智能体调用方式（零配置）

1. 以 `general-purpose` 类型激活子智能体，把 `agents/case-analyst.md`
   frontmatter 之后的正文整体作为提示词主体，调用时传 **`model: haiku`**
   （由环境的 haiku 映射决定便宜后端，如 deepseek-v4.1-flash）；
2. 任务简报必须给出：case 材料目录（`eval_result.json` / `trajectory.json`）、
   可选技能规则文档目录（iot-control / iot-automation 的 SKILL.md、references）、
   输出 JSON 文件路径（`<out_dir>/cases/<case_id>.json`）；
3. 批量逐 case 并行激活（建议每批 ≤ 8），**每个子智能体只分析一个 case**；
   子智能体输出契约（四分类归因 JSON）以 `agents/case-analyst.md` 为准，
   不要改字段名或分类枚举。

### 流程

```bash
# a. 初筛（0 LLM 成本）：确定性剔除环境硬信号 case（故障话术/评测缺失/平台崩溃签名）
python3 -I scripts/prefilter_env.py <case_root> <case_id> [<case_id> ...] --out <out_dir>/prefilter_result.json

# b. 逐 case 子智能体分析（主会话按上述调用方式并行激活，产物落 <out_dir>/cases/<case_id>.json）

# c. 聚合（确定性）
python3 -I scripts/aggregate_case_analysis.py <out_dir>/cases <out_dir>/prefilter_result.json <out_dir>
# → <out_dir>/badcase_attribution.json（逐 case 记录 + 四分类分桶 + 统计 + 校验告警）
```

汇总报告（聚簇、机制链、补丁靶点）由主会话基于 `badcase_attribution.json`
与逐 case 原文撰写，不放进确定性脚本。归因判定优先级与四分类判别规则
（误路由 / 业务问题 / 评测器问题 / 环境问题，含「敢质疑评测器」纪律）见
`agents/case-analyst.md`，人工经验固化在其中，是唯一口径。

### 与 analyze 阶段的关系

逐 case 归因（尤其 ②业务问题）是 `analyze collect`
起草 `analysis_draft.json` 的语义输入：`primary_category` 供失败模式
（`patterns`）聚簇参考，`root_cause` / `rule_coverage` / `evidence_quote`
供 `defects.statement` 与证据引用。草稿仍须满足
`schemas/analysis_draft.schema.json` 的引用闭环与章节映射要求（证据引用
只指向证据包内的用例；章节映射无法精确命中冻结 `skill_sections` 时显式
`status=unknown`，不得猜测）。

## propose 多视角子智能体（策略候选并行）

目的：单一提案流会自我强化"只加不减"（动作空间塌缩）。对策是 5 个互补视角
**独立**提补丁策略候选，主会话整合成 EditProposal（meta agent 角色）。
设计正本见 `references/propose-design.md`；视角定义正本 `agents/propose-lens.md`。

### 视角与模型指派

- 5 视角：`rule-text`（规则本体缺陷）/ `failure-chain`（行为链断点与最小干预）/
  `consistency`（体系一致性、否决叠例外）/ `adversarial`（反例回归、敢质疑评测器）/
  `history`（台账欠账与动作分布）。每个视角天然偏向不同动作类型，防分布塌缩。
- 模型指派**随机**：每批运行 `scripts/roll_lens_models.py`（可 `--seed` 复现），
  恰好一个视角用强模型（跟随主会话模型），其余 `model: haiku`；指派表落盘
  `lens_model_roll.json` 供审计。便宜路由须以账单/流式 `message_start` 核验。

### 流程

```bash
# a. 摇模型指派（0 LLM 成本）
python3 -I scripts/roll_lens_models.py [--seed N] --out <exp_dir>/lens_model_roll.json

# b. 打包简报（0 LLM 成本；归因记录 + 规则原文切片 + 受保护契约 + 通过用例 + 历史材料）
python3 -I scripts/pack_propose_briefs.py <evidence_set.json|analysis_draft.json> \
    --skill-root <baseline_skill_root> --out <exp_dir>/briefs \
    [--attr badcase_attribution.json] [--attr-cases <dir>] \
    --cluster-ids <id> [<id> ...] [--extra-file references/scene-inference-strategy.md] \
    --protected-contracts references/iot-contracts.md [--pass-ids <file>] \
    [--patch-text <skill_diff_text.md>] [--proposal <edit_proposal.json>] \
    [--ledger <patch_ledger.jsonl>] [--rejections <rejections.jsonl>]

# c. 并行激活 5 个视角子智能体（general-purpose；提示词 = agents/propose-lens.md 正文
#    + 简报路径 + 输出 JSON 路径；model 按 roll 指派：1 个强模型 + 4 个 haiku）
#    产物：<exp_dir>/briefs/../lens-outputs/lens-<视角>.json

# d. 主会话整合（meta agent）：交叉验证逐 case 定性 → 逐簇策略选优（≥2 策略，
#    含改/删；落选写迭代日志）→ 起草 EditProposal（patch_strategy/failure_nature
#    逐 edit）→ bin/ar propose 校验落盘
```

**子智能体信息清单**（"只给归因分析够不够"→不够，见 propose-design.md §4）：
归因记录之外必须给规则原文切片（anchor 来源）、受保护契约、通过用例清单、
历史台账/上一轮补丁；`pack_propose_briefs.py` 是该清单的唯一装配口径，
另产出 `brief-attribution-only.md` 消融对照（测"仅归因"能走多远）。

## 补丁信号验证与补丁台账（子智能体并行）

目的：评测器只给分数不给因果——修复可能是补丁机制生效、环境恢复或噪声翻转。
本环节用便宜模型子智能体逐 case 判定**修复是不是补丁之功**，按 edit 做
keep / revert 裁决并把欠账写入跨轮台账，驱动下一轮（含撤销补丁）。
设计正本见 `references/patch-signal-design.md`。

### 文档定位（假设书 ↔ 判决书 ↔ 台账）

- `candidates/<id>/skill_diff_text.md`（compile 确定性生成）= **补丁假设书**：
  逐 edit 修复前/后原文 + 根因 + 预期（hypothesis）——本环节验证的"声明"；
- `candidates/<id>/patch_effect/patch_effect_report.md`（主会话撰写）=
  **验证判决书**：逐 edit 机制验证结论 + keep/revert 裁决 + 证据链；
- `<artifact_root>/patch_ledger.jsonl`（聚合脚本 `--ledger` 追加）= 跨轮台账：
  声明 → 判决 → 动作 → 下轮欠账，**下一轮 propose 前必读**。
  三者以 `edit_id` 为连接键。

### 流程

```bash
# a. 初筛（0 LLM 成本）：翻转方向 + 环境硬信号自动标注 + 分析集确定
#    分析集默认=全量翻转面（靶点∪回归∪修复例，覆盖机制溢出受益例）；
#    --tier1-only 收窄为 靶点∪回归（预算受限时）
python3 -I scripts/prefilter_patch_effect.py <baseline_eval> <candidate_eval> \
    --proposal <edit_proposal.json> --out <out_dir>/prefilter_result.json

# b. 逐 case 子智能体（调用方式同 badcase 归因：general-purpose + model: haiku，
#    把 agents/patch-effect-analyst.md frontmatter 之后正文作为提示词主体，
#    简报给出双侧材料目录、该 case 涉及 edit 的修复前/后原文+预期、翻转方向、
#    输出 JSON 路径 <out_dir>/cases/<case_id>.json；每批 ≤8，每 agent 只分析一例）

# c. 聚合与台账（确定性）
python3 -I scripts/aggregate_patch_effect.py <out_dir>/cases \
    <out_dir>/prefilter_result.json <edit_proposal.json> <out_dir> \
    --ledger <artifact_root>/patch_ledger.jsonl
# → <out_dir>/patch_effects.json（逐 case 判决 + 逐 edit 裁决表）
```

`patch_effect` 八分类（判定规则与优先级以 `agents/patch-effect-analyst.md`
为唯一口径）：`patch_fixed` / `patch_harm` / `patch_ineffective` / `patch_miss`
/ `env_fixed` / `env_harm` / `noise_flip` / `undetermined`。
**机制证据是补丁类判定的门槛**：判 patch_* 必须逐字指认候选轨迹里补丁规则
被触发的证据；无机制证据的修复不得记补丁之功。

### 逐 edit 裁决表（默认，阈值可调）

| 信号组合                            | 裁决                 | 下轮动作                                                   |
| ----------------------------------- | -------------------- | ---------------------------------------------------------- |
| patch_harm>0                        | `revert`           | 撤销该 edit（revert 编辑）；harm≥2 或全面掉点→部署层回滚 |
| patch_fixed>0 且 miss+ineffective=0 | `keep`             | 无                                                         |
| patch_fixed>0 且 miss+ineffective>0 | `keep_with_rework` | 保留 + 改写欠账入台账                                      |
| patch_fixed=0 且 miss+ineffective>0 | `revert`           | 撤销或重设计                                               |
| patch_fixed=0 且 env_fixed+noise>0  | `reconsider`       | 下轮复测一次，仍无机制证据则撤销                           |
| 无信号                              | `unverified`       | 保留下轮观察                                               |

revert 编辑写法：下一轮 EditProposal 中 `operation=replace`、
`anchor=补丁后原文`、`content=补丁前原文`，`root_cause` 标注
`revert:edit-XXXX@<run_id>:<裁决理由>`；证据引用闭合到**新 run** 的
EvidenceSet（台账引用写进 root_cause）。应急可走部署层整体回滚。

### 与门禁、与 analyze 阶段的关系

- gate/holdout 是统计口径（小样本噪声大），补丁信号是机制口径；
  keep/revert 裁决以**机制信号为主、全量配对为辅、gate/holdout 作参考**，
  不替代门禁决策本身（状态机不变）；
- 补丁信号材料（评测对比）**不回流**本轮 analyze（避免评估泄漏）；
  台账欠账只作为**下一轮** analyze/propose 的输入。

## 大迭代-小迭代测试节奏（小样本快反与全量收敛）

目的：全量评测反复跑对**稳定 goodcase 是纯成本**（不携带新奖励信号），部署测试环节
改为「小迭代快反 → 大迭代收敛」两级节奏。设计正本 `references/iteration-cadence.md`。

### 小迭代（mini 集快反）

- **mini 集构成**（`scripts/build_mini_set.py` 确定性采样，manifest 留痕可复现）：
  1. 业务类待修 badcase **全量**（本轮在修/在验证的失败簇成员与遗留业务 badcase）；
  2. 环境类 badcase **少量**（默认 4；环境对照面，防"环境恢复"冒充补丁之功）；
  3. goodcase **少量**（默认 6；回归护栏，**优先与补丁面同场景/同规则域**的稳定通过例，
     防"为修 badcase 打翻 goodcase"）。
- **提交**：mini 集 jsonl 上传评测平台后按与全量一致的参数提交（agent-eval 委托见
  `references/agent-eval-integration.md` 与 `references/iteration-cadence.md` §2.2），
  6-10 例规模约 15 分钟级出结果。缺失原始记录的 case 进 `missing_records` 清单，
  禁止静默丢弃——补记录池或对该面改用全量兜底。
- **用途**：步骤 5.5 补丁信号验证先行（机制判定、keep/revert 裁决）、翻转面回归甄别、
  连续小修（keep→下一小修；revert→回滚再修）。
- **硬边界**：**mini 不进形式门禁**——compare/gate/holdout 的切分门禁只认冻结三切分的
  全量导出（mini 集 case 集合 ≠ 冻结切分，进 compare 必然 fail-closed）；mini 的
  分数/可用率是快反信号，**不得当作大迭代的统计结论**，报告须标注口径。

### 大迭代（全量收敛）

- **进入条件**（满足其一）：① 业务类待修 badcase 清空/收敛；② 小迭代连续 2 轮无新增
  可修面（信号饱和）；③ 人工要求出结论。
- **执行**：全量评测一次（与基线同口径）→ 步骤 4/5 的 compare/gate/holdout 形式门禁
  （基线漂移约定照旧）→ 用全量翻转面复核小迭代的补丁信号裁决。
- **结论**：大迭代的全量结果是**该大迭代内所有补丁的最终结论**；小迭代信号只作机制
  证据与过程记录。一个大迭代 = 若干小迭代 + 一次全量收敛，即完成整个流程。
- **最终报告（大迭代结束必出）**：`scripts/render_patch_summary.py` 汇总**补丁总览**，
  必含：① 逐 edit 修复前/修复后**原文逐字引用**（来源 edit_proposal/skill_diff_text）；
  ② 每个补丁**为修复的靶点**（失败簇 + case_id + 症状）；③ **是否成功解决靶点**
  （patch_effect 判决 + 机制证据 + 分数变化）；④ **有没有负面影响**（patch_harm 计数
  + 回归甄别 + 预案风险是否兑现）；⑤ 未打补丁的否决方向与理由。面向人工评审：
    仅凭报告即可理解"为什么打、打好了没有、伤没伤别的"。

## 当前评测效果口径

当前只关注**可用率**，不关注效率指标：

```text
usable(case) = score(case) 满足配置 usable_rule（当前示例 score >= 3）
availability_rate = usable_cases / all_cases
scored_availability_rate = usable_scored_cases / scored_cases
```

- usable 阈值由 run 配置 `metrics.usable_rule` 冻结，不硬编码；
- 主指标使用全部评测用例作为分母；缺失分数、远程失败、取消和导出不完整的
  用例记为不可用，并在 `quality_flags` 中单独报告；
- `scored_coverage = scored_cases / all_cases` 作为门禁硬检查（`gate.min_scored_coverage`），区分业务效果与评测数据质量；
- 步骤数、轮次数、工具调用次数、延迟、令牌数只保留为轨迹诊断字段， 不参与优化目标、候选排序或门禁。

## 输出格式

每次运行结束必须报告：

1. 阶段、目标技能、输入和实验目录；
2. current / best / live 技能引用与哈希；
3. 数据质量和样本分母（含 `quality_flags` 统计）；
4. 主要失败簇、轨迹事实和配置指定评测器的评分理由；
5. 门禁决策（`GateDecision`）及其理由，holdout 判定（confirmed / regressed / 待确认），拒绝时指向 `rejections.jsonl`；
6. 补丁信号裁决（若执行）：逐 edit 的 keep / keep_with_rework / revert / reconsider / unverified 与机制证据摘要，指向 `patch_effect_report.md` 与台账新增行；
7. 下一步是 `accept`（具备 holdout 资格）、holdout confirmed（可暂存）、`reject`（终态）、`blocked`（补齐事实后 resume）还是需要用户确认；
8. 明确说明未执行的副作用；
9. 大迭代结束时的**补丁总览报告**（`scripts/render_patch_summary.py` 汇总）：逐 edit
   修复前/修复后原文引用、为修复的靶点、是否解决靶点、有没有负面影响、否决方向。

## 随附资源

- `references/cli-contract.md`：`bin/ar` 命令表、前置 / 后置状态与统一 exit code。
- `references/state-transitions.md`：12 状态转移表。
- `references/workflow.md`：主链路导览与失败处理。
- `references/gate-policy.md`：门禁决策表、阈值语义、拒绝记录规则。
- `references/artifact-layout.md`：run 目录和产物命名约定。
- `references/agent-eval-integration.md`：外部评测 / 部署委托边界（远程执行由外部流程完成；`compare --binding-proof` 实际加载哈希证明、外部专用分析禁用契约）。
- `references/skill-publish-delegate.md`：发布委托 SOP（小爱 skill 管理平台 MCP：上传版本 → 发布到每候选独立环境ID；发布回执契约、平台约束清单与待实测项）。
- `references/iot-contracts.md`：物联网目标技能的受保护契约与回归维度（领域示例）。
- `schemas/*.json`：run_state、技能 / 切分清单、归一化产物、lint 报告、证据包 / EvidenceSet、分析草稿、门禁决策等正式结构定义。
- `bin/ar`：全部确定性操作的唯一入口。
- `agents/case-analyst.md`：逐 case badcase 归因子智能体定义正本（含四分类判定规则、
  「敢质疑评测器」纪律与输出契约；注册方式见「badcase 逐 case 归因分析」一节）。
- `agents/patch-effect-analyst.md`：逐 case 补丁信号归因子智能体定义正本（含 patch_effect 八分类判定规则与输出契约；注册方式见「补丁信号验证与补丁台账」一节）。
- `agents/propose-lens.md`：propose 多视角子智能体定义正本（5 视角、操作空间、输出契约；注册方式见「propose 多视角子智能体」一节）。
- `scripts/prefilter_env.py` / `scripts/aggregate_case_analysis.py`：badcase 归因的确定性辅助（初筛 / 聚合），不属于 bin/ar 状态机、不写 run 产物。
- `scripts/prefilter_patch_effect.py` / `scripts/aggregate_patch_effect.py`：补丁信号验证的确定性辅助（翻转方向/环境初筛 / 逐 edit 裁决与台账），同样不属于 bin/ar 状态机。
- `scripts/build_mini_set.py`：大迭代-小迭代节奏的 mini 集确定性采样器（业务 badcase 全量 + 环境对照面 + goodcase 回归护栏，manifest 留痕），不属于 bin/ar 状态机。
- `scripts/render_patch_summary.py`：大迭代结束的补丁总览报告渲染器（逐 edit 原文引用、靶点、解决与否、负面影响），不属于 bin/ar 状态机。
- `scripts/roll_lens_models.py` / `scripts/pack_propose_briefs.py`：propose 多视角的确定性辅助（强模型随机指派 / 视角简报装配与消融对照），不属于 bin/ar 状态机。
- `references/patch-signal-design.md`：补丁信号验证与补丁台账的设计正本（判定口径、裁决表、revert 机制、飞轮全流程）。
- `references/iteration-cadence.md`：大迭代-小迭代测试节奏设计正本（mini 集采样策略、快反用途与硬边界、大迭代收敛条件、最终报告契约）。
- `references/propose-design.md`：propose 环节设计正本（两层操作空间、失败性质定性、多视角子智能体与信息清单）。
- `scripts/`：其余为薄兼容包装器（解析旧参数、打印迁移提示并调用正式运行时），不含评分阈值、evaluator 选择、产物写入或校验逻辑。
