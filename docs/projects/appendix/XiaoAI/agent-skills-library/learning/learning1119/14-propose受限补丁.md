# 14 · propose.py：受限补丁 —— "开药方"的契约

本篇拆解 [autoresearch/propose.py](../../iot-skill-autoresearch/autoresearch/propose.py)
（212 行）。重点回答两个问题：

1. **propose.py 有没有调用大模型？**
2. **打的补丁是不是基于逐 badcase 分析？**

---

## 问题 1：propose.py 有没有调用大模型？

**没有。一行 LLM 调用代码都没有。**

和 `analyze.py` 一样，`propose.py` 是**纯确定性 Python**——读文件、校验、写文件。
那补丁是谁写的？**Agent（LLM）在代码外面写好 `edit_proposal.json`，通过
`--draft` 参数传进来**。propose.py 只做一件事：**校验并落盘**。

```
┌───────────────────────────────────────────────────┐
│  Agent (LLM) —— 在代码外面!                        │
│                                                    │
│  读 evidence_set.json + prompts/propose-patch.md   │
│  写 edit_proposal.json                             │
│  —— 这才是"调用大模型"的部分                       │
└──────────────────┬────────────────────────────────┘
                   │  --draft edit_proposal.json
                   ▼
┌───────────────────────────────────────────────────┐
│  propose.py —— 纯 Python,零 LLM                   │
│                                                    │
│  校验 → 落盘 proposals/<cid>/edit_proposal.json    │
│  —— 只做"质检员",不做"写手"                        │
└───────────────────────────────────────────────────┘
```

**prompts/propose-patch.md** 是给 Agent 的"工作说明书"：

> "根据一个失败簇生成最小候选修改方案。一次只解决一个共同根因，
> 不做整篇 SKILL.md 重写。输出 JSON，字段必须包括：
> `target_file`, `operation`, `anchor`, `content`, `root_cause`,
> `evidence_refs`, `hypothesis`, `risk`..."

这段话**不是代码**，是 Agent 的提示词。Agent 读了它 + 读了 badcase 分析结果，
然后**写一个 JSON 文件**——这就是"调用大模型"的全部体现。

---

## 问题 2：补丁是不是基于逐 badcase 分析？

**是的，而且这是硬性约束，不是"建议"。**

看 `edit_proposal.json` 的真实数据：

```json
{
  "edits": [
    {
      "edit_id": "edit-0001",
      "target_file": "SKILL.md",
      "operation": "replace",
      "anchor": "调用 miot_control 工具执行控制；调用失败时读取错误信息，...",
      "content": "调用 miot_control 工具执行控制；调用失败时读取错误信息并分类处理：...",
      "evidence_refs": ["case-001#tool-calls:1", "P1-tool-error-unhandled"],
      "root_cause": "设备控制执行章节只给判断思路，没有给出失败后的具体补救动作",
      "hypothesis": "把补救动作写成可执行步骤可消除工具报错后直接弃疗",
      "risk": "重试可能重复执行设备控制；用至多一次封顶"
    },
    {
      "edit_id": "edit-0002",
      "target_file": "SKILL.md",
      "operation": "insert_after",
      "anchor": "无论工具调用成功与否，都必须用一句完整的自然语言...",
      "content": "发送前自检：最后一条 assistant 消息必须包含面向用户的文字回复...",
      "evidence_refs": ["case-002#evaluator-reasoning", "P2-missing-final-reply"],
      "root_cause": "最终回复规范没有强制检查点",
      "hypothesis": "增加发送前自检条款可保证最终回复存在"
    }
  ],
  "evidence_refs": ["P1-tool-error-unhandled", "P2-missing-final-reply"]
}
```

**每个 edit 的 `evidence_refs` 都指向具体的 badcase**：

| edit | 修什么 | 证据来源 | 对应 badcase |
|---|---|---|---|
| edit-0001 | 失败补救动作 | `case-001#tool-calls:1` + `P1-tool-error-unhandled` | case-001（工具报错） |
| edit-0002 | 最终回复检查点 | `case-002#evaluator-reasoning` + `P2-missing-final-reply` | case-002（没回复） |

而且 propose.py 会**强制校验**这种关联（L69-76, L128-130）：

```python
def _check_evidence_closure(refs, *, case_ids, cluster_ids, where):
    for ref in refs:
        base = ref.split("#", 1)[0]
        if base not in case_ids and base not in cluster_ids:
            raise ContractError(
                f"提案{where}引用了 EvidenceSet 之外的证据: {ref!r}"
                "（evidence_refs 必须闭合到用例 / 失败簇）")
```

**引用不存在的证据 → exit 2，拒绝落盘。** 不是"建议引用"，是"必须引用且必须闭合"。

---

## propose.py 的完整校验链

Agent 写的提案要过**七道门**才能落盘：

| # | 校验 | 代码行 | 防什么 |
|---|---|---|---|
| 1 | JSON Schema 格式 | L176 | 字段缺失、类型错 |
| 2 | `run_id` 一致 | L83 | 跨 run 混用 |
| 3 | `analysis_input_hash` 一致 | L86 | **过期分析**（数据/配置/技能变了） |
| 4 | `parent_skill_hash` 一致 | L91 | **父版本漂移**（基于旧技能开药） |
| 5 | `proposal_hash` 自绑定 | L104 | **提案被篡改** |
| 6 | 证据引用闭环 | L69-76, L128-130 | **引用不存在的 badcase** |
| 7 | 编辑预算 == 确定性重算 | L139-143 | **虚报改动量** |

任何一道不过 → `ContractError` → exit 2。

---

## 编辑预算 = "学习率"

`recompute_budget()` (L41-62) 按公式确定性重算改动量：

```
replace = |anchor| + |content|     ← 替换：旧文本 + 新文本
insert = |content|                 ← 插入：只有新文本
delete = |anchor|                  ← 删除：只有旧文本
```

Agent **声明**的 budget 必须和脚本**重算**的完全一致：

```python
budget = recompute_budget(edits)   # 脚本重算
if declared != budget:             # 和声明对比
    raise ContractError("声明预算与确定性重算不一致")
```

这是"学习率"控制——**步子太大容易把技能改坏**。
配置 `max_edits_per_candidate: 4`（最多 4 处编辑）+ `max_changed_chars: 12000`
（最多改 12000 字符），超出就拒。

---

## 整条数据链：badcase → 证据包 → 分析 → 补丁

```
case-001 (工具报错, score=1)
    │
    ▼ analyze prepare (确定性)
evidence_pack.json: "deterministic_layer": "tool", "signals": ["tool_error:miot_control"]
    │
    ▼ Agent 起草 analysis_draft.json
P1-tool-error-unhandled: "层=tool, 映射到 SKILL.md:13 设备控制执行"
    │
    ▼ analyze collect (校验+合并)
evidence_set.json: cluster "P1-tool-error-unhandled", case_ids: ["case-001"]
    │
    ▼ Agent 起草 edit_proposal.json ← 这一步是"调用大模型"
edit-0001: replace SKILL.md anchor, evidence_refs: ["case-001#tool-calls:1", "P1-tool-error-unhandled"]
    │
    ▼ propose.py (校验+落盘) ← 纯 Python
proposals/cand-0001/edit_proposal.json (校验通过)
```

**每个补丁都追溯到具体的 badcase**——不是"感觉这里该改"，是"case-001 证明这里坏了"。

---

## 三个关键设计

**1. 一轮一个根因**（prompts/propose-patch.md）

> "根据一个失败簇生成最小候选修改方案。一次只解决一个共同根因。"

不做大杂烩。case-001 的工具报错修法和 case-002 的回复缺失修法是**两个独立编辑**，
各自有自己的 `evidence_refs`、`root_cause`、`hypothesis`、`risk`。

**2. hypothesis + risk 字段**

每个编辑都必须写"假设"和"风险"——**改动是假设，评测是检验**。
如果改完分数没涨，回头看你写的风险就知道为什么。

**3. proposal_hash 自绑定**（L103-107）

```python
body = {k: v for k, v in draft.items() if k != "proposal_hash"}
if sha256_canonical_json(body) != draft["proposal_hash"]:
    raise ContractError("proposal_hash 自绑定校验失败（提案内容与其声明哈希不一致）")
```

Agent 写完提案后算一个哈希塞进 `proposal_hash` 字段。propose.py 收到后
**去掉这个字段重算哈希**，对比——不一致就是被篡改了。

---

## 关键源码索引

| 函数 | 行号 | 干什么 |
|---|---|---|
| `recompute_budget()` | L41 | 编辑预算确定性重算（唯一实现） |
| `_check_evidence_closure()` | L69 | **证据引用闭环校验** |
| `validate_proposal_draft()` | L79 | 七道门校验（schema 外的语义） |
| `cmd_propose()` | L151 | 命令入口 |

---

## 自测

1. propose.py 里有 `import openai` 或调用 LLM API 的代码吗？
2. 一个 edit 的 `evidence_refs` 引用了 `case-999`（不存在的用例），会怎样？
3. `edit_proposal.json` 的 `budget.changed_chars` 写 300，实际只有 268，会怎样？
4. 为什么每个 edit 要写 `root_cause` 和 `hypothesis`？
5. 一个提案同时修工具报错和回复缺失，违反了什么规则？

<details><summary>答案</summary>

1. **没有**。propose.py 是纯确定性 Python。LLM 调用发生在代码外面
   ——Agent 读 prompts/propose-patch.md + evidence_set.json，写 edit_proposal.json。

2. `_check_evidence_closure()` 发现 `case-999` 不在 EvidenceSet 的 case_ids 里
   → `ContractError` → exit 2。**证据引用必须闭合到已存在的用例/失败簇**。

3. `recompute_budget()` 重算得到 `changed_chars=268`，与声明的 300 不一致
   → exit 2 "声明预算与确定性重算不一致"。**不许虚报改动量**。

4. 因为"改动是假设，评测是检验"。`root_cause` 说清改什么，`hypothesis` 说清
   为什么这么改，`risk` 说清可能出什么问题——评测失败时可复盘。

5. 不违反 propose.py 的校验（一个提案可以有多个 edit），但违反了
   prompts/propose-patch.md 的指导："一次只解决一个共同根因"。混在一起改
   导致评测分数变了时，**无法归因是哪一处改动起效**——就像学习率太大，
   不知道是哪一步把损失降下来的。

</details>

> 上一篇：[13-gate门禁判定.md](13-gate门禁判定.md) —— 门禁三态决策。
> 相关：[10-badcase归因分析.md](10-badcase归因分析.md) —— 证据从哪来。
