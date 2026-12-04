# run 目录产物布局（精简方案 v0.12）

本文中的“实验产物”是一次优化运行（run）产生的可审计文件。所有产物由
`bin/ar` 的唯一写入通道落盘（语义哈希幂等：同内容跳过、不同内容拒绝覆盖 exit 2），
不在目标技能目录原地生成任何文件（唯一例外：`promote --apply` 经完整守卫链
后原子写入当前生效技能文件，见下文）。

一次运行的目录结构：

（跨轮共享：`<artifact_root>/patch_ledger.jsonl` 位于各 run 目录的同级，
由补丁信号聚合脚本 `--ledger` 追加——逐 edit 的声明/判决/动作/欠账台账，
下一轮 propose 前必读，见 `references/patch-signal-design.md`。）

```text
<artifact_root>/<run_id>/
├── run_state.json              # 状态机（12 状态，schemas/run_state.schema.json）
├── config.snapshot.json        # 配置快照包装器 {config_sha256, source_path, captured_at, config}
├── events.jsonl                # 追加事件日志（迁移、审批、阻断；序号断号即契约失败）
├── .run.lock                   # run 目录互斥锁（写操作持有）
├── skill_manifest.json         # 目标技能冻结清单（单技能；文件哈希；snapshot 命令）
├── split_manifest.json         # 冻结的数据切分清单（analysis/selection/holdout 三切分）
├── normalized/                 # 归一化产物
│   ├── baseline_normalized_eval.json            # 基线 analysis 切分（analyze prepare）
│   ├── selection_baseline_normalized_eval.json  # compare --split selection 双侧
│   ├── selection_candidate_normalized_eval.json
│   ├── holdout_baseline_normalized_eval.json    # compare --split holdout 双侧
│   └── holdout_candidate_normalized_eval.json
├── analysis/                   # 阶段 2：bin/ar analyze prepare / collect 的唯一产物位置
│   ├── evidence_pack.json      # 确定性证据包（prepare；evidence_pack.schema.json）
│   ├── evidence_set.json       # EvidenceSet（collect；evidence_set.schema.json + 语义校验）
│   ├── evidence_index.jsonl    # 逐用例证据索引（cases 的 JSONL 形态）
│   └── report.md               # 中文 Markdown 分析报告（确定性渲染，正式人读产物）
├── proposals/                  # 阶段 3：bin/ar propose 的唯一产物位置（MVP 一候选）
│   └── <candidate_id>/
│       └── edit_proposal.json  # EditProposal（edit_proposal.schema.json；预算经确定性重算）
├── candidates/                 # 阶段 3/4：compile 与 compare 的产物位置
│   └── <candidate_id>/
│       ├── skill/              # 候选技能文件（只含技能文件；compile 唯一写入者，不触碰 live）
│       ├── skill.diff          # 基线 vs 候选 unified diff（机器可读）
│       ├── skill_diff_text.md  # 逐修改点「修复前 / 修复后」原文对比（人读审查材料，每候选必产）
│       ├── lint_report.json    # 候选静态检查报告（lint_report.schema.json）
│       ├── compile_record.json # 编译记录（提案哈希、父版本哈希、candidate_skill_hash）
│       ├── compare_selection.json  # selection 配对比较（compare_result.schema.json）
│       ├── compare_holdout.json    # holdout 配对比较（含 holdout_regressed）
│       ├── holdout_decision.json   # holdout 判定（confirmed / regressed；holdout 命令）
│       └── patch_effect/           # 补丁信号验证（脚本产物，不属状态机；见 patch-signal-design.md）
│           ├── prefilter_result.json   # 初筛：翻转方向 + 环境硬信号自动标注 + 分析集
│           ├── cases/<case_id>.json    # 逐 case patch-effect 判决（patch-effect-analyst 子智能体）
│           ├── patch_effects.json      # 聚合：逐 case 判决 + 逐 edit 裁决表
│           └── patch_effect_report.md  # 验证判决书（主会话撰写，逐 edit keep/revert）
├── gate_decision.json          # 门禁决策（gate_decision.schema.json；accept / reject / blocked）
├── rejections.jsonl            # 拒绝记录（gate reject / holdout regressed 时追加，同语义去重）
└── staging/                    # 暂存 / 晋级产物（stage / promote 命令）
    └── <candidate_id>/
        ├── stage_record.json       # 暂存记录（gate / holdout 决策、候选哈希、best_skill 更新依据）
        ├── backup/                 # promote 写入前的 live 技能完整备份（核验通过才写入）
        └── promotion_receipt.json  # 晋级回执（mode=applied、applied=true、backup_ref、rollback_pointer）
```

审计产物（`skill.diff` / `skill_diff_text.md` / `lint_report.json` /
`compile_record.json` / `compare_*.json` / `holdout_decision.json` /
`patch_effect/`）是 `candidates/<cid>/skill/`
的**同级文件而非其子文件**——`skill/` 目录只含技能文件，这是 lint
`unexpected_candidate_file` 检查能通过的前提。

共享环境锁在 `<artifact_root>/locks/<publish_env>.lock`（promote 内部使用，
按 `evaluation.publish_env` 串行化，无配置段）。

## run_state 关键字段（current / best / live 分离）

- `target_skill{name, path}`：配置 `project.target_skill` 的解析结果；
- `recipe`：= `evaluation.recipe`；
- `current_skill`：当前比较对象；snapshot 后 =
  `{skill_hash, source: "baseline", candidate_id: null}`，本轮循环内不变；
- `best_skill`：选择切分最优候选；create / snapshot 时为 null，只有 `stage`
  更新为 `{candidate_id, skill_hash}`；
- `live_skill`：当前生效版本；snapshot 冻结为 `{skill_hash}`（基线），只有
  `promote --apply` 成功后才更新为候选哈希（与磁盘原子写入同事务语义：
  写后校验失败自动从备份恢复，live_skill 不变）；
- `baseline_analysis_eval_id`：analyze collect 时记录的基线 analysis 评测
  目录哈希；
- `upstream`：snapshot 写入 `split_manifest_hash` / `skill_manifest_hash` /
  `skill_hash` 三个冻结引用；
- `blocking`：`{reason, from_state, at}`（仅 blocked 态非空）。

## normalized 产物契约（阶段 1）

`normalized/*.json` 经 `schemas/normalized_eval.schema.json` 校验，关键字段：

- `split.name`：v0.12 三切分枚举（analysis / selection / holdout），并区分
  基线 / 候选侧（compare 产物双侧各一份）；
- `evaluator`：配置指定的评测器（来自 run 配置快照 `evaluation.evaluator`）；
  `observed_evaluators` 记录结果中实际观察到的评测器；
- 每个用例：`score` / `scored` / `usable`、`reasoning`（配置指定评测器的评分理由）、
  `trace.path`（交互轨迹引用，不复制大轨迹）、`quality.flags` /
  `quality.error_digests`（限长 120 字符的错误摘要）；
- `parse_failed` 只可能是 `true` / `false` / `null`（外部 `0/1/"true"/"false"`
  已在适配层确定性转换）；
- `summary`：`case_count` / `scored_count` / `usable_count` / `availability_rate` /
  `scored_availability_rate` / `scored_coverage` / `mean_score` / `quality_flags`；
- `upstream.eval_dir_hash`：导出目录内容哈希（幂等键 + 来源漂移检测）。

## EvidenceSet 产物契约（阶段 2）

`analysis/evidence_pack.json`（prepare 产出，`schemas/evidence_pack.schema.json`
校验，`split` 固定 `analysis`）是“脚本准备 → Agent 起草 → 脚本校验落盘”的
中间契约：

- `analysis_input_hash`：归一化产物语义哈希 + analysis 配置（含
  `reflect_on_success`）+ 技能哈希 + 切分清单哈希的组合哈希——草稿必须
  携带同一哈希，否则视为过期草稿拒绝（exit 2）；
- 逐用例：`deterministic_layer`（七类确定性层次之一）、`evidence_quality`
  （insufficient / degraded / complete，与层次正交）、
  `eligible_for_reflection`（`reflect_on_success=false` 时成功用例为 false）、
  有界轨迹事实（含 `truncated`）、`attribution_node` / `problem_tags`
  （仅辅助原始证据，不参与路由）；
- `skill_sections`：目标技能冻结章节清单（草稿章节映射的唯一合法值域；
  路径相对技能根目录）；
- `upstream`：严格五键——`eval_dir_hash` / `normalized_eval_hash` /
  `split_manifest_hash` / `skill_manifest_hashes{}` / `skill_hashes{}`
  （单技能各一键）。

`analysis/evidence_set.json`（collect 产出，`schemas/evidence_set.schema.json`
+ `autoresearch/evidence.py` 15 条语义一致性校验，写入前与后续阶段读取时各
执行一次）在证据包基础上新增：

- `analysis_draft_hash`：被采纳草稿的语义哈希（审计与幂等键）；
- `reflect_on_success`：本次分析生效的反思配置；
- 逐用例：`layer` / `layer_source` / `layer_confidence`、`defects[]`、
  `conflicts[]`（一律 `deterministic_wins`）、`pattern_ids`、
  `section_mapping`（`mapped` + 精确章节引用，或显式 `unknown` + 原因）；
- `clusters`：失败簇两类来源——`analysis_draft`（草稿模式，统计字段由成员
  重算）与 `deterministic_fallback`（未被草稿覆盖的正式失败用例按层次 +
  信号聚合，不丢证据）；`none` 层与无反思资格用例不聚簇；
- `upstream` 与证据包同构（五键严格结构），把 EvidenceSet 绑定到具体
  评测目录、归一化产物、切分清单与目标技能。

`analysis/evidence_index.jsonl` 与 `analysis/report.md` 是同一 EvidenceSet
的派生文本产物，同内容跳过、不同内容拒绝覆盖。

## EditProposal 与候选产物契约（阶段 3）

- `proposals/<candidate_id>/edit_proposal.json`：
  `schemas/edit_proposal.schema.json`——`proposal_hash` 自绑定、
  `parent_skill_hash`（== current_skill）、`analysis_input_hash`（== 证据集）、
  多编辑（`edit_id` 唯一；`target_file` 在冻结技能清单内；`operation` ∈
  replace / insert_after / insert_before / delete；`evidence_refs` 闭合于
  证据集）、`budget`（声明 == 确定性重算，公式见
  `references/cli-contract.md`；上限 `optimization.*`）。
- `candidates/<candidate_id>/skill/`：compile 在候选目录内应用编辑，
  `exact_unique` 锚点（命中 != 1 次即 exit 2）；空操作候选拒绝；
  既有候选目录被篡改或混入清单外文件 fail-closed。
- `candidates/<candidate_id>/skill.diff`：基线 / 候选 unified diff，
  机器可读差异。
- `candidates/<candidate_id>/skill_diff_text.md`：**每候选必产**的人读审查
  材料——逐修改点「修复前 / 修复后」原文对比（含根因 / 预期 / 风险 / 证据
  引用与补丁全貌），由 compile 确定性生成、逐字节幂等，与 `skill.diff` 并列
  供人工审阅（`compile_record.diff_text_ref` 指向本文件）。
- `candidates/<candidate_id>/lint_report.json`：lint 报告（见下文契约）；
  lint 不过时报告落盘后 exit 2，不写 compile_record、不迁移状态。
- `candidates/<candidate_id>/compile_record.json`：
  `schemas/compile_record.schema.json`——`proposal_hash` /
  `parent_skill_hash` / `edits_applied` / `lint_ok` /
  `candidate_skill_hash`（`compile.skill_aggregate_hash`，与 snapshot
  聚合哈希同算法）。

## 配对比较产物契约（阶段 4）

`candidates/<candidate_id>/compare_<split>.json`
（`schemas/compare_result.schema.json`，split ∈ selection / holdout）：

- 双侧归一化引用（`baseline_eval` / `candidate_eval`：目录哈希 +
  normalized_ref）、`baseline_skill_hash` / `candidate_skill_hash`；
- `binding{verified, proof_ref, proof_candidate_hash}`：绑定证明缺失时
  `verified=false`（prescreen 硬检查不过）；证明哈希不一致即 exit 2 不出产物；
- `lint_passed` / `infra_failed`；
- `paired_counts{wins,losses,ties,unknown}`：usable 翻转口径，任一侧未计分
  记 `unknown`；
- `availability_delta`（全量用例分母）、`scored_coverage`（候选侧）；
- `prescreen{hard_checks, accept_checks, eligible_for_holdout}`；
- `holdout_regressed`：selection 产物恒为 null；holdout 产物为布尔
  （delta < 0 或净胜 < 0）。

compare 不推进状态机；同语义产物幂等跳过，不同内容拒绝覆盖 exit 2。

## 门禁与暂存产物契约（阶段 4/5）

- `gate_decision.json`：`schemas/gate_decision.schema.json`——action
  （accept / reject / blocked）、hard_checks / accept_checks 结果与失败项、
  paired_counts / availability_delta / scored_coverage / holdout_regressed、
  `thresholds_used`（门禁四个阈值快照）、reason、evidence_refs、upstream。
  禁止覆盖（语义哈希不一致 exit 2；重判前先人工归档）。
- `candidates/<candidate_id>/holdout_decision.json`：
  `schemas/holdout_decision.schema.json`——action（confirmed / regressed）、
  `compare_ref`、候选哈希、paired_counts / availability_delta /
  scored_coverage、reason；同样禁止覆盖。
- `rejections.jsonl`：每行一条拒绝记录（gate reject 或 holdout regressed
  时追加），含候选标识、原因、关键指标与 `gate_decision_ref`；同语义记录去重。
- `staging/<candidate_id>/stage_record.json`：stage 写入（gate / holdout
  决策、候选哈希、证据引用）；同时 best_skill 更新为该候选。
- `staging/<candidate_id>/backup/`：promote 写入前对 live 技能目录的完整
  备份（聚合哈希核验 == live_skill 才继续；已存在且一致则复用）。
- `staging/<candidate_id>/promotion_receipt.json`：promote --apply 写入——
  approval_id、expected / actual 当前生效哈希、候选哈希、锁引用、
  `mode=applied`、`applied=true`、`backup_ref`、`rollback_pointer`
  （回滚所需的全部材料：备份位置 + 恢复方式）。守卫失败或写后校验失败
  （自动从备份恢复）即 `blocked`，不出回执。

## lint 报告契约（compile 接入）

候选静态检查报告（`schemas/lint_report.schema.json`）由
`autoresearch.lint.lint_candidate` 产出，经 `base_hash` / `candidate_hash`
绑定输入目录内容；包含 `added_files` / `modified_files` / `deleted_files` /
`changed_files` 稳定排序清单、`errors` / `warnings` 与由 errors 推导的 `ok`。
frontmatter `name` 必须存在且与基线一致。

## 不可变性要求

- 原始评测导出目录只读，不覆盖原始导出。
- 归一化产物记录输入目录哈希；同目录哈希幂等复用，来源漂移（目录哈希变化）
  拒绝覆盖（exit 2）。
- 候选版本记录父候选与来源提案哈希（compile_record.json）。
- `gate_decision.json` / `holdout_decision.json` 记录候选哈希与门禁阈值
  快照；主指标使用全部评测用例作为分母，效率指标只作诊断字段。
- 受控发布前保存当前生效文件哈希（`--expected-current-hash`）；哈希变化则
  默认阻断（`blocked`）；写入后校验失败自动从 `staging/<cid>/backup/`
  恢复并阻断。
