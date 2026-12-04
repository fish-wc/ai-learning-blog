# 13 · gate.py：门禁判定 —— "验收官"的三态决策

本篇拆解 [autoresearch/gate.py](../../iot-skill-autoresearch/autoresearch/gate.py)
（374 行）。它是整个流水线里**唯一有权说"行/不行/这次不算"的模块**，
也是 `rejections.jsonl`（拒绝记录）的唯一写入者。

---

## 一、gate 的职责：回答一个问题

> **这个候选到底该不该保留？**

它不像 compare 那样"算分"——它**判卷**。输入是成绩单（facts），
输出是三态结论之一：

| 结论              | 含义           | exit code | 状态迁移        |
| ----------------- | -------------- | --------- | --------------- |
| **accept**  | 严格改善，保留 | 0         | → `gated`    |
| **reject**  | 业务上不行     | 1         | → `rejected` |
| **blocked** | 这次不算       | 2         | → `blocked`  |

**三态的本质区别**：accept/reject 是**业务结论**（候选好不好），
blocked 是**环境结论**（证据够不够）。把 blocked 说成"候选不行"就违反了
"门禁不伪造结论"。

---

## 二、决策表：先硬检查，后软检查

`decide()` (L102-127) 是核心判定逻辑，只有一张**两层决策表**：

```
输入: facts(门禁事实) + gate_cfg(阈值配置)
  │
  ├─ 第一层: hard_checks (证据/环境完整性)
  │    binding_verified = true?
  │    lint_passed = true?
  │    infra_ok = true? (或配置不 block_on_infra_failure)
  │    scored_coverage >= min_scored_coverage?
  │    │
  │    ├─ 任一不过 → blocked (exit 2)
  │    │   "证据或环境不完整，不出业务结论"
  │    │
  │    └─ 全过 → 进入第二层
  │
  └─ 第二层: accept_checks (业务改善判定)
       availability_delta > 0?              ← 严格改善，不是"打平就行"
       availability_delta >= min_availability_delta?
       paired_net_wins >= min_paired_net_wins?
       holdout_regressed is not True?       ← holdout 不能退化
       │
       ├─ 全过 → accept (exit 0)
       ├─ holdout_regressed=True → reject (exit 1)
       │   "holdout 明确退化"
       └─ 其他未过 → reject (exit 1)
           "证据完整但未改善当前版本"
```

### 用真实数据走一遍

**accept 分支**（`facts-accept.json`）：

```
hard_checks:
  binding_verified = true ✓
  lint_passed = true ✓
  infra_ok = true ✓
  scored_coverage = 0.95 >= 0.9 ✓

accept_checks:
  availability_delta = 0.05 > 0 ✓         ← 严格改善
  0.05 >= 0.0 ✓
  paired_net_wins = 15-9 = 6 >= 1 ✓
  holdout_regressed = false ✓

→ accept
```

**reject 分支**（`facts-reject.json`）：

```
hard_checks: 全过 ✓

accept_checks:
  availability_delta = 0.0 > 0 ✗          ← 打平，不是改善
  paired_net_wins = 12-12 = 0 >= 1 ✗      ← 净胜不够

→ reject
```

**blocked 分支**（`facts-blocked.json`）：

```
hard_checks:
  binding_verified = false ✗               ← 绑定未验证

→ blocked（连第二层都不用看）
```

---

## 三、两种事实来源

gate 有两种模式获取"成绩单"：

| 模式               | 命令                           | 事实来源                      | holdout_regressed    |
| ------------------ | ------------------------------ | ----------------------------- | -------------------- |
| **派生模式** | `gate --candidate cand-0001` | 读 `compare_selection.json` | 恒为 `null`        |
| **手工模式** | `gate --facts facts.json`    | 人工/测试提供的 JSON          | 可填 true/false/null |

派生模式（L175-188）自动从 compare 产物构建事实：

```python
def _facts_from_compare(compare: dict) -> dict:
    return {
        "candidate_id": compare["candidate_id"],
        "candidate_skill_hash": compare["candidate_skill_hash"],
        "binding_verified": compare["binding"]["verified"],
        "lint_passed": compare["lint_passed"],
        ...
        "holdout_regressed": None,  # ← 派生模式恒为 null
    }
```

**为什么恒为 null？** 因为 gate 跑的时候 holdout 还没跑——
selection 资格不满足时本来就不该跑 holdout（别浪费留出数据）。
`null` = "还没跑"，是合法中间态。

---

## 四、正式决策禁止覆盖

这是 gate 最重要的安全机制之一（L262-269）：

```python
result = write_artifact_idempotent(rc.run_dir / GATE_DECISION_FILE, decision)
# write_artifact_idempotent 的语义:
#   已存在且语义哈希一致 → skipped_identical (幂等跳过)
#   已存在但内容不同 → ArtifactConflictError → exit 2 (拒绝覆盖)
```

**一旦写下 gate_decision.json，就不能改了**。想重判？

```
mv gate_decision.json gate_decision.blocked.archived.json   # 人工归档
python3 drive_state.py <run_dir> resume                      # 回到 candidate_ready
bin/ar gate --run <run_dir> --facts new_facts.json           # 重新判定
```

防止"事后篡改决策"——审计链不能断。

---

## 五、拒绝也是反馈：`rejections.jsonl`

reject 时会追加一条记录（L274-283）：

```python
if action == "reject":
    record = build_rejection_record(state, decision)
    rejection = append_rejection(rc.run_dir, record)  # 幂等追加
    rc.transition("gate_reject", ...)
```

记录长这样：

```json
{
  "candidate_id": "cand-0002",
  "gate_action": "reject",
  "reason": "证据完整但未改善当前版本（accept 未过 ['availability_improved', 'paired_net_wins']）",
  "availability_delta": 0.0,
  "paired_counts": {"wins": 12, "losses": 12, "ties": 3, "unknown": 1},
  "gate_decision_ref": "gate_decision.json"
}
```

**为什么要记？** 下一轮分析时，Agent 可以参考这些记录："上一轮这么改没效果，
别重蹈覆辙。"——**拒绝也是反馈**。

注意 `append_rejection` 是幂等的（L153-166）：同候选同内容重复追加时跳过，
不会写重复记录。

---

## 六、holdout：独立的第二道关

`cmd_holdout()` (L293-374) 是 gate.py 里的第二个命令，专门做**泛化确认**：

```
前置: gated + gate_decision.action == "accept"
  │
  ├─ 校验 gate_decision 的 candidate_id 匹配
  ├─ 校验 gate_decision.action == "accept" (不是 accept 不许跑 holdout)
  ├─ 消费 compare_holdout.json
  │
  ├─ hard_checks 不过 → ContractError (exit 2, 不写判定, 不迁移)
  │
  ├─ holdout_regressed = (delta < 0 或 净胜 < 0)
  │   │
  │   ├─ True → "regressed" → rejected + rejections.jsonl (exit 1)
  │   └─ False → "confirmed" → holdout_confirmed (exit 0)
  │
  └─ 写 holdout_decision.json (candidates/<cid>/ 下)
```

**关键设计**：holdout 和 gate 是**两道独立的关**——

|        | gate (selection)       | holdout                        |
| ------ | ---------------------- | ------------------------------ |
| 考什么 | 模拟卷——候选比选     | 绝密卷——泛化确认             |
| 判什么 | 严格改善吗？           | 没变坏吗？                     |
| 产物   | `gate_decision.json` | `holdout_decision.json`      |
| 位置   | run 根目录             | `candidates/<cid>/` 下       |
| 终态   | accept → gated        | confirmed → holdout_confirmed |

**两关都过才作数**：selection 说"变好了" + holdout 说"没变坏"。

---

## 七、决策产物结构

`gate_decision.json`（真实数据）：

```json
{
  "action": "accept",
  "hard_checks": {"result": true, "failed_checks": []},
  "accept_checks": {"result": true, "failed_checks": []},
  "paired_counts": {"wins": 1, "losses": 0, "ties": 1, "unknown": 0},
  "availability_delta": 0.5,
  "scored_coverage": 1.0,
  "holdout_regressed": null,
  "thresholds_used": {
    "min_scored_coverage": 0.9,
    "min_availability_delta": 0.0,
    "min_paired_net_wins": 1,
    "block_on_infra_failure": true
  },
  "reason": "候选在 selection 上严格改善当前版本（holdout 待确认）",
  "upstream": {"skill_hash": "sha256:0f05fca6...", "split_manifest_hash": "sha256:194c..."}
}
```

**每个字段都可审计**：`thresholds_used` 记录了"当时用的阈值"（事后调参改不了历史）、
`upstream` 记录了上游哈希（结论绑定哪版材料）。

---

## 八、holdout_decision.json 结构

```json
{
  "action": "confirmed",   // 或 "regressed"
  "candidate_id": "cand-0001",
  "candidate_skill_hash": "sha256:000ab596...",
  "availability_delta": 0.0,
  "paired_counts": {"wins": 0, "losses": 0, "ties": 1, "unknown": 0},
  "reason": "holdout 非退化，泛化确认通过，候选可进入 staged",
  "compare_ref": "compare_holdout.json"
}
```

---

## 九、调试技巧

**gate 报 exit 2？** 依次排查：

1. `binding_verified` 是不是 false？→ 需要绑定证明
2. `lint_passed` 是不是 false？→ compile 的 lint 没过
3. `infra_failed` 是不是 true？→ 评测环境故障
4. `scored_coverage` 是不是 < 阈值？→ 太多用例没计分

**gate 报 exit 1（reject）？** 看 `reason` 字段里的 `accept 未过 [...]`：

- `availability_improved` → 可用率没涨
- `paired_net_wins` → 配对净胜不够
- `holdout_non_regression` → holdout 退化了

**想重判？** 先归档旧决策：`mv gate_decision.json gate_decision.blocked.archived.json`
然后 resume 回 candidate_ready，再跑 gate。

---

## 十、关键源码索引

| 函数                         | 行号 | 干什么                                        |
| ---------------------------- | ---- | --------------------------------------------- |
| `FACTS_SCHEMA`             | L39  | 门禁事实的字段契约                            |
| `paired_net_wins()`        | L70  | 配对净胜 = wins − losses                     |
| `hard_checks()`            | L74  | **硬检查**：证据/环境完整性             |
| `accept_checks()`          | L87  | **软检查**：业务改善判定                |
| `decide()`                 | L102 | **两层决策表** → accept/reject/blocked |
| `build_rejection_record()` | L130 | 拒绝记录构造                                  |
| `append_rejection()`       | L153 | 幂等追加拒绝记录                              |
| `_facts_from_compare()`    | L175 | compare 产物 → 门禁事实                      |
| `_load_compare()`          | L191 | 加载并校验 compare 产物                       |
| `cmd_gate()`               | L211 | gate 命令入口                                 |
| `cmd_holdout()`            | L293 | holdout 命令入口                              |

---

## 十一、自测

1. gate 的 blocked 和 reject，哪个是业务结论？
2. `availability_delta = 0.0`（打平），能 accept 吗？
3. 派生模式下 `holdout_regressed` 是什么？为什么？
4. gate_decision.json 已经写了 accept，能用 blocked 覆盖吗？
5. holdout 判 regressed 后，候选的最终结局是什么？

<details><summary>答案</summary>

1. **reject** 是业务结论（"候选不行"）。blocked 是环境结论（"这次不算"），
   不是说候选不好，是说证据不够判。
2. **不能**。accept_checks 要求 `availability_delta > 0`（严格大于零），
   打平就是 reject。"差不多"不是"改善"。
3. **null**。派生模式从 compare_selection.json 构建事实时恒为 null——
   gate 跑的时候 holdout 还没跑。null = "还没跑"，是合法中间态。
4. **不能**。`write_artifact_idempotent` 拒绝覆盖不一致的正式产物（exit 2）。
   要重判先人工归档旧决策（`mv gate_decision.json gate_decision.blocked.archived.json`），
   再 resume 重来。
5. **rejected**（终态）。holdout 判 regressed → 写 `holdout_decision.json`（action=regressed）
   → 追加 `rejections.jsonl` → `gate_reject` → 状态 `rejected`。
   selection 涨了 holdout 跌了 = 过拟合，照样拒绝。

</details>

> 上一篇：[12-compare配对比较.md](12-compare配对比较.md) —— compare 怎么产出成绩单。
> 相关：[07-门禁与发布.md](07-门禁与发布.md) —— 门禁与发布的完整政策。
