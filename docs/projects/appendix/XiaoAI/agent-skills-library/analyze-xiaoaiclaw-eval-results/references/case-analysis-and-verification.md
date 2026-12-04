# case 分类与验证指南

本文放置非满分 case 的详细判断逻辑、验证 checklist、典型案例选择规则。

## 1. 快速路径：violations 标签

`pre_extracted_cases.json` 中每个 criterion 可能含 `violations` 字段。若存在：

> **硬前置规则（先于 violations 快速路径与 severity 排序）**：`trajectory_summary.skill_loaded=False`（轨迹未加载 iot-control 技能；加载信号＝`skill_read` 工具调用 name 含 `iot-control`，或 `read` 工具调用路径含 `iot-control/SKILL.md`——路径参数兼容 path/file_path/filePath/file/filename 多种键名，嵌套在 `xiaoai_web_call` 中的调用同样计入）→ 主分类一律 `SkillRoutingError`、一级归因 `框架问题`；不再叠加其他问题标签（MissingHighConf、Hallucination-Status、NoToolCall、WrongSkill 等，含 violations 已发出的标签），`secondary_categories` 置空；评测器原始 labels 保留在 `raw_violation_categories` 供审计。见 `iot-eval-category-standard.md` §4.1。

1. 直接读取 `primary_category` 作为一级归因、`category` 作为二级分类。
2. 多个 violation 同时出现时，按 `severity` 高者作为主分类，其余写入证据摘要。
3. 对主分类为 `ParamError` / `AtomicViolation` 的 umbrella 类别，结合 trajectory 信号尝试提升为具体子类；信号不明确才保留 umbrella。提升规则见 `iot-eval-category-standard.md` §4.2。
4. 仍需执行验证层，不能无条件相信评测器标签。

旧评测结果没有 `violations` 时，`cinfo.get("violations", [])` 返回空列表，走回退路径。

## 2. 回退路径：人工分类

无 `violations` 时，从以下证据交叉判断：

- `judge_reasoning`：评测器核心扣分依据，优先使用按 `打分依据:` 分段后的文本。
- `trajectory` / `tool_calls_summary`：实际工具调用、工具返回、最终回复。
- `raw` / `annotation` / `expected_result_summary`：原始 case 定义与期望。
- `business_refs`：若提供 `business_doc_dir`，记录命中的业务规则或 hard rule。
- `parallel_metrics.json`：ParallelSplit 相关判断。

分类命名优先使用 `iot-eval-category-standard.md` 的固定二级分类集。不在集合中的新问题用：

```text
<流程环节>：<具体错误动作>/<触发条件>
```

禁止只输出“逻辑不完整”“策略不全面”“语义理解偏差”“工具调用异常”“业务逻辑问题”“评测器有问题”等抽象分类；必须写明具体环节、错误动作和证据。

## 3. explain 为空或异常

进一步检查：

1. `stopReason` 是否为 `error`。
2. `errorMessage` 是否有明确报错。
3. trajectory 是否缺失、工具是否返回异常、最终回复是否为空。
4. `errorMessage` 包含 `429 Too many requests`（不区分大小写）时，单独归为“429 限流失败”，并标注这是调用侧限流问题，不代表模型能力。

## 4. case 级交叉验证

每个非满分 case 至少回答以下问题：

1. 用户意图和原始 case 定义是否清楚、自洽？
2. 若提供业务流程定义目录，该 case 命中了哪些业务规则？
3. Agent 轨迹是否违反业务规则、工具参数约束、输出格式或最终话术规则？
4. 评测器 explain 是否被 raw、trajectory 和业务规则支持？
5. 是否存在评测器误判、漏判、过严、幻觉或 case 数据问题？
6. 最终一级归因、二级分类、置信度和是否需人工复核是什么？

case 数很多时（如非满分 > 30），可采样做详细打印，但每个分类至少覆盖 3 个样本；报告中说明采样策略。

## 5. 一级归因优先级

按以下顺序判断，先命中者优先：

1. `运行环境问题`：429、超时、服务异常、IoTAgent 明确环境失败。
2. `框架问题`：SkillRoutingError（`trajectory_summary.skill_loaded=False` 确定性信号；加载信号＝`skill_read` name 含 `iot-control` 或 `read` 路径含 `iot-control/SKILL.md`，见 `iot-eval-category-standard.md` §4.1）、技能未加载、框架未按预期路由。
3. `Case数据问题`：query/raw/annotation/环境状态/工具返回互相矛盾或缺失。
4. `评测器问题`：explain 与 raw/trajectory/业务规则不一致，评测维度过严、漏判或幻觉。
5. `Agent执行问题`：规则清楚、数据正常、评测器合理，trajectory 确实违反规则。
6. `Prompt/业务策略缺口`：Agent 符合现有流程，但业务目标未被满足或边界策略不足。
7. `业务流程定义问题`：业务流程定义本身矛盾、边界不清、规则缺失；仅在提供业务目录且证据明确时使用。
8. `待人工复核`：证据不足或结论冲突。

## 6. 自动验证层

对有 `violations` 标签的 case，使用：

```python
from verify_cases import verify_violations
result = verify_violations(case_dict, parallel_metrics=parallel_metrics)
```

处理规则：

- `verified=True`：分类有效，置信度保持。
- `verified=False`：置信度降级，一级归因改为“评测器问题”，写入“评测器健康检查”。
- `verified=None`：降级为待人工复核或进入手动 checklist。

当前支持自动验证的分类包括 HighRiskDirectControl、NoToolCall、NoEffectiveExec、EasyTask-ClarifyNoAction、MissingHighConf（部分，须有 IoTAgent 调用）、EnvFailure、ConclusionLag、TopologyOrdering、RequestUserInfoParamMissing、ParallelSplit；其他分类需人工验证。

## 7. 手动验证 checklist

验证数据优先使用 `pre_extracted_cases.json` 的 `tool_calls_summary`、`final_reply`、`expected_result_summary`；信息不足时读取完整 `trajectory.json`。

### Hallucination-Status

1. 找出所有 `SearchIoTDeviceStatus` 调用及对应 tool_result。
2. 提取设备状态、在线状态、数值等。
3. 与 `final_reply` 中的状态描述逐项对比。
4. final_reply 与工具结果不一致则确认为 Hallucination-Status；一致但 explain 仍判幻觉则疑似评测器问题。

### NoToolCall

1. 检查是否存在 `IoTAgent` 或 `SearchIoTDevice*` 调用。
2. 完全没有 IoT 相关工具调用（`has_iot_tool=False`）则确认为 NoToolCall；有调用但 explain 判无调用则疑似评测器问题。

### NoEffectiveExec（无有效执行）

1. 确认属非查询类评测集（dataset_name 含「场景/操控/意向性」）。
2. 确认 `iotagent_calls` 为空（未调用执行类工具 IoTAgent）。
3. 确认 `has_iot_tool=True`（有查询类工具但无执行）。
4. 三条同时满足则确认为 NoEffectiveExec；有 IoTAgent 调用则非此分类（查 MissingHighConf/SceneIncomplete）。

### WrongDevice / MissingHighConf / OverRecall

1. 确认有 `IoTAgent` 调用（`iotagent_calls` 非空）——无 IoTAgent 调用的情况归 NoEffectiveExec，不再判 MissingHighConf。
2. 提取所有 `IoTAgent` 的 `device_id_list`。
3. 从 `expected_result_summary.high_confidence` / `low_confidence` 获取期望设备品类。
4. 实际操作期望范围外设备为 OverRecall / WrongDevice；遗漏高置信设备为 MissingHighConf。

### HighRiskDirectControl

1. 找出所有 `IoTAgent` 调用。
2. 检查相关低置信或高风险设备控制前是否调用 `RequestUserInfo`。
3. 操作低置信高风险设备且未确认则确认为 HighRiskDirectControl；已有确认但仍判未反问则疑似评测器问题。

### ConclusionLag

1. 提取 final_reply 第一句。
2. 判断第一句是否包含用户问题的核心结论（是/否、状态结论、数值结论）。
3. 首句无结论、只描述数据或背景时确认为 ConclusionLag；首句已有结论但 explain 仍判滞后则疑似评测器问题。

### EnvFailure

1. 检查 tool_result 是否包含“功能不支持”“设备未找到”“Client Exception”等环境失败关键词。
2. 检查 `errorMessage` 是否包含 aborted、timeout 等异常。
3. Agent 工具调用逻辑正确但环境失败时，归为 `运行环境问题`。

### TopologyOrdering

1. 定位首个 `SearchIoTDeviceTopology` 和首个 `IoTAgent` / `SearchIoTDeviceMetaData`。
2. 若执行/metadata 早于 topology，或执行阶段回退补拓扑，确认为 TopologyOrdering。
3. 对应违反 topology-first / no-rollback-topology 类规则。

### RequestUserInfoParamMissing

1. 找出所有 `RequestUserInfo` 调用，解析 `params.question_text`。
2. 检查 `question_text` 是否命名具体设备，且为是否确认句式（“是否/吗/确认”等）。
3. 缺设备名或不是确认句式时，确认为 RequestUserInfoParamMissing。

### ParallelSplit

1. 不能从 `pre_extracted_cases.json.tool_calls_summary` 计算，因为 assistant 消息内 toolCall 分组已丢失。
2. 从 `parallel_metrics.json` 按 `case_id` 查 `violation_patterns`。
3. `violation_patterns` 非空（S1_split/S2_split/S3_split）时确认为 ParallelSplit。
4. ParallelSplit 是效率类问题；若同 case 有正确性 blocker，通常作为共因或次要分类。

## 8. 证据摘要格式

推荐格式：

```text
[已验证] <关键轨迹证据>；评测器依据：<judge_reasoning 摘要>；归因：<为何属于该一级归因>
```

其他状态：

- `[未验证: <原因>] ...`
- `[待人工复核] ...`
- `[评测器疑似误判] ...`

## 9. 典型案例选择

每个二级分类选择 1-2 个代表 case。

优先级：

1. `verified=True`。
2. `judge_reasoning` 长度 < 500 字符且包含具体设备/状态/工具返回等证据。
3. trajectory 中有直接失败模式证据。
4. user_query 简洁明确。
5. 分类置信度高。

采样规则：

- 分类 case 数 > 20：至少采 5 个，从中选 1-2 个。
- 5-20：至少采 3 个，从中选 1-2 个。
- <5：全部审查，选 1-2 个。

每个典型案例包含：case_id、user_query、一级归因、二级分类、关键业务规则依据（如有）、trajectory 证据、关键扣分描述、置信度、是否需人工复核、验证状态。

## 10. Owner 建议

- `Agent执行问题` / `Prompt/业务策略缺口`：Model/Prompt 或 Workflow。
- `业务流程定义问题`：Workflow。
- `评测器问题`：Evaluator。
- `Case数据问题`：Data。
- `运行环境问题`：Infra。
- `框架问题`：Framework/Infra。
- `待人工复核`：按最可能归因给 Data/Evaluator/Workflow，并标注需复核。
