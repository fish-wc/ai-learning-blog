# 10 · Badcase 归因分析：analyze.py 深度拆解

本篇专门拆解 [autoresearch/analyze.py](../../iot-skill-autoresearch/autoresearch/analyze.py)
（986 行）——autoresearch 的 **badcase 归因分析核心引擎**。06 篇已经讲了概要，
本篇逐函数、逐判定分支讲透，配合 [example/](example/) 的真实数据手把手教学。

先建立一个大图——badcase 归因不是一个"AI 看看就下结论"的过程，而是
**三层接力**：

```
┌─────────────────────────────────────────────────────────┐
│ 第 1 层：脚本提取确定性事实（prepare）                     │
│   轨迹 → 硬信号 → 七层根因路由 → 证据包                    │
│   —— 谁都改不了，纯代码，可复现                            │
├─────────────────────────────────────────────────────────┤
│ 第 2 层：Agent 起草语义分析（人工/LLM）                     │
│   读证据包 → 写分析草稿（失败模式、缺陷事实、章节映射）      │
│   —— 有契约锁着，不能自由发挥                              │
├─────────────────────────────────────────────────────────┤
│ 第 3 层：脚本校验 + 合并落盘（collect）                     │
│   校验草稿 → 确定性优先合并 → EvidenceSet + report.md       │
│   —— 确定性结论永远赢，草稿只补充 unknown                    │
└─────────────────────────────────────────────────────────┘
```

**核心设计哲学**：脚本负责"什么发生了"（客观事实），Agent 负责"为什么"（语义理解），
脚本再负责"你说的对不对"（校验落盘）。任何一方都不越界。

---

## 一、轨迹事实提取：`extract_trace_facts()` (L116-200)

### 输入是什么

一条评测用例的**交互轨迹**（trajectory.json），长这样：

```json
{"trajectory": [
  {"role": "user", "content": "打开客厅的灯"},
  {"role": "assistant", "content": [
    {"type": "toolCall", "id": "call-1", "name": "miot_control",
     "arguments": "{\"uid\":\"demo-user\",\"siid\":2,\"piid\":1,\"value\":true}"}
  ]},
  {"role": "toolResult", "toolCallId": "call-1", "toolName": "miot_control",
   "isError": true},
  {"role": "assistant", "content": [
    {"type": "text", "text": "操作失败了。"}
  ]}
]}
```

### 它提取了什么（只数事实，不判对错）

| 事实字段                               | 怎么数的                                               | 例子                 |
| -------------------------------------- | ------------------------------------------------------ | -------------------- |
| `tool_error_count` / `tool_errors` | 有 toolResult 且 `isError: true` 的工具名            | `["miot_control"]` |
| `repeated_tool_calls`                | 同名同参数的 toolCall 出现 ≥2 次                      | 卡死循环             |
| `final_reply_present`                | **倒数第一个** assistant 事件里有没有非空 text   | true / false         |
| `orphan_tool_results`                | toolResult 找不到对应 toolCall（只计数）               | ID 断裂              |
| `truncated`                          | 事件数 > 200（固定常量 `MAX_TRACE_EVENTS_PER_CASE`） | 录像被剪             |
| `read_target_skill`                  | 调用参数里出现目标技能路径                             | 辅助信号             |

### 关键设计：截断安全（P1-3）

```python
truncated = len(events) > max_events
if truncated:
    events = events[:max_events]   # 只看前 200 条
```

截断后：

- ✅ **正向事实仍成立**——"我看到了工具报错"（看到就是看到了）
- ❌ **负向事实不成立**——"没看到最终回复"≠"没有最终回复"（可能只是被截掉了）

这个区分在路由层（下面第 4 步）直接决定了能不能判 `final_reply`。

---

## 二、七层根因路由：`route_layer()` (L205-264) ★核心

这是整个 badcase 归因**最关键**的函数。它把每个用例**确定性地**路由到七层之一。
判定顺序是**硬编码的**，不是配置、不是启发式——是**契约**。

### 七层是什么

```
evaluator        评测器自身的问题（评测器缺失、评分理由解析失败）
tool             工具调用出错（工具报错了）
orchestration    流程编排问题（同一工具卡死重复调用）
final_reply      最终回复缺失（干完活没告诉用户）
infrastructure   基础设施故障（远程失败、结果文件丢了——不是技能的错）
none             没问题（可用 + 无失败信号）
unknown          证据不足，无法归因（保留未知）
```

### 判定顺序图

```
输入: case(归一化后的用例) + facts(轨迹事实)
  │
  ├─ ① 硬基础设施标记?
  │    flags ∩ {missing_eval_result, eval_result_read_error,
  │              invalid_eval_result_json, remote_failed} ≠ ∅
  │    → infrastructure    理由: 评分根本不可信，先判
  │
  ├─ ② 评测器标记?
  │    flags 含 missing_configured_evaluator
  │    或 flags 含 explanation_parse_error:*
  │    → evaluator         理由: 打分的工具自己坏了
  │
  ├─ ③ 正向轨迹信号（截断后仍成立的已观察事实）
  │    ├─ tool_error_count > 0
  │    │   → tool           signal: "tool_error:miot_control"
  │    └─ repeated_tool_calls > 0
  │        → orchestration   signal: "repeated_tool_call:N"
  │
  ├─ ④ 负向事实（仅当轨迹完整、非空、已计分）
  │    not truncated AND scored AND event_count > 0
  │    AND not final_reply_present
  │    → final_reply        signal: "no_final_reply"
  │
  ├─ ⑤ 用例可用（usable）且无失败信号
  │    → none
  │
  ├─ ⑥ 轨迹缺失 + 未计分 + 无评分理由
  │    trace_flags ≠ ∅ AND not scored AND not reasoning
  │    → infrastructure     理由: 数据问题，不形成业务缺陷
  │
  └─ ⑦ 其余 → unknown
       记原因: trace_truncated_before_terminal_event
              / no_score_and_no_trace
              / low_score_without_deterministic_evidence
```

### 用真实数据走一遍

**case-001**（得分 1，工具报错）：

```
flags = []                     ← 无质量标记
tool_error_count = 1           ← miot_control 返回 isError:true
→ 走到 ③ → layer = "tool"
→ signals = ["tool_error:miot_control"]
→ layer_source = "trace_signals"
```

**case-002**（得分 2，最后没回复）：

```
flags = []
tool_error_count = 0           ← 没工具报错
repeated_tool_calls = 0        ← 没重复
truncated = false              ← 轨迹完整（4 条事件）
scored = true                  ← 有分数
event_count = 4                ← 非空
final_reply_present = false    ← 最后一个 assistant 事件只有 thinking
→ 走到 ④ → layer = "final_reply"
→ signals = ["no_final_reply"]
```

**case-003**（得分 5，干净成功）：

```
tool_error_count = 0
repeated_tool_calls = 0
final_reply_present = true     ← 有文字回复
usable = true                  ← 5 ≥ 3
→ 走到 ⑤ → layer = "none"
```

### 三个反直觉设计（面试常考）

**1. 评测器的归因不参与路由**（P1-1）

case-002 的评测器在 `attribution_node` 里写了"数据问题"，但脚本**无视它**，
照样按轨迹事实判 `final_reply`。评测器的归因只作辅助证据原样保留
（`attribution_node` / `problem_tags` 字段），不参与判定。

> 为什么？评测器的归因本身可能是错的。路由只认**可观察的硬信号**——
> 这是"先看轨迹再下结论"的代码实现。

**2. 截断时不断言负向事实**（P1-3）

如果 case-002 的轨迹被截断（`truncated=true`），即使"没看到最终回复"，
也不会判 `final_reply`——因为"没看到"≠"不存在"。此时落进 ⑦ `unknown`，
原因记 `trace_truncated_before_terminal_event`。

**3. unknown 是合法结论**

不是 bug、不是偷懒——**宁可说不知道，不瞎猜**（fail-closed）。
`unknown_on_missing_evidence` 固定为 `true`，配置改 false 会 exit 2。

---

## 三、证据质量：`evidence_quality_of()` (L267-276)

证据质量和根因层次**正交**（互不干扰）——"根因是什么"和"证据有多可信"是两个维度：

| 质量等级         | 判定条件              | 含义       |
| ---------------- | --------------------- | ---------- |
| `insufficient` | 硬基础设施/评测器标记 | 证据不够用 |
| `degraded`     | 轨迹质量标记 或 截断  | 证据有损耗 |
| `complete`     | 以上都没有            | 证据完整   |

例：一个用例可能被路由到 `tool`（根因明确），但证据质量是 `degraded`（轨迹被截断了，
只看到了部分信号）——"我确定是工具问题，但我可能没看到全部现场"。

---

## 四、证据包组装：`build_case_evidence()` (L279-319)

每个用例在证据包里长这样（真实数据）：

```json
{
  "case_id": "case-001",
  "score": 1.0,
  "scored": true,
  "usable": false,
  "deterministic_layer": "tool",          ← 路由结果
  "layer_source": "trace_signals",        ← 依据什么判的
  "signals": ["tool_error:miot_control"], ← 具体信号
  "unknown_reasons": [],                  ← unknown 时记原因
  "quality_flags": [],                    ← 数据质量问题
  "evidence_quality": "complete",         ← 证据可信度（正交）
  "eligible_for_reflection": true,        ← 能不能进反思
  "attribution_node": null,               ← 评测器归因（仅保留，不参与路由）
  "problem_tags": ["设备控制失败"],
  "reasoning": "调用 miot_control 打开客厅灯时工具返回错误…",
  "trace": { "tool_error_count": 1, "final_reply_present": true, "truncated": false, ... },
  "evidence_refs": [                      ← 证据锚点（后面只能引用这些）
    "case-001",
    "case-001#evaluator-reasoning",
    "case-001#tool-calls:1"
  ]
}
```

**`evidence_refs` 的意义**：给 Agent 起草分析时用的"证据编号"。后面的草稿
只能引用这些编号，不能凭空造——这就是**证据闭环**。

**`eligible_for_reflection`**：`reflect_on_success=false` 时，成功用例（usable）
标记为 `false`——不进反思、不进失败簇。成功不需要修。

---

## 五、章节清单：`parse_skill_sections()` (L324-344)

从目标技能 SKILL.md 提取**标题 + 行号**：

```json
[
  {"skill": "iot-demo", "path": "SKILL.md", "title": "iot-demo 物联网设备控制技能", "line": 5},
  {"skill": "iot-demo", "path": "SKILL.md", "title": "意图识别", "line": 9},
  {"skill": "iot-demo", "path": "SKILL.md", "title": "设备控制执行", "line": 13},
  {"skill": "iot-demo", "path": "SKILL.md", "title": "最终回复规范", "line": 18}
]
```

这是**章节映射的靶子**——Agent 写"这个缺陷对应技能的哪一节"时，
必须精确命中这些四元组（skill, path, title, line），否则拒收。

---

## 六、新鲜度证明：`compute_analysis_input_hash()` (L349-368)

```python
sha256_canonical_json({
    "normalized_semantic_hash": ...,   # 归一化产物的内容指纹
    "analysis_config": {               # 影响分析结果的全部配置
        "max_trace_events_per_case": 200,
        "unknown_on_missing_evidence": True,
        "reflect_on_success": False
    },
    "skill_hashes": {...},             # 技能文件指纹
    "split_manifest_hash": ...         # 切分清单指纹
})
```

**任何一处变了，这个哈希就变**——数据换了、配置改了、技能改了、切分调了，
旧草稿自动失效被拒收。这防止"拿着过期数据的分析"混进正式结论。

---

## 七、Agent 草稿契约：`validate_analysis_draft()` (L470-539)

Agent 写的 `analysis_draft.json` 有两部分：`patterns`（失败模式/簇）和
`cases`（逐用例缺陷事实），每条都要过**六道校验**：

| # | 规则                                                               | 违反后果 | 代码位置 |
| - | ------------------------------------------------------------------ | -------- | -------- |
| 1 | `run_id` 一致                                                    | exit 2   | L472     |
| 2 | `analysis_input_hash` 一致（新鲜度）                             | exit 2   | L475     |
| 3 | 只引用 `eligible_for_reflection=true` 的用例                     | exit 2   | L494     |
| 4 | `evidence_refs` 闭环（`#` 前缀必须是存在的 case_id）           | exit 2   | L499     |
| 5 | 章节映射四元组精确命中冻结 `skill_sections`                      | exit 2   | L457-465 |
| 6 | 归属双向一致（`cases[].pattern_ids` ↔ `patterns[].case_ids`） | exit 2   | L531-539 |

加上 schema 校验（JSON Schema），**草稿总共要过 7 层门**。

---

## 八、合并规则：`merge_draft()` (L542-684) ★核心

校验通过的草稿和确定性事实怎么合并？**确定性优先，草稿补充**：

```
确定性层次 ≠ unknown → 脚本结论为准
                      草稿唱反调 → 记入 conflicts[]（resolution: "deterministic_wins"）
确定性层次 = unknown → 采纳草稿的语义层次（这是 Agent 的增值点！）
没草稿的 unknown     → 保留 unknown + semantic_analysis_pending
```

### 失败簇怎么来的

1. **草稿模式 → 正式失败簇**：统计数字**按成员重算**（不信任草稿自报）
2. **未覆盖的失败用例 → 确定性后备簇**：按 (layer, signals) 自动分组
   ——任何失败证据都不会丢

### 合并后的真实数据（evidence_set.json）

```json
{
  "cases": [
    {"case_id": "case-001", "layer": "tool", "layer_source": "trace_signals",
     "layer_confidence": "high", "pattern_ids": ["P1-tool-error-unhandled"],
     "conflicts": [], ...},
    {"case_id": "case-002", "layer": "final_reply", "layer_source": "trace_signals",
     "layer_confidence": "high", "pattern_ids": ["P2-missing-final-reply"],
     "conflicts": [], ...}
  ],
  "clusters": [
    {"cluster_id": "P1-tool-error-unhandled", "source": "analysis_draft",
     "layer": "tool", "case_ids": ["case-001"], "mean_score": 1.0,
     "section_mapping": {"status": "mapped", "refs": [
       {"skill": "iot-demo", "path": "SKILL.md", "title": "设备控制执行",
        "line": 13, "relation": "该章节只说判断思路，未给出补救动作"}
     ]}},
    {"cluster_id": "P2-missing-final-reply", "source": "analysis_draft",
     "layer": "final_reply", "case_ids": ["case-002"], "mean_score": 2.0,
     "section_mapping": {"status": "mapped", "refs": [
       {"skill": "iot-demo", "path": "SKILL.md", "title": "最终回复规范",
        "line": 18, "relation": "规范要求回复但无强制检查点"}
     ]}}
  ]
}
```

---

## 九、全流程串讲：3 个用例的归因之旅

用 [example/](example/) 的真实数据串一遍，对应 `analyze prepare` + `analyze collect`：

```
case-001 (score=1)                     case-002 (score=2)                case-003 (score=5)
  │                                      │                                 │
  ▼ extract_trace_facts                  ▼ extract_trace_facts             ▼ extract_trace_facts
tool_error:miot_control                  no_final_reply                    (无异常)
  │                                      │                                 │
  ▼ route_layer ③                        ▼ route_layer ④                   ▼ route_layer ⑤
layer=tool                               layer=final_reply                 layer=none
  │                                      │                                 │
  ▼ build_case_evidence                  ▼ build_case_evidence             ▼ (不进反思)
evidence_pack: case-001                  evidence_pack: case-002           eligible=false
  │                                      │                                 │
  └──────────────────┬───────────────────┘                                 │
                     ▼                                                     │
              Agent 起草 analysis_draft.json                               │
              P1: tool 层，映射到 SKILL.md:13 设备控制执行                    │
              P2: final_reply 层，映射到 SKILL.md:18 最终回复规范             │
                     │                                                     │
                     ▼ collect: 校验草稿                                    │
              校验通过（7 层门全过）                                         │
                     │                                                     │
                     ▼ merge_draft                                         │
              确定性优先，草稿补充，统计重算                                  │
                     │                                                     │
                     ▼ build_evidence_set                                  │
              evidence_set.json + report.md + evidence_index.jsonl          │
                     │                                                     │
                     ▼                                                     │
              → 两个失败簇，各指向 SKILL.md 的一个章节                       │
                → 这就是给 propose 的"施工图"                               │
```

---

## 十、调试技巧：拿不准时怎么查

### 想知道某个用例为什么被路由到某层？

看证据包里它的三个字段：

```python
case["signals"]          # 触发了什么信号
case["unknown_reasons"]  # 如果是 unknown，为什么
case["quality_flags"]    # 数据本身有没有问题
```

对照上面的判定顺序图，一步步走就知道卡在哪一步了。

### 路由结果不符合预期？

跑测试——`tests/test_analyze.py` 的 `RouteLayerTest` 覆盖了**每个判定分支**：

```bash
cd iot-skill-autoresearch
python3 -m unittest tests.test_analyze -v
```

### 草稿被拒收？

错误信息会指明是哪条规则（引用不闭环 / 章节映射不命中 / 归属不一致…）。
改正后重跑 `collect` 即可——`prepare` 不用重跑，除非输入变了。

### 想自己造一个 badcase 练手？

在 `example/eval_export/cases/` 下新建 `case-004/`：

```json
// eval_result.json —— score=2，不够 usable
{"result": {"criteria": {"eval-demo": {"explanation": "..."}},
             "final_score": 2}}

// trajectory.json —— 重复调用同一个工具（orchestration 层）
{"trajectory": [
  {"role": "user", "content": "关灯"},
  {"role": "assistant", "content": [
    {"type": "toolCall", "id": "c1", "name": "miot_control", "arguments": "{\"value\":false}"}]},
  {"role": "toolResult", "toolCallId": "c1", "toolName": "miot_control", "isError": false},
  {"role": "assistant", "content": [
    {"type": "toolCall", "id": "c2", "name": "miot_control", "arguments": "{\"value\":false}"}]},
  {"role": "toolResult", "toolCallId": "c2", "toolName": "miot_control", "isError": false},
  {"role": "assistant", "content": [{"type": "text", "text": "已关灯。"}]}
]}
```

加进 `split_manifest.json` 的 analysis 列表，重跑 `analyze prepare`，
观察它被路由到 `orchestration`（`repeated_tool_call:1`）。

---

## 十一、关键源码索引

| 函数                              | 行号 | 干什么                                 |
| --------------------------------- | ---- | -------------------------------------- |
| `extract_trace_facts()`         | L116 | 轨迹 → 硬信号（截断安全）             |
| `route_layer()`                 | L205 | **七层根因路由**（固定判定顺序） |
| `evidence_quality_of()`         | L267 | 证据质量（与根因正交）                 |
| `build_case_evidence()`         | L279 | 单用例证据记录组装                     |
| `parse_skill_sections()`        | L324 | SKILL.md 标题+行号（章节映射靶子）     |
| `compute_analysis_input_hash()` | L349 | 新鲜度证明（防过期草稿）               |
| `build_evidence_pack()`         | L371 | 归一化 → 证据包（prepare 核心）       |
| `validate_analysis_draft()`     | L470 | 草稿六道校验（collect 第一道）         |
| `merge_draft()`                 | L542 | **确定性优先合并** + 失败簇组装  |
| `build_evidence_set()`          | L687 | 证据包 + 草稿 → EvidenceSet           |
| `render_report_md()`            | L738 | EvidenceSet → 人读报告                |
| `cmd_analyze_prepare()`         | L867 | prepare 命令入口                       |
| `cmd_analyze_collect()`         | L915 | collect 命令入口                       |

---

## 十二、自测：能答出来就算学会了

1. case 的轨迹被截断了，"没看到最终回复"能判 `final_reply` 吗？
2. 评测器的 `attribution_node` 说"这是数据问题"，脚本会采纳吗？
3. 一个用例同时有 `tool_error` 和 `repeated_tool_calls`，路由到哪层？为什么？
4. `evidence_quality` 和 `deterministic_layer` 是什么关系？
5. Agent 草稿说某用例是 `evaluator` 层，但确定性路由说是 `tool` 层，最终信谁的？
6. 为什么 `analyze prepare` 不推进状态机，而 `collect` 才推进？

<details><summary>答案</summary>

1. 不能。截断后负向事实不成立，"没看到"≠"不存在"，落进 unknown。
2. 不会。评测器归因只作辅助证据保留，不参与路由。路由只认硬信号。
3. `tool`。判定顺序固定——正向轨迹信号中先查 tool_error（③），再查 repeated（④）。
   这意味着"工具报错"优先于"重复调用"。第一个命中的就返回。
4. 正交。`layer` 回答"根因是什么"，`evidence_quality` 回答"证据有多可信"。
   一个用例可以是 `tool` 层 + `degraded` 质量。
5. 信确定性路由的。`merge_draft()` 中确定性非 unknown 层次优先，草稿异议记入
   `conflicts[]`（resolution: "deterministic_wins"）。
6. prepare 产出的是"给 Agent 看的材料"（证据包），是半成品。只有当草稿通过
   校验、正式 EvidenceSet 落盘后，"分析完成"才成立——半成品不该被下游当完成品。

</details>

> 上一篇：[09-消融教学.md](09-消融教学.md) —— 每个模块为什么存在。
> 相关：[06-只读分析深入.md](06-只读分析深入.md) —— 同一主题的概要版。
