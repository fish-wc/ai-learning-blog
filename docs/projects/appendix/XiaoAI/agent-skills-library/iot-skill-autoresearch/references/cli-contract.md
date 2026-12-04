# CLI 命令契约（精简方案 v0.12）

本地编排入口 `bin/ar`（等价于 `python3 -m autoresearch`）。目标技能、评测配置、
评测器、环境、委托名称都从最小配置读取，命令本身不携带固定的技能名称。

## 统一 exit code

| 码 | 含义 | 例子 |
|---|---|---|
| 0 | 成功 | 产物已写或幂等跳过；门禁 accept；holdout confirmed |
| 1 | 业务结论成立但不通过 | 门禁 reject（候选未改善）；holdout regressed |
| 2 | 契约 / 数据失败 | 缺文件、schema 不合法、哈希不一致、证据不完整（含门禁 blocked）、锁不可用、配置矛盾、锚点不唯一、lint 不过、候选目录漂移 |
| 3 | 前置状态不满足或非法状态迁移 | 在 `baseline_frozen` 执行 `gate`；在 `candidate_ready` 执行 `compare --split holdout` |

Agent 遇非零即停止继续推进；不能把 exit 2 / 3 改写成低分。

## 命令表

| 命令 | 前置 → 后置 | 失败 | 幂等与恢复 |
|---|---|---|---|
| `ar run create --config <cfg> [--run-id <id>]` | 无 → `created`；创建 run / 配置快照 | 配置错误 exit 2 | 同一 run_id 不重复创建不同配置（一致则幂等跳过，不一致 exit 2） |
| `ar snapshot --run <dir> --split-manifest <file>` | `created` → `baseline_frozen`；写 `skill_manifest.json` / `split_manifest.json`，冻结 current / live 为基线 | 路径越界、切分重叠或来源哈希不合法 exit 2 | 已有同哈希产物跳过；哈希不同拒绝覆盖 |
| `ar analyze prepare --run <dir> --eval-dir <dir>` | 要求 `baseline_frozen`（不推进状态）；重验上游哈希链 → 归一化 → 严格 analysis 门禁 → 写 `normalized/baseline_normalized_eval.json` 与 `analysis/evidence_pack.json` | 上游清单缺失 / 篡改 / run_id 错位 exit 2；评测目录用例集 ≠ 冻结 analysis（多 / 少 / 错位）exit 2 且不写任何产物；空评测目录 exit 2；基线技能哈希漂移 exit 2；固定安全常量被改 exit 2 | 输入（归一化产物 + 分析配置 + 技能哈希 + 切分哈希）哈希相同则幂等复用；来源漂移拒绝覆盖 exit 2 |
| `ar analyze collect --run <dir> --draft <file>` | `baseline_frozen` → `evidence_ready`；重验上游链路与输入哈希 → 校验分析草稿（schema + 语义）→ 合并 → 写 `analysis/`（EvidenceSet / evidence_index.jsonl / report.md），记录 `baseline_analysis_eval_id` | 草稿 schema / 语义不合法 exit 2；`analysis_input_hash` 与证据包不一致（过期草稿）exit 2；评测目录或清单漂移 exit 2 | 同输入同草稿：语义一致幂等跳过（崩溃恢复）；同输入不同草稿：拒绝覆盖 exit 2 |
| `ar propose --run <dir> --draft <file>` | `evidence_ready` → `proposal_ready`；校验 EditProposal 草稿（schema + 证据引用闭合 + 父版本 / 证据集 / `proposal_hash` 自绑定 + 预算重算与上限）→ 写 `proposals/<candidate_id>/edit_proposal.json` | 前置不满足 exit 3；草稿 schema / 语义不合法 exit 2；证据引用超出证据集闭包 exit 2；声明预算 ≠ 确定性重算或超 `optimization.*` 上限 exit 2；目标文件不在技能清单内 exit 2；整文件重写未配置 `allow_full_rewrite` exit 2；已有其他候选提案（一候选规则）exit 2 | 同候选同内容幂等跳过；同位置不同内容拒绝覆盖 exit 2（换候选须先人工归档旧提案） |
| `ar compile --run <dir> --candidate <id>` | `proposal_ready` → `candidate_ready`；按提案在 `candidates/<id>/skill/` 应用唯一锚点编辑 → lint → 写 `skill.diff` / `skill_diff_text.md` / `lint_report.json` / `compile_record.json`（含 `candidate_skill_hash`） | 前置不满足 exit 3；提案不存在 exit 2；锚点命中 0 次或多次 exit 2；编辑后为空操作候选 exit 2；lint 不过（lint_report 落盘后 exit 2，不迁移状态）；既有候选目录被篡改或混入清单外文件 exit 2 | 既有候选与提案逐字节一致则复用，不重复迁移 |
| `ar compare --run <dir> --candidate <id> --split selection\|holdout --baseline-eval <dir> --candidate-eval <dir> [--binding-proof <file>]` | selection 要求 `candidate_ready` / `gated`；holdout 要求 `gated` / `holdout_confirmed`（**不推进状态机**）；归一化双侧评测目录 → 严格切分门禁 → 配对比较 → 写 `candidates/<id>/compare_<split>.json` 与 `normalized/<split>_{baseline,candidate}_normalized_eval.json` | 前置状态不满足 exit 3；评测目录用例集 ≠ 冻结切分 exit 2；绑定证明哈希与候选不一致 / 形态不合法 exit 2；候选目录哈希漂移 exit 2；归一化失败（空目录等）exit 2 | 同语义内容幂等跳过；同位置不同结果拒绝覆盖 exit 2 |
| `ar gate --run <dir> (--facts <file> \| --candidate <id>)` | `candidate_ready` → `gated`（accept）/ `rejected`（reject）/ `blocked`（blocked）；`--candidate` 为派生模式：读取 `candidates/<id>/compare_selection.json` 构建事实（`holdout_regressed` 恒为 null） | 事实 / 比较产物 schema 不合法 exit 2；候选哈希非 sha256 引用 exit 2；reject exit 1（追加 `rejections.jsonl`）；blocked exit 2（迁移 blocked）；派生模式缺 `compare_selection.json` exit 2 | 正式决策已存在且语义哈希一致则跳过；不一致 exit 2，禁止覆盖（重判前先人工归档旧决策） |
| `ar holdout --run <dir> --candidate <id>` | `gated` + gate action == `accept` → `holdout_confirmed`（confirmed）/ `rejected`（regressed）；消费 `candidates/<id>/compare_holdout.json` 写 `holdout_decision.json` | 前置不满足 exit 3；缺 `compare_holdout.json` 或其候选 / 哈希与门禁决策不符 exit 2；硬检查不过 exit 2（不出判定）；regressed exit 1（追加 `rejections.jsonl`，`gate_decision_ref` 指向 holdout 判定） | 同语义判定幂等跳过；不同内容拒绝覆盖 exit 2 |
| `ar stage --run <dir> --candidate <id>` | `holdout_confirmed` + gate action == `accept` + holdout action == `confirmed` → `staged`；写 `staging/<candidate_id>/stage_record.json`，更新 best_skill（current / live 不变） | 状态不满足 exit 3；决策缺失或与候选不符 exit 2 | 同候选同记录语义哈希一致则复用 |
| `ar promote --run <dir> --candidate <id> --apply --approval <id> --expected-current-hash <sha256:...>` | `staged` + best 匹配 + `--apply` + approval + expected hash == `live_skill.skill_hash` + 磁盘现哈希无漂移 + 候选目录哈希 == best + 环境锁 → 备份核验后逐文件原子写入候选内容 → `promoted`；写 `staging/<candidate_id>/promotion_receipt.json`（`mode=applied`、`applied=true`、`backup_ref`、`rollback_pointer`），live_skill 更新为候选哈希 | 守卫任一失败 exit 2 → `blocked`（不自动重试，修复后 `resume`）；写入后校验失败自动从备份恢复并 `blocked` | 备份已存在且与 live 一致则复用；receipt 语义哈希一致则复用 |

## analyze 的只读分析语义（阶段 2）

`ar analyze prepare` / `ar analyze collect` 是 EvidenceSet 的唯一写入通道，
**只读分析基线（当前生效技能）的 analysis 切分评测结果**，不生成候选、
不读取 selection / holdout 结果。职责划分：**脚本准备证据 → Agent 起草
语义分析 → 脚本校验并落盘**。

prepare（确定性，不推进状态）：

- 上游哈希链重验：split manifest（schema、run_id、三切分互斥、冻结哈希 ==
  `run_state.upstream.split_manifest_hash`）与 skill manifest（schema、
  run_id、技能名与配置 `project.target_skill` 一致、路径边界、逐文件实际
  哈希、聚合 `skill_hash` 重算、run_state 冻结引用以及 current_skill /
  live_skill 基线引用）全部通过才继续，任一不符 exit 2；
- 严格 analysis 切分门禁：归一化记录 split 符合性后，评测目录用例集必须与
  冻结 analysis 精确相等；`missing_case_ids` / `unexpected_case_ids` 非空
  即 exit 2，不写产物、不推进状态；
- 逐用例证据包记录：确定性根因层次（`deterministic_layer`）、证据质量
  （`evidence_quality`：insufficient / degraded / complete，与层次正交）、
  反思资格（`eligible_for_reflection`）、有界轨迹事实与证据引用；
- 根因层次只允许七类确定性值：`evaluator` / `tool` / `orchestration` /
  `final_reply` / `infrastructure` / `none` / `unknown`；判定顺序固定——
  硬基础设施标记 → 评测器标记 → 正向轨迹信号 → 完整且非空轨迹的负向事实 →
  `none` → 轨迹与评分理由双缺失 → `infrastructure` → `unknown`；
  评测器 `attribution_node` / `problem_tags` 只作辅助原始证据保留，
  **不参与路由**；
- 截断安全：`truncated=true` 不得断言 `no_final_reply`；无其他强证据时保持
  `unknown` 并记 `trace_truncated_before_terminal_event`；
- `analysis.reflect_on_success` 实际生效并进入 `analysis_input_hash`；
- 固定安全常量：`max_trace_events_per_case=200`、
  `unknown_on_missing_evidence=true` 不可调——配置显式给出不同取值即
  exit 2（fail-closed，防“看似可调实则被忽略”）；缺失证据保留 `unknown`。

collect（校验落盘，`baseline_frozen → evidence_ready`）：

- 重验上游链路（split / 技能清单哈希 vs 证据包记录、归一化产物语义哈希、
  评测目录内容哈希重算），漂移即 exit 2；
- 草稿校验：`schemas/analysis_draft.schema.json` + 语义校验（run_id 与
  `analysis_input_hash` 匹配证据包；只引用有反思资格的用例；证据引用闭环；
  章节映射精确命中冻结 `skill_sections`（skill / path / title / line 四元组），
  无法映射必须显式 `unknown`；模式成员存在、层次一致、归属双向一致）；
- 合并：确定性非 unknown 层次优先（草稿分歧记入 `conflicts[]`，
  `deterministic_wins`）；确定性 unknown 采纳草稿层次；无草稿保持 `unknown`
  并记 `semantic_analysis_pending`；草稿模式成为正式失败簇（统计由成员重算），
  未覆盖失败用例落入确定性后备簇，不丢证据；
- 产物：`analysis/evidence_set.json`（schema + 15 条语义一致性校验，写入前
  与后续阶段读取时各执行一次）、`analysis/evidence_index.jsonl`、
  `analysis/report.md`。同输入同草稿幂等复用；不同草稿拒绝覆盖 exit 2。

## propose / compile 语义（阶段 3）

- **EditProposal 草稿**（`schemas/edit_proposal.schema.json`）由 Agent 基于
  EvidenceSet 起草，经 `--draft` 传入；`proposals/<candidate_id>/edit_proposal.json`
  的唯一写入者是 `ar propose`。校验：schema、`proposal_hash` 自绑定、
  `parent_skill_hash` == 当前 current_skill、`analysis_input_hash` == 证据集、
  证据引用闭合（提案级与逐编辑级引用都必须落在证据集闭包内，失败簇 id 合法）、
  `target_file` 在冻结技能清单内、预算声明 == 确定性重算且不超
  `optimization.max_edits_per_candidate` / `max_changed_chars`；
  整文件重写（锚点 == 整个文件内容）必须配置 `optimization.allow_full_rewrite`。
  MVP 一次只优化一个候选（`proposals/` 下已有其他候选提案即 exit 2）。
- **预算公式**（确定性重算，`autoresearch.propose.recompute_budget`）：
  `replace` 计 |anchor| + |content|；`insert_after` / `insert_before` 计
  |content|；`delete` 计 |anchor|；`files` 为去重目标文件数。
- **compile** 在 `candidates/<id>/skill/` 内应用编辑（只写候选目录，不触碰
  当前生效技能）：锚点采用 `exact_unique` 语义——目标文件中命中次数 != 1
  即 exit 2（0 次与多次同罪）；全部编辑后与父版本逐字节一致的空操作候选
  拒绝（exit 2）；lint（`autoresearch.lint.lint_candidate`，frontmatter
  `name` 与基线一致等）不过时 lint_report 落盘后 exit 2，不迁移状态。
  成功后写 `skill.diff`（unified diff，baseline / candidate 标注）、
  `skill_diff_text.md`（逐修改点「修复前 / 修复后」原文对比，人读审查
  材料，每候选必产、确定性生成）、
  `lint_report.json`、`compile_record.json`（`candidate_skill_hash` 与
  snapshot 同算法的聚合哈希、`diff_text_ref`）。候选目录只含技能文件；审计产物是
  `skill/` 的同级文件。既有候选目录被篡改或混入清单外文件即 fail-closed。

## compare 语义（阶段 4）

- `compare` 不推进状态机，只产出比较产物；配对口径：usable 翻转计
  wins / losses（任一侧未计分记 `unknown`），`availability_delta` 以全部
  用例为分母，`scored_coverage` 取候选侧；holdout 切分额外产出
  `holdout_regressed`（delta < 0 或净胜 < 0）。
- 严格切分门禁：两个评测目录的用例集都必须与冻结切分精确相等，多 / 少
  即 exit 2（与 analyze 的 analysis 门禁同构）。
- 绑定证明（`--binding-proof`）：远程环境实际加载候选哈希的证明 JSON
  （`candidate_skill_hash` 字段）。缺失时产物照常写出但
  `binding.verified=false`（prescreen 硬检查不过，门禁只能 blocked）；
  证明哈希与候选不一致或形态不合法即 exit 2。部署回执 / 健康检查不能
  充当加载证明（见 `references/agent-eval-integration.md`）。
- 候选目录完整性：比较前重算 `candidates/<id>/skill/` 聚合哈希，与
  `compile_record.json` 不一致即哈希漂移 exit 2。

## 归一化语义（analyze prepare / compare 内部共用）

- evaluator 严格取自 run 配置快照 `evaluation.evaluator`；指定评测器缺失的
  用例记 `missing_configured_evaluator` 且不计分（不回退第一个 criterion）；
  产物记录 `evaluator` 与 `observed_evaluators`；
- usable 取自 run 配置 `metrics.usable_rule`（如 `score_gte_3`）；
- `parse_failed` 经确定性规范化（bool/int/字符串映射 → boolean|null，
  非法值记 `invalid_parse_failed_value`）；
- JSON 读取质量分类：`missing_eval_result` / `invalid_eval_result_json` /
  `eval_result_read_error`（trajectory 同理），错误摘要限长 120 字符；
- 空评测目录（零用例）fail-closed：exit 2、不写产物、不推进状态。

## 只读辅助命令

- `ar run show --run <dir>`：输出 run_id / state / event_seq / target_skill /
  current_skill / best_skill / live_skill / blocking / updated_at（JSON）。
- `ar run events --run <dir>`：转储事件日志（JSONL）；序号断号即 exit 2。

## 门禁事实文件（--facts 模式）

`gate --facts` 由人工 / 测试提供事实 JSON，字段契约固定在
`gate.py:FACTS_SCHEMA`：`candidate_id`、`candidate_skill_hash`（sha256
引用或 null）、`binding_verified` / `lint_passed` / `infra_failed` 三个布尔、
`scored_coverage`、`availability_delta`、
`paired_counts{wins,losses,ties,unknown}`、`holdout_regressed`
（null = holdout 未运行；selection 资格不满足时不得运行 holdout）、
`evidence_refs`。常规流程应使用 `gate --candidate` 派生模式：事实由
`compare_selection.json` 构建（`holdout_regressed` 恒为 null，即
“holdout 待确认”），门禁逻辑不变。
