# 状态转移表（精简方案 v0.12 最小闭环）

状态机实现在 `autoresearch/runctl.py` 的 `TRANSITIONS`（数据驱动，键为
`(state, event)`）。本文件是与之对应的人读契约；两者不一致时以代码为准并提 issue。

## 状态全集（12）

- 主链路：`created → baseline_frozen → evidence_ready → proposal_ready →
  candidate_ready → gated → holdout_confirmed → staged → promoted`
- 出口 / 异常：`rejected`、`blocked`、`cancelled`
- 终态：`promoted`、`rejected`、`cancelled`（终态拒绝一切事件，含 resume）
- 可恢复态：`blocked`（只接受 resume）

25 状态完整远程编排（handoff / 部署确认 / 远程 regression 等）不纳入 MVP；
候选的远程评测由外部流程完成，`compare` 消费其导出目录与加载证明产出
比较产物，门禁 / holdout 判定只消费比较产物。

## 主链路转移

| 当前状态 | 事件 | 下一状态 | 触发命令（阶段） |
|---|---|---|---|
| created | snapshot | baseline_frozen | snapshot（0） |
| baseline_frozen | analyze | evidence_ready | analyze collect（2；prepare 不推进状态） |
| evidence_ready | propose | proposal_ready | propose（3） |
| proposal_ready | compile | candidate_ready | compile（3） |
| candidate_ready | gate | gated | gate accept（4；compare --split selection 不推进状态） |
| candidate_ready | gate_reject | rejected | gate reject（4） |
| gated | holdout | holdout_confirmed | holdout confirmed（5；compare --split holdout 不推进状态） |
| gated | gate_reject | rejected | holdout regressed（5，按业务拒绝入 `rejections.jsonl`） |
| holdout_confirmed | stage | staged | stage（5） |
| staged | promote | promoted | promote --apply（5） |

`run create` 落态为 `created` 并写入唯一的首事件（`run_create`，seq=1）。

资格顺序约束（由命令前置状态保证，不在状态机表内）：

- `compare --split selection` 要求 `candidate_ready` / `gated`；
- `compare --split holdout` 要求 `gated` / `holdout_confirmed`——selection
  资格满足（gate accept）之前不得运行 holdout；
- `gate --candidate <id>`（派生模式）消费 `compare_selection.json`；
- `holdout --candidate <id>` 消费 `compare_holdout.json`；
- `stage` 要求 gate action == `accept` 且 holdout action == `confirmed`。

## 通配事件（block / cancel）

`block`、`cancel` 可从任意非终态、且非 `blocked` 自身的状态触发，分别进入
`blocked` / `cancelled`。进入 `blocked` 时写入
`run_state.blocking = {reason, from_state, at}`，供 resume 校验。

## resume

- 仅允许从 `blocked` 触发，且只能回到 `blocking.from_state` 记录的状态——
  不许跳转到任意历史状态。
- `blocking` 缺失或与目标不符 → exit 3。

## 不变量

1. 每次转移持 run 级锁（`<run_dir>/.run.lock`）；锁不可用 exit 2。
2. 事件追加到 `events.jsonl`，序号 1..N 连续；`run_state.event_seq` 必须等于
   日志尾号，不一致 exit 2（拒绝在断号日志上继续推进）。
3. 非法（状态， 事件）组合 → `TransitionError` → exit 3。
4. `run_state.json` 只允许 `runctl.py` 写入；其他模块更新业务字段必须经
   `RunControl.update_state_fields`（禁止改 `state` / `event_seq` / `blocking`）。

## 技能引用不变量（current / best / live 分离）

- `current_skill`：当前比较对象；snapshot 后 = 基线（`source=baseline`），
  本轮循环内不变。
- `best_skill`：选择切分上通过门禁且 holdout 确认的候选；只有 `stage` 更新
  （`{candidate_id, skill_hash}`）。
- `live_skill`：当前生效版本；snapshot 冻结为基线哈希，只有
  `promote --apply` 在审批 + 哈希校验 + 环境锁 + 备份核验全部通过后，
  逐文件原子写入候选内容并把 live_skill 更新为候选哈希（回执
  `mode=applied`、`applied=true`，附 `backup_ref` 与 `rollback_pointer`）。
