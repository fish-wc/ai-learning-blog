# 可用率门禁策略（精简方案 v0.12）

本文把“门禁”理解为候选版本进入暂存或受控发布前的判断规则。文中的 `case` 是评测用例；
机器字段保留英文，正文按中文含义表述。

门禁的可执行实现唯一落在 `autoresearch/gate.py`（唯一写 `gate_decision.json`
与 `rejections.jsonl`）；本文是与之对应的人读契约。阈值全部来自运行配置的
`gate` 组，不硬编码。

## 指标层次

### 1. 硬检查（证据 / 环境完整性）

以下属于**事实不足**而非业务退化，一律进入 `blocked`，不生成候选业务结论：

- 候选版本未实际加载或证据链断裂（`binding_verified=false`）；
- 静态检查未通过（`lint_passed=false`）；
- 基础设施失败（`infra_failed=true` 且配置 `block_on_infra_failure=true`）；
- 评分覆盖率低于 `gate.min_scored_coverage`。

`blocked` 不能改写成 `reject`；必须补齐事实后 `resume` 回到
`candidate_ready` 重新判定。blocked 不写 `rejections.jsonl`（它不是业务结论）。

### 2. 主指标：可用率

```text
usable(case) = score(case) 满足配置 metrics.usable_rule（当前样例 score_gte_3）
availability_rate = count(usable cases) / count(all imported cases)
```

- 可用性判定规则由配置 `metrics.usable_rule` 提供，优化器核心不写死阈值；
- 缺失分数、远程失败、取消和导出不完整的评测用例计入全量主指标分母，
  但必须作为数据质量单独报告；
- 保留条件（accept_checks，全部满足才 `accept`）：
  - `availability_delta > 0`——v0.12 只有**严格改善**当前版本的候选才被保留
    （非劣不够）；
  - `availability_delta >= gate.min_availability_delta`；
  - `paired_net_wins = wins - losses >= gate.min_paired_net_wins`（默认 1）；
  - `holdout_regressed is not true`——holdout 非退化。

### 3. 切分职责

- `analysis`：只读反思的输入（基线失败分析），不参与门禁数值；
- `selection`：候选与当前版本的配对比较（`availability_delta`、
  `paired_counts` 的来源）——由 `compare --split selection` 产出
  `compare_selection.json`，`gate --candidate` 派生事实进行判定；
- `holdout`：泛化确认。**holdout 不参与候选生成**；只有 selection 资格满足
  （gate accept，状态 `gated`）后才允许运行——`compare --split holdout`
  产出 `compare_holdout.json`，再由 `holdout --candidate` 写出正式判定
  `holdout_decision.json`（confirmed / regressed）。门禁事实中
  `holdout_regressed=null` 表示 holdout 未运行（合法，派生模式恒为 null，
  理由记为“holdout 待确认”）；`holdout_regressed=true` 时业务结论为
  `reject`（`--facts` 模式下由 gate 直接拒绝；派生流程中由 holdout 命令
  拒绝，事件 `gate_reject` 入 `rejections.jsonl`）。

### 4. 效率指标（当前不纳入门禁）

步骤数、轮次数、工具调用次数、延迟和总令牌数目前只允许作为轨迹诊断字段保留，
暂不作为优化目标、主指标或自动发布门禁。

## 决策规则（三类 action）

| `action` | 条件 | exit |
|---|---|---|
| `accept` | 硬检查全过，且保留条件全过（selection 严格改善；派生模式下 holdout 待确认，由后续 `holdout` 命令完成泛化确认）。只表示候选具备 holdout 资格，不改变 current / live。 | 0 |
| `reject` | 硬检查全过但证据完整未改善（任一保留条件不过），或 holdout 明确退化（`--facts` 模式）。 | 1 |
| `blocked` | 硬检查任一不过（绑定 / lint / 基础设施 / 覆盖率）；补齐事实后重新判定。 | 2 |

`holdout --candidate` 的判定（`gated` + accept 后）：

| `action` | 条件 | exit |
|---|---|---|
| `confirmed` | compare_holdout 硬检查全过且 `holdout_regressed=false` → `holdout_confirmed`，可 `stage`。 | 0 |
| `regressed` | `holdout_regressed=true` → `rejected`（业务拒绝，追加 `rejections.jsonl`）。 | 1 |
| （不出判定） | compare_holdout 缺失、候选 / 哈希与门禁决策不符或硬检查不过 → 契约失败，停留 `gated`。 | 2 |

## 拒绝也是反馈：rejections.jsonl

`reject` 时把 `{candidate_id, candidate_skill_hash, gate_action, reason,
availability_delta, paired_counts, scored_coverage, holdout_regressed,
evidence_refs, gate_decision_ref}` 追加进 `<run_dir>/rejections.jsonl`
（同语义内容去重——幂等）。holdout 退化拒绝同样入档：`gate_action=regressed`，
`gate_decision_ref` 指向 `candidates/<candidate_id>/holdout_decision.json`。
后续轮次的反思应读取该文件，避免重复提出已被拒绝的候选方向。

## 决策不可覆盖

`gate_decision.json` 与 `candidates/<candidate_id>/holdout_decision.json`
都是正式产物：已存在且语义哈希一致则幂等跳过；不一致即 exit 2，
**禁止覆盖**。需要重判时先人工归档旧决策（`blocked` 决策亦然：
`resume` 回 `candidate_ready` 后归档旧决策再重跑 `gate`）。

> 旧枚举（`accept_current_best` / `manual_review` / `accept_new_best` 等）
> 已废弃；历史产物如出现旧枚举一律视为契约失败（exit 2）。
