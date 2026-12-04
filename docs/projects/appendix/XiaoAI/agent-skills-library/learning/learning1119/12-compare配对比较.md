# 12 · compare.py：配对比较 —— "逐题对卷"的裁判

本篇拆解 [autoresearch/compare.py](../../iot-skill-autoresearch/autoresearch/compare.py)
（237 行）。它只有一个使命：**拿候选和基线逐题对卷，产出一份精确的"成绩单"**。
判定权在 gate / holdout——compare 只算分，不判卷。

---

## 一、为什么需要 compare？只看总分不行吗？

假设可用率都是 60%。只看总分："打平，没进步。"

逐题一看：一道从坏变好（win），一道从好变坏（loss）——进步和退化**互相抵消**了。
而退化的那道恰好是高频场景，上线后事故率暴增。

**总分掩盖了关键信息，配对比较才能看到真相。**

---

## 二、compare 在流水线中的位置

```
compile ──产出──→ candidates/cand-0001/skill/ (候选技能)
                    │
                    ▼
              ┌─── compare ───┐
              │               │
    评测目录(基线)    评测目录(候选)
              │               │
              ▼               ▼
         归一化          归一化
              │               │
              └───── 对比 ────┘
                    │
                    ▼
          compare_selection.json  (成绩单)
                    │
                    ▼
              gate / holdout (判卷)
```

**核心设计**：compare 是**算分员**，gate 是**裁判**。算分的不判卷，判卷的不算分
——防止"既当运动员又当裁判"。

---

## 三、配对口径：`paired_compare()` (L63-78)

### 逐题对卷规则

| 基线 usable  | 候选 usable | 结果              | 含义             |
| ------------ | ----------- | ----------------- | ---------------- |
| false        | true        | **win**     | 从坏变好         |
| true         | false       | **loss**    | 从好变坏         |
| true         | true        | tie               | 都好             |
| false        | false       | tie               | 都差             |
| 任一侧未计分 | —          | **unknown** | 数据缺失，不参与 |

### 真实数据走一遍

以 `compare_evals/selection/` 为例：

| case     | 基线分数 | 基线 usable | 候选分数 | 候选 usable | 配对结果      |
| -------- | -------- | ----------- | -------- | ----------- | ------------- |
| case-101 | 1        | false       | 4        | true        | **win** |
| case-102 | 4        | true        | 4        | true        | tie           |

```
paired_counts = {wins: 1, losses: 0, ties: 1, unknown: 0}
availability_delta = 候选可用率(1.0) − 基线可用率(0.5) = +0.5
```

**配对净胜**（`paired_net_wins`）= wins − losses = 1

> 关键：不是只看可用率的差值。可能可用率涨了，但实际是"1 win + 2 losses"
> ——赢了一道大题，输了两道小题，净胜 -1，照样不合格。

---

## 四、六道守卫：compare 不只是比分数

`cmd_compare()` 在比分数之前，有一串**完整性检查**，任何一道不过就 exit 2：

### 守卫 1：状态检查 (L113)

```python
state = rc.require_state(*_REQUIRED_STATE[split])
# selection 要求: candidate_ready 或 gated
# holdout 要求:   gated 或 holdout_confirmed
```

不同切分有不同的前置状态——holdout 必须在 gate accept **之后**才能跑。

### 守卫 2：上游哈希链 (L117-118)

```python
split_manifest = load_and_verify_split_manifest(rc)  # 切分清单对账
load_and_verify_skill_manifest(rc)                    # 技能清单对账
```

确认冻结的实验材料没被偷改。

### 守卫 3：候选目录防篡改 (L120-133)

```python
candidate_hash = record["candidate_skill_hash"]   # 编译时记录的哈希
actual_hash = skill_aggregate_hash(cand_dir)      # 现在重算
if actual_hash != candidate_hash:
    raise ContractError("候选目录哈希漂移…（候选被篡改，拒绝比较）")
```

compile 产出候选后，有人偷偷改了候选里的文件？**哈希对不上，拒绝比较。**

### 守卫 4：严格切分门禁 (L149-150)

```python
_strict_split_gate(baseline_norm, split)   # 基线评测目录用例集必须 = 冻结切分
_strict_split_gate(candidate_norm, split)  # 候选评测目录同理
```

多一个、少一个用例都 exit 2。防止偷换考题。

### 守卫 5：绑定证明 (L86-104)

```python
def _load_binding(proof_path, candidate_hash):
    # 外部出具的 JSON: "评测环境确实加载了这个候选哈希"
    loaded = proof.get("candidate_skill_hash")
    if loaded != candidate_hash:
        raise ContractError("绑定证明的候选哈希不一致（远程环境加载的不是本候选）")
```

**部署回执不等于加载证明**。缺了证明 → `binding.verified=false` → 门禁只能 blocked。
证明里的哈希和候选不一致 → exit 2（评错版本了）。

### 守卫 6：基础设施失败检测 (L81-83)

```python
def has_infra_failure(normalized) -> bool:
    return any(flags & HARD_INFRA_FLAGS for case in ...)
    # HARD_INFRA_FLAGS: missing_eval_result, remote_failed, ...
```

评测环境挂了、数据文件丢了 → `infra_failed=true` → 门禁只能 blocked。
**基础设施故障不是技能的错**，不能拿它做业务判定。

---

## 五、prescreen：门禁预检 (L177-181)

compare 不只是产出数据，还会**提前跑一遍门禁检查**：

```python
hard_ok, hard_failed = hard_checks(facts, cfg["gate"])     # 硬检查
accepted, accept_failed = accept_checks(facts, cfg["gate"]) # 软检查
holdout_regressed = (delta < 0 or paired_net_wins(counts) < 0) if split == "holdout" else None
```

`prescreen` 字段记录了预检结果，但**不做判定**——真正判定的是 gate / holdout。
这样设计的好处：compare 的产物里已经标注了"能不能进 holdout"
（`eligible_for_holdout: hard_ok and accepted`），下游流程更清晰。

---

## 六、selection 和 holdout 的区别

两个切分**共用同一实现**，只是语义不同：

|          | selection                       | holdout                           |
| -------- | ------------------------------- | --------------------------------- |
| 前置状态 | `candidate_ready` / `gated` | `gated` / `holdout_confirmed` |
| 用途     | 模拟卷——候选比选              | 绝密卷——泛化确认                |
| 额外产出 | `eligible_for_holdout`        | `holdout_regressed`             |
| 被谁消费 | `gate` 命令                   | `holdout` 命令                  |

`holdout_regressed` 的判据：`delta < 0 或 净胜 < 0`——**退化就是退化**，
不看百分比，只看方向。

---

## 七、产物结构

`compare_selection.json` 的关键字段（真实数据）：

```json
{
  "split": "selection",
  "candidate_skill_hash": "sha256:000ab596...",
  "baseline_skill_hash": "sha256:0f05fca6...",
  "baseline_eval": {
    "eval_dir": ".../compare_evals/selection/baseline",
    "eval_dir_hash": "sha256:927dece7...",
    "normalized_ref": "normalized/selection_baseline_normalized_eval.json"
  },
  "candidate_eval": {
    "eval_dir": ".../compare_evals/selection/candidate",
    "eval_dir_hash": "sha256:697418e4...",
    "normalized_ref": "normalized/selection_candidate_normalized_eval.json"
  },
  "binding": {"verified": true, "proof_candidate_hash": "sha256:000ab596..."},
  "lint_passed": true,
  "infra_failed": false,
  "paired_counts": {"wins": 1, "losses": 0, "ties": 1, "unknown": 0},
  "availability_delta": 0.5,
  "scored_coverage": 1.0,
  "prescreen": {
    "hard_checks": {"result": true, "failed_checks": []},
    "accept_checks": {"result": true, "failed_checks": []},
    "eligible_for_holdout": true
  },
  "holdout_regressed": null
}
```

**每个数字都有出处**：eval_dir_hash 证明评测数据版本，candidate_skill_hash
证明候选版本，normalized_ref 指向归一化产物——一切都可审计。

---

## 八、compare 的"不推进状态"设计

compare **不推进状态机**——它只写产物，状态迁移留给 gate / holdout。

```
compare(不迁移) → gate(迁移) → compare(不迁移) → holdout(迁移)
```

**为什么？** 因为 compare 可能跑多次（selection + holdout），
如果它推进状态，run 就没法区分"比完了"和"比好了"。
算分的不判卷，判卷的才算数。

---

## 九、调试技巧

**compare 报 exit 2？** 按顺序检查：

1. 状态对不对？selection 要在 `candidate_ready` 之后
2. 候选目录有没有被改？重算哈希看看
3. 评测目录用例集对不对？和冻结切分对比
4. 绑定证明的哈希对不对？
5. 评测目录是不是空的？

**想知道为什么某个 case 是 win 而不是 tie？**
看归一化产物里该 case 的 `usable` 字段——翻转了就是 win/loss。

**想自己造一个 holdout 退化的例子？**
把 `compare_evals/holdout/candidate/cases/case-201/eval_result.json` 的分数改成 1
——holdout 比较就会 `delta < 0` → `holdout_regressed=true`。

---

## 十、关键源码索引

| 函数                     | 行号 | 干什么                                         |
| ------------------------ | ---- | ---------------------------------------------- |
| `_strict_split_gate()` | L51  | 评测目录用例集 ≠ 冻结切分 → exit 2           |
| `paired_compare()`     | L63  | **逐题配对比较**（usable 翻转）          |
| `has_infra_failure()`  | L81  | 检测基础设施故障标记                           |
| `_load_binding()`      | L86  | 加载绑定证明 + 哈希对账                        |
| `cmd_compare()`        | L107 | 命令入口（六道守卫 → 归一化 → 配对 → 产出） |

---

## 十一、自测

1. 一道 case 基线 2 分、候选 3 分，配对结果是什么？为什么？
2. 候选可用率涨了 5%，但配对净胜是 -2，能 accept 吗？
3. 为什么 compare 不推进状态机？
4. 绑定证明缺失时，compare 会报错吗？gate 会怎么判？
5. 评测目录多了一个不在冻结切分里的用例，compare 会怎样？

<details><summary>答案</summary>

1. **win**（假设 usable_rule=score_gte_3）。基线 2 分不可用，候选 3 分可用
   ——usable 翻转了。如果 usable_rule 不同，结果可能不同。
2. **不能**。accept 要求 `paired_net_wins >= min_paired_net_wins`（默认 1），
   净胜 -2 不达标。可用率可能被少数"高价值"用例拉高，但输的用例更多
   ——配对比较就是防这种"虚假繁荣"。
3. 因为 compare 可能跑两次（selection + holdout），而且它只"算分"不"判卷"。
   状态迁移由 gate / holdout 执行。算分的不判卷，防止既当运动员又当裁判。
4. compare **不报错**——绑定证明缺失 → `binding.verified=false`，正常产出
   比较结果。但 gate 检查硬约束时发现 `binding_verified=false` → 只能
   **blocked**（exit 2），不出业务结论。
5. `_strict_split_gate` 报 exit 2：`unexpected_case_ids`，拒绝比较。
   多一个也不行——防止偷换考题。

</details>

> 上一篇：[11-闭环Pipeline.md](11-闭环Pipeline.md) —— 模块怎么串成闭环。
> 相关：[07-门禁与发布.md](07-门禁与发布.md) —— gate 怎么消费 compare 的产物。
