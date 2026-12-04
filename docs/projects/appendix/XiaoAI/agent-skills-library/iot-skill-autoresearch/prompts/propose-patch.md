# 候选修改方案提示词（指导如何生成最小修改）

根据一个失败簇（共享根因的一组失败用例）生成最小候选修改方案。一次只解决一个共同根因，不做整篇 `SKILL.md`（主技能文件）重写。
这里的“候选补丁”是受限补丁（`bounded patch`）：只修改明确文件、明确锚点和有限行数；
`JSON` 表示结构化交换格式，不是要求把字段名称翻译成中文。

## 编辑操作空间（起草前必读；两层，禁止只增不减）

**第 1 层 · 补丁策略（`patch_strategy`，修复意图）**——对每个编辑，先判定失败性质
（`failure_nature`），再按映射选策略，禁止默认“加约束/补说明”：

| 失败性质 `failure_nature` | 含义 | 该用的策略 `patch_strategy` |
| --- | --- | --- |
| `rule_gap` | 场景完全没有规则覆盖 | `add_rule` 补规则 |
| `rule_incomplete` | 规则框架在但内容不全（矩阵/召回表/别名表/步骤缺项） | **`fix_rule` 在缺陷规则本体上修正**（扩闭集/补项/修步骤） |
| `rule_conflict` | 规则自相矛盾 / 规则明文与任务达成矛盾 | `rewrite_rule` 改写 / `delete_rule` 删除冲突方 / `fix_rule` |
| `rule_weak` | 约束弱（建议性、缺检查点、缺强制） | `strengthen_rule` 收紧 |
| `rule_harmful` | 规则明文导致错误行为（含过严、冗余） | `rewrite_rule` 放宽/纠偏 / `delete_rule` |
| `non_rule` | 误路由/评测器/环境问题 | **不打技能补丁**（评测器误伤反馈评测器侧；环境问题修复环境） |
| `unknown` | 证据不足 | 不打补丁或极低置信小修 |

**第 2 层 · 文本操作（`operation`，机制）**——合法组合（propose 校验 fail-closed）：

| 策略 | 合法 operation | 锚点要求 |
| --- | --- | --- |
| `add_rule` | `insert_after` / `insert_before` / `replace` | 相邻规则或章节 |
| `fix_rule` | `replace` / `insert_after` / `insert_before` | **必须锚定缺陷规则/矩阵行/召回表本体** |
| `rewrite_rule` | `replace` | 被改写规则原文 |
| `strengthen_rule` | `replace` / `insert_after` / `insert_before` | 弱约束原文（优先改本体） |
| `delete_rule` | `delete` / `replace` | 有害/冗余/冲突方原文 |
| `revert_patch` | 全部（逆操作） | `anchor`=补丁后原文，`content`=补丁前原文；`root_cause` 标注 `revert:edit-XXXX@<run_id>:<理由>` |

## 纪律（违反即错误补丁）

1. **改本体，不叠例外**：`rule_incomplete` / `rule_conflict` 必须把锚点落在缺陷规则
   本体（矩阵行、召回表、条款）上修改；禁止在流程别处（如“无候选”收尾）叠守卫、
   例外、补充说明来绕过缺陷规则——那只会让 Agent 在错误规则上更“严格”。
2. **禁止只增不减**：`rule_conflict` / `rule_harmful` 禁止 `add_rule`（propose 硬拦截）；
   评测器说“Agent 严格遵守了规则但结果不对、且说的有道理”，通常意味着**规则本身
   有问题**（`rule_incomplete`/`rule_conflict`）——改规则，不是新增约束。
3. **多策略选优**：起草前枚举 **≥2 个候选修复策略**（至少含一个“改/删”方案），
   逐个检查与既有规则体系的一致性后选优；落选策略与选择理由写进迭代日志，
   选中策略的取舍写入 `hypothesis` / `risk`。
4. **受保护契约不得放宽或删除**：安全、确认、输出标签、执行证据要求
   （见 `references/iot-contracts.md`）。
5. **补丁评价标准是“根因是否被消除、规则体系是否自洽”**，不是“评测器是否满意”；
   为迎合评测器错误口径而让 Agent 偏离技能规则的补丁是错误补丁，发现即下一轮 revert。
6. 优先在现有约束维度中补全规则；当存在“条件 → 策略 → 违规对照”时使用决策表。

## 输出 JSON（结构化数据），字段必须包括

- `proposal_id`
- `target_skill`
- `target_file`
- `operation`
- `patch_strategy`（上表第 1 层，逐 edit）
- `failure_nature`（逐 edit，须与证据簇定性一致）
- `anchor`
- `content`
- `root_cause`
- `failure_class`
- `evidence_refs`
- `hypothesis`
- `risk`
- `confidence`
- `expected_metrics`

`bin/ar propose` 会校验：schema、`proposal_hash` 自绑定、父版本/证据集哈希绑定、
证据引用闭合、预算确定性重算、策略×操作×性质三方自洽；全部编辑为新增类时打印
软提醒。多视角起草流程见 `agents/propose-lens.md` 与 `references/propose-design.md`。
