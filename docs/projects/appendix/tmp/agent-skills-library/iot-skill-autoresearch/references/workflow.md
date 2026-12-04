# 工作流程与状态流转（精简方案 v0.12）

状态机的正式契约是 `references/state-transitions.md`（12 状态，数据驱动实现于
`autoresearch/runctl.py` 的 `TRANSITIONS`）；本文件只做人读导览，不另行枚举状态。
两者不一致时以代码与 state-transitions.md 为准并提 issue。

## 主链路导览

```text
created → baseline_frozen → evidence_ready → proposal_ready
  → candidate_ready → gated → holdout_confirmed → staged → promoted
```

- 出口 / 异常：`rejected`、`blocked`、`cancelled`（终态：`promoted` /
  `rejected` / `cancelled`，拒绝一切事件含 resume）；
- `candidate_ready` 之后候选的远程评测由外部流程完成，`compare` 消费其导出
  目录与加载证明产出比较产物（不推进状态机）；门禁 / holdout 判定只消费
  比较产物；25 状态远程编排不纳入 MVP；
- 完整（状态， 事件）→ 下一状态表、通配事件、resume 规则与不变量见
  `references/state-transitions.md`。

## 阶段导览

### 只读分析（阶段 2 已实现）

只读取目标技能和基线 **analysis 切分**评测目录，分两步完成“脚本准备 →
Agent 起草 → 脚本校验落盘”：

1. `bin/ar analyze prepare --run <dir> --eval-dir <dir>`：上游哈希链重验
   （split / skill manifest）→ 归一化 → 严格 analysis 门禁（评测目录用例集
   与冻结清单精确相等，多 / 少 / 错位即 exit 2，不写产物、不推进状态）→
   确定性证据包 `analysis/evidence_pack.json`（轨迹事实、确定性根因层次、
   证据质量、反思资格、冻结章节清单）。prepare 不推进状态机。
2. Agent 基于证据包起草 `analysis_draft.json`
   （`schemas/analysis_draft.schema.json`：模式聚簇、缺陷事实、章节映射）；
3. `bin/ar analyze collect --run <dir> --draft <file>`：重验上游链路与输入
   哈希 → 校验草稿 → 合并（确定性事实优先，冲突显式记录）→ 写
   `analysis/evidence_set.json` / `evidence_index.jsonl` / `report.md` →
   推进 `baseline_frozen → evidence_ready`。

禁止生成补丁；禁止读取 selection / holdout 结果做反思。

### 提出修改与候选编译（阶段 3 已实现）

1. Agent 基于 EvidenceSet 的正式章节映射（`section_mapping.status=mapped`）
   起草 EditProposal（`schemas/edit_proposal.schema.json`：多编辑、证据引用
   闭合、预算声明）；
2. `bin/ar propose --run <dir> --draft <file>`：schema + 自绑定 / 父版本 /
   证据集哈希校验 → 证据引用闭合 → 预算确定性重算与上限
   （`optimization.max_edits_per_candidate` / `max_changed_chars`；整文件
   重写须配置 `allow_full_rewrite`）→ 落盘
   `proposals/<candidate_id>/edit_proposal.json` → `proposal_ready`。
   MVP 一次只优化一个候选；
3. `bin/ar compile --run <dir> --candidate <id>`：在
   `candidates/<id>/skill/` 内按 `exact_unique` 锚点应用编辑（命中 0 次 /
   多次 / 空操作候选一律 exit 2，不触碰当前生效技能）→ lint（不过则报告
   落盘后 exit 2，不迁移）→ 写 `skill.diff` / `lint_report.json` /
   `compile_record.json`（含 `candidate_skill_hash`）→ `candidate_ready`。
   候选可查看 diff、可重复编译（逐字节幂等）、候选目录漂移 fail-closed。

### 远程评测与配对比较（阶段 4 已实现本地侧）

候选按配置声明的外部委托技能执行远程评测（委托边界见
`references/agent-eval-integration.md`：实际加载技能哈希证明是结果进入
门禁的前置条件）。导出目录回到本地后：

1. `bin/ar compare --run <dir> --candidate <id> --split selection
   --baseline-eval <dir> --candidate-eval <dir> [--binding-proof <file>]`：
   归一化双侧 → 严格切分门禁 → usable 翻转配对比较 →
   `candidates/<id>/compare_selection.json`（不推进状态机）；
2. `bin/ar gate --run <dir> --candidate <id>`（派生模式）：由
   `compare_selection.json` 构建事实（`holdout_regressed=null`，
   “holdout 待确认”）→ accept / reject / blocked 三分流；
   reject 追加 `rejections.jsonl`；`--facts` 人工事实文件模式保留。

### holdout 泛化确认与受控发布（阶段 5 已实现）

1. selection 资格满足（`gated` + accept）后才允许：
   `bin/ar compare --split holdout ...` → `compare_holdout.json`
   （`holdout_regressed` = delta < 0 或净胜 < 0）；
2. `bin/ar holdout --run <dir> --candidate <id>`：confirmed →
   `holdout_confirmed`；regressed → `rejected`（exit 1，入
   `rejections.jsonl`）；
3. `bin/ar stage --run <dir> --candidate <id>`：要求 gate accept + holdout
   confirmed；写 `staging/<id>/stage_record.json`，更新 best_skill
   （current / live 不变）——current、best、live 三者分离；
4. `bin/ar promote --run <dir> --candidate <id> --apply --approval <id>
   --expected-current-hash sha256:<hex>`：守卫链（best 匹配 → `--apply`
   → 审批 → 期望哈希 == live_skill → 磁盘现哈希无漂移 → 候选目录哈希 ==
   best → 按 `evaluation.publish_env` 环境锁）任一失败即 `blocked`
   （exit 2，修复后 `resume`）；通过后先完整备份并核验
   （`staging/<id>/backup/`），再逐文件原子写入候选内容，写后校验失败
   自动从备份恢复并 `blocked`；成功写
   `staging/<id>/promotion_receipt.json`（`mode=applied`、`applied=true`、
   `backup_ref`、`rollback_pointer`），live_skill 更新为候选哈希。
   **没有自动生产发布**：`--apply` 与人工审批缺一不可。

## 失败处理

- 远程任务未完成（`remote_failed`）：保留 `task_id`，不伪装成评测器业务 0 分；
  路由层次为 `infrastructure`，证据质量 `insufficient`；如该用例进入全量
  可用率统计，则作为未评分且不可用计入分母，并单独记录数据质量标记。
- 导出目录用例集与冻结 analysis 不一致：analyze prepare 直接 exit 2
  （严格门禁），不写产物、不推进状态——不存在“静默过滤后照常分析”。
- 评测器评分理由 `reasoning` 与交互轨迹 `trajectory` 冲突：确定性轨迹事实
  优先，草稿不同结论记入用例 `conflicts[]`（`deterministic_wins`），不静默取舍。
- 轨迹截断（`truncated=true`）：已观察到的正向事实（工具错误、重复调用）仍然
  有效；负向事实（无最终回复）不得断言，无其他强证据时保持 `unknown` 并记
  `trace_truncated_before_terminal_event`。
- 候选版本未被远程环境加载：结果不可用于门禁；只有加载证明校验通过，
  才允许把结果标记为候选版本评测结果（`compare --binding-proof` 缺失时
  `binding.verified=false`，prescreen 硬检查不过，门禁只能 blocked）。
- 当前生效技能哈希与快照不一致：analyze prepare fail-closed（基线漂移
  exit 2）；promote 的 `--expected-current-hash` 与 `live_skill.skill_hash`
  不一致、或磁盘现哈希在守卫检查间漂移，即默认阻断（`blocked`）。
