
一个以技能（供 Agent 调用的指令与资源包）形式提供的 XiaoAIClaw 物联网技能优化编排器，目标是受控优化。
目标技能由配置 `project.target_skill` 单点指定（例如
`/home/cl/ai/xiaoaiclaw/xiaoaiclaw-ops/skills/iot-control`）。

新手入口：[安装、配置与迭代使用手册](使用手册.md)。

核心循环（精简方案 v0.12 最小闭环）：**Rollout（外部执行）→ Reflect（只读反思）
→ Aggregate/Select（聚簇与选择）→ Update（受限编辑）→ Evaluate（外部评测）
→ Gate（门禁决定保留）**。技能（Markdown）是可训练状态，受限编辑是学习率，
门禁决定候选去留；被拒绝的候选连同原因写入 `rejections.jsonl`，作为后续轮次
反思上下文（拒绝也是反馈）。

问题分析直接基于规范化产物中的交互轨迹与配置指定评测器的评分理由，
不调用 analyze-xiaoaiclaw-eval-results；不在 SkillOpt 项目中开发适配代码。

文档中保留的 `case`（评测用例）、`trajectory`（交互轨迹）、`evaluator`（评测器）、
`recipe`（评测配置）、`lint`（静态检查）、`diff`（版本差异）是机器实现字段；
正文继续使用中文解释。文件字段、状态值、接口路径和外部技能名称按实现契约保留。

当前评测效果的主指标为**可用率**（`availability_rate`，可用评测用例占全部评测用例的比例）：usable 由 run 配置
`metrics.usable_rule` 判定（当前示例 `score_gte_3`，即评测得分 `>= 3` 的评测用例计为可用），
`availability_rate = usable_count / all_cases`。缺失分数和远程失败计入全量主指标分母并单独统计；
步骤数（`steps`）、工具调用次数（`tool calls`）、延迟（`latency`）、令牌数（`tokens`）
等效率指标当前只保留为诊断信息，不参与优化目标和发布门禁。

## 运行时（v0.12）

SKILL.md 只保留路由；所有确定性逻辑在自包含的 `autoresearch/` Python 包内，
经 `bin/ar` 进入（纯标准库；仅 YAML 配置需要 PyYAML，JSON 配置无第三方依赖）：

```bash
# 创建 run（最小配置 fail-closed 校验 → created）
bin/ar run create --config config.json --run-id run-20261019-0001

# 冻结技能与三切分快照（analysis / selection / holdout → baseline_frozen）
bin/ar snapshot --run runs/run-20261019-0001 --split-manifest split_manifest.json

# 基线 analysis 切分只读分析：prepare 归一化 + 证据包（不推进状态）
bin/ar analyze prepare --run runs/run-20261019-0001 --eval-dir /path/to/baseline_eval_dir
# Agent 基于 evidence_pack.json 起草 analysis_draft.json 后，collect 校验落盘（→ evidence_ready）
bin/ar analyze collect --run runs/run-20261019-0001 --draft analysis_draft.json

# 提出修改（Agent 起草 EditProposal → 校验落盘 → proposal_ready）
bin/ar propose --run runs/run-20261019-0001 --draft edit_proposal_draft.json

# 候选编译（唯一锚点应用 + lint → candidate_ready；只写 candidates/，不触碰当前生效技能）
bin/ar compile --run runs/run-20261019-0001 --candidate cand-0001

# 候选远程评测由外部委托流程完成后，配对比较（不推进状态机）
bin/ar compare --run runs/run-20261019-0001 --candidate cand-0001 --split selection \
    --baseline-eval /path/to/selection_baseline_eval --candidate-eval /path/to/selection_candidate_eval \
    --binding-proof binding.json

# selection 门禁（派生模式消费 compare_selection.json；也可用 --facts facts.json）
bin/ar gate --run runs/run-20261019-0001 --candidate cand-0001

# gate accept 后 holdout 配对比较 + 泛化确认（regressed → rejected + rejections.jsonl）
bin/ar compare --run runs/run-20261019-0001 --candidate cand-0001 --split holdout \
    --baseline-eval /path/to/holdout_baseline_eval --candidate-eval /path/to/holdout_candidate_eval \
    --binding-proof binding.json
bin/ar holdout --run runs/run-20261019-0001 --candidate cand-0001

# 暂存（更新 best_skill → staged）/ 受控发布（备份核验后原子写入候选内容，live_skill 更新）
bin/ar stage   --run runs/run-20261019-0001 --candidate cand-0001
bin/ar promote --run runs/run-20261019-0001 --candidate cand-0001 --apply \
    --approval ID --expected-current-hash sha256:<hex>

# 只读辅助
bin/ar run show --run runs/run-20261019-0001
bin/ar run events --run runs/run-20261019-0001
```

统一 exit code：`0` 成功；`1` 业务结论成立但不通过；`2` 契约 / 数据失败；
`3` 前置状态不满足或非法状态迁移。契约文档：`references/cli-contract.md`
（命令表）、`references/state-transitions.md`（12 状态转移表）。
配置模板：`config.example.yaml`。

v0.12 关键设计：

- **三切分隔离**：`analysis`（反思输入，只读分析基线失败）/ `selection`
  （候选门禁比较）/ `holdout`（泛化确认，不参与候选生成；gate accept 后
  才允许运行）；
- **技能引用三分离**：`current_skill`（比较对象）/ `best_skill`（通过门禁
  且 holdout 确认的候选）/ `live_skill`（当前生效版本，只有
  `promote --apply` 成功后才更新）；
- **受限编辑即学习率**：EditProposal 预算确定性重算并受
  `optimization.max_edits_per_candidate` / `max_changed_chars` 约束；
  `exact_unique` 锚点、lint、候选目录隔离与漂移 fail-closed；
- **rejections.jsonl**：被拒绝候选（门禁未改善或 holdout 退化）与原因追加
  记录，供后续轮次反思；
- **不纳入 MVP**：25 状态远程编排、预算台账、数据库 / 消息队列、Web API、
  多模型路由、统计显著性、复杂问题 taxonomy、自动生产发布、远程 regression。

## 数据基础（归一化并入 analyze prepare）

v0.12 起归一化不再独立成命令，由 `bin/ar analyze prepare` 内部执行：

- **evaluator 严格来自 run 配置** `evaluation.evaluator`：只提取配置指定评测器的评分、
  评分理由与 `parse_failed`；指定评测器缺失的用例记硬质量标记
  `missing_configured_evaluator` 且不计分，绝不回退为结果 JSON 的第一个 criterion；
- **usable 由配置判定**：`metrics.usable_rule` 在 `run create` 时冻结，未知规则 fail-closed；
- **`parse_failed` 确定性规范化**：`0/1/"0"/"1"/"false"/"true"` → bool，缺失 → null，
  其他值 → null 并记 `invalid_parse_failed_value`；
- **三类读取问题分开统计**：文件缺失（`missing_*`）、JSON 损坏或编码错误
  （`invalid_*_json`）、其他读取失败（`*_read_error`），错误摘要限长 120 字符；
- **空评测目录 fail-closed**：没有任何用例目录时 exit 2，不写产物、不推进状态；
- 原始目录只读；同目录哈希幂等复用；来源漂移（目录哈希变化）拒绝覆盖 exit 2。

候选静态检查库 `autoresearch.lint.lint_candidate`（阶段 3 compile 接入同一实现）产出经
`schemas/lint_report.schema.json` 校验的正式报告：frontmatter `name` 校验、
`added/modified/deleted/changed` 目录差异清单、引用与符号链接根目录安全、
base/candidate 内容哈希绑定，`ok` 严格由 `errors` 推导。`scripts/` 下仅保留
薄兼容包装器，不含评分阈值、evaluator 选择、产物写入或校验逻辑。

## 只读分析（阶段 2）

`bin/ar analyze prepare` + `bin/ar analyze collect` 是 EvidenceSet 的唯一写入
通道（`baseline_frozen → evidence_ready`），**只读分析基线的 analysis 切分
评测结果**，不生成候选、不读取 selection / holdout 结果。职责划分：
**脚本准备证据 → Agent 起草语义分析 → 脚本校验落盘**：

- **上游哈希链（prepare 重验）**：split manifest（schema / run_id / 三切分
  互斥 / 冻结哈希）与 skill manifest（run_id / 技能名与配置一致 / 路径边界 /
  逐文件实际哈希 / 聚合 `skill_hash` 重算 / run_state 冻结引用及
  current_skill / live_skill 基线引用）任一不符即 exit 2；
- **严格 analysis 切分门禁**：评测目录用例集必须与冻结 analysis 精确相等，
  多 / 少 / 错位（`missing_case_ids` / `unexpected_case_ids`）即 exit 2，
  不写产物、不推进状态；
- **根因层次确定性路由**：每个用例归入 `evaluator` / `tool` / `orchestration` /
  `final_reply` / `infrastructure` / `none` / `unknown` 七层之一；判定顺序
  固定——硬基础设施标记 → 评测器标记 → 正向轨迹信号 → 完整非空轨迹的负向
  事实 → `none` / `unknown`；评测器 `attribution_node` 只作辅助证据保留，
  不参与路由；
- **截断安全**：`truncated=true` 不得断言 `no_final_reply`；无其他强证据时
  保持 `unknown` 并记 `trace_truncated_before_terminal_event`；
- **缺失证据保留 unknown**：`unknown_on_missing_evidence` 与
  `max_trace_events_per_case` 在 v0.12 是固定安全常量（`true` / 200），
  配置给出不同取值时 fail-closed（exit 2），防止“看似可调实则被忽略”；
- **reflect_on_success 实际生效**：`false` 时成功用例不进入正式失败簇与
  阶段 3 输入；该配置进入 `analysis_input_hash`；
- **草稿契约**：`analysis_draft.json`（模式聚簇 / 缺陷事实 / 章节映射）经
  schema + 语义校验——只引用有反思资格的用例、证据引用闭环、章节映射精确
  命中冻结 `skill_sections`、模式成员双向一致；合并时确定性事实优先
  （分歧记入 `conflicts[]`），未覆盖失败用例落入确定性后备簇；
- 产物：`normalized/baseline_normalized_eval.json`、
  `analysis/evidence_pack.json`（prepare）、`analysis/evidence_set.json`
  （collect；schema + 15 条语义一致性校验）、`analysis/evidence_index.jsonl`、
  `analysis/report.md`（中文 Markdown 为正式人读形态）。

## 提出修改与候选编译（阶段 3）

- `bin/ar propose --draft`：Agent 基于 EvidenceSet 的章节映射起草 EditProposal
  （`schemas/edit_proposal.schema.json`）；校验 schema、`proposal_hash` 自绑定、
  父版本 / 证据集哈希、证据引用闭合、预算声明 == 确定性重算（不超
  `optimization.*` 上限；整文件重写须 `allow_full_rewrite`）；MVP 一次一候选。
  落盘 `proposals/<candidate_id>/edit_proposal.json`（→ `proposal_ready`）。
- `bin/ar compile --candidate`：在 `candidates/<id>/skill/` 内按
  `exact_unique` 锚点应用编辑（命中 0 / 多次、空操作候选 exit 2），lint 不过
  报告落盘后 exit 2 不迁移；写 `skill.diff` / `lint_report.json` /
  `compile_record.json`（`candidate_skill_hash`，与 snapshot 同算法）
  （→ `candidate_ready`）。只写候选目录，不触碰当前生效技能。

## 配对比较与门禁 / holdout / 受控发布（阶段 4 / 5）

- `bin/ar compare --split selection|holdout`：归一化双侧评测目录 → 严格切分
  门禁 → usable 翻转配对比较 → `candidates/<id>/compare_<split>.json`
  （不推进状态机）；`--binding-proof` 加载证明缺失则 `binding.verified=false`
  （门禁只能 blocked），不一致 exit 2；候选目录漂移 fail-closed。
- `bin/ar gate --candidate`（派生模式，或 `--facts` 人工事实）：硬检查
  （绑定 / lint / 基础设施 / 覆盖率）不过只能 `blocked`（exit 2）；候选只有
  在 selection 上严格改善当前版本才 `accept`（exit 0，holdout 待确认）；
  证据完整但未改善即 `reject`（exit 1，追加 `rejections.jsonl`）。正式决策
  禁止覆盖（语义哈希不一致 exit 2）。
- `bin/ar holdout --candidate`（gate accept 后）：消费
  `compare_holdout.json` 写正式判定——confirmed → `holdout_confirmed`
  （exit 0）；regressed → `rejected`（exit 1，入拒绝记录）。
- `bin/ar stage`：要求 gate accept + holdout confirmed；写
  `staging/<candidate_id>/stage_record.json` 并把 best_skill 更新为该候选
  （current / live 不变，三者分离）。
- `bin/ar promote --apply`：守卫链（best 匹配 → `--apply` → `--approval` →
  `--expected-current-hash` == `live_skill.skill_hash` → 磁盘现哈希无漂移 →
  候选目录哈希 == best → 按 `evaluation.publish_env` 环境锁）任一失败即
  `blocked`（exit 2，修复后 `resume`）；通过后备份核验
  （`staging/<id>/backup/`）再逐文件原子写入候选内容，写后校验失败自动从
  备份恢复并 `blocked`；成功写 `promotion_receipt.json`（`mode=applied`、
  `applied=true`、`backup_ref`、`rollback_pointer`），**live_skill 更新为
  候选哈希**——`--apply` 与人工审批缺一不可，没有自动生产发布。

详见 `references/gate-policy.md` 与 `references/artifact-layout.md`。

## 测试

```bash
python3 -m unittest discover tests
```
