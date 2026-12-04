---
name: iot-eval-category-standard
version: 2.3.0
description: IoT评测二级分类固定集（业务规则锚定版）。规则违反类二级分类锚定 iot-control 业务规则目录 iot-control-rules.md 的具体规则 slug。analyze-xiaoaiclaw-eval-results 技能以此为准。
---

# IoT 评测二级分类标准（v2.3.0 业务规则锚定版）

## 1. 概述

本文件是 IoT 控制技能评测的**统一二级分类体系**，与评测器 `iot_eval_taxonomy.yaml` 的 canonical ID 对齐。分类来源：

- **业务规则**：`iot-control-rules.md`（从 SKILL.md + references/ 抽取的 70 条可校验规则，按 slug 索引）
- **评测器**：`ClawIoTStatusCheck` / `ClawIoTAnnotationCheck` / `ClawIoTAnnotationCheckEasy` / `IoTMultiRoundEvaluator`
- **评测集**：`iot-claw-check`（查询类）、`iot-claw-scene`（操控+场景类）、`iot-claw-dapan`（简单操控类）

### 1.1 命名约定

- **canonical ID**：评测器 `violations[].category` 发出的英文 ID（如 `MissingHighConf`、`ParamError`）。技能 fast-path 与 `verify_violations` 分派均以 ID 为 key，**不重命名**。
- **display_name**：报告/回写用的中文显示名，易于理解。ID 与 display_name 一一对应。
- **新增 ID**：本版新增 8 个 ID（`RequestUserInfoParamMissing` 等），已同步注册到 `iot_eval_taxonomy.yaml`，评测器 LLM judge 可原生发出。
- **umbrella 兜底**：`ParamError` / `AtomicViolation` 保留为兜底 ID，新增具体子类优先；子类 trajectory 信号不明确时回退 umbrella。

### 1.2 规则锚定

每个**规则违反类**二级分类在表格中标注 `锚定规则`（引用 `iot-control-rules.md` 的 slug）+ `来源`（SKILL.md 段）+ `trajectory 信号`（自动校验依据）。**非规则类**（env/框架/数据/评测器）显式标注「非规则问题」。

## 2. 一级归因定义（归一 8 类）

一级归因固定为以下集合，不得自行扩展。分为**规则层**与**非规则层**：

| 一级归因 | 层 | 定义 | Owner |
|----------|----|------|-------|
| Agent执行问题 | 规则 | Agent 推理/调用/回复逻辑违反业务规则 | Model/Prompt |
| Prompt/业务策略缺口 | 规则 | Agent 行为符合现有规则，但业务目标未被满足（规则边界不清/争议） | Prompt/Workflow |
| 业务流程定义问题 | 规则 | 业务流程定义本身矛盾/边界不清/规则缺失/与评测器口径不一致 | Workflow |
| 框架问题 | 非规则 | 编排/路由层未生效（如未加载 iot-control 技能），Agent 看不到规则 | Framework |
| 评测器问题 | 非规则 | 评测器判定与 trajectory/raw/业务规则不一致（过严/漏判/幻觉） | Evaluator |
| Case数据问题 | 非规则 | raw/annotation/环境状态之间存在矛盾或缺失 | Data |
| 运行环境问题 | 非规则 | 429 限流/超时/mock 环境设备不支持/未找到 | Infra |
| 待人工复核 | 非规则 | 证据不足，无法强行归因 | Manual |

> v1.x 的 `混合问题` 已废弃。多因 case 按 §4.1 severity 优先级取主分类，共因写入证据摘要。

## 3. 二级分类详细定义

### 3.1 规则违反类

| ID | display_name | 一级归因 | 锚定规则（slug） | 来源 | trajectory 信号 | 典型表现 |
|---|---|---|---|---|---|---|
| MissingHighConf | 漏执行高置信设备 | Agent执行问题 | R-scene-closure-all-high-confidence；R-ask-guard-P1-locatable-execute；R-high-confidence-must-execute-after-query | SKILL 3.4/5.4 P1；SCENE 场景命中闭包 | **有 IoTAgent 调用**，且 expected high_confidence 品类与 IoTAgent 实操品类差集非空，无合理消歧；**无 IoTAgent 调用的情况归 `NoEffectiveExec`（无有效执行），不再判 MissingHighConf** | "布置卧室睡觉"开了台灯调空调但忘了小夜灯；"看书环境"操控灯但漏调空调 |
| WrongDevice | 位置错配/非目标设备 | Agent执行问题 | R-location-inference-precise；R-select-by-location-device-attribute；R-master-location-priority-query | SKILL 2.3/3.1 | IoTAgent device_id 所属房间 ≠ 用户指定房间，或品类不匹配 | 问停车场摄像头，调了手机摄像头；要客厅却动卧室空调 |
| OverRecall | 闭包外设备过度召回 | Agent执行问题 | R-scene-matrix-closed-set；R-queue-scene-closure；R-hard-no-reuse-broadset；R-hard-exclude-soundbox | SCENE 使用原则/闭包；SKILL 3.4/4.3 | 实操品类 ⊄ (high ∪ low confidence)，或复用 Step1 宽集 | 操控标注外继电器射灯；操控音箱 |
| HighRiskDirectControl | 高危未确认直接执行 | Prompt/业务策略缺口 | R-highrisk-definition；R-highrisk-override-priority；R-highrisk-confirm-only-yes-no | SCENE 高危/覆盖优先级；SKILL 5.4 P2 | IoTAgent 操控高危品类且前置无 RequestUserInfo | "有点冷"直接操控电暖器；"泡泡脚"直接操控足浴盆 |
| Hallucination-Device | 虚构设备/功能 | Agent执行问题 | R-hard-no-fabrication；R-metadata-authoritative；R-device-id-list-from-topology；R-hard-H4-no-physical-hallucination | SKILL 2.2/3.1；H4 | IoTAgent/MetaData 目标 device_id 不在 Topology，或功能点不在 service_list | 拓扑无窗帘却"关闭客厅窗帘"；称有扫地机但拓扑无 |
| NoToolCall | 未调用IoT工具 | Agent执行问题 | R-ask-guard-P1-locatable-execute；R-atomic-operation-principle；R-scene-closure-all-high-confidence | SKILL 3.4/5.4 P1 | 加载了 iot-control 技能但 `tool_calls_summary` 无任何查询类/执行类 IoT 工具（IoTAgent/SearchIoTDevice*），`has_iot_tool=False`；适用所有评测场景 | 给文字清洁计划未调任何 IoT 工具 |
| WrongSkill | 误选非IoT技能 | Agent执行问题 | R-admission-car-vs-home；R-not-use-exclusions；R-scene-trigger-word-normalize | SKILL 准入判定；CAR | 已加载 iot-control 却选中 system-control/视频搜索/UI 等非 IoT 技能；**未加载 iot-control 一律 SkillRoutingError**（§4.1 硬前置规则） | "看电视节目"路由到视频搜索 |
| RequestUserInfoParamMissing **(新)** | 反问参数缺设备 | Agent执行问题 | R-highrisk-confirm-only-yes-no；R-ask-question-text-format；R-ask-device-selection-via-iotagent | SKILL 5.4 P2；TOOL question_text 内容格式 | RequestUserInfo.question_text 未命名具体设备 / 非是否确认句式 | 问"是否执行"但未说哪台电暖器；question_text 缺设备 ID |
| TrueDisambiguationNotAsked **(新)** | 真歧义未反问直接全量执行 | Agent执行问题 | R-ask-gates-G1-G3；R-ask-location-disambiguation；R-ask-device-selection-via-iotagent | SKILL 5.4 G1-G3 | 多家庭/多房间同名设备歧义且无 RequestUserInfo，直接全量操控 | 三个家同名灯全开未反问；3 台扫地机未消歧直接全传 |
| FunctionPointOverLimit **(新)** | 功能点超限未拆分 | Agent执行问题 | R-merge-preconditions-P1-P4（P4 ≤3 功能点）；R-atomic-single-device-action-value | SKILL 3.3 P4/2.2 | 单条 refined_request 含 >3 功能点 | 一条指令含开关+亮度+色温+月光模式 |
| DuplicateCallNotMerged **(新)** | 重复调用未合并 | Agent执行问题 | R-merge-same-category-class；R-merge-action-no-conflict；R-iotagent-batch-parallel；R-hard-no-sequential-wait-batch | SKILL 3.3/4.2 | 同品类+同执行类多条 IoTAgent 本可合并却拆多条/逐个等待 | 两次 IoTAgent 开同一组灯 |
| CrossCategoryMerged **(新)** | 跨品类错误合并 | Agent执行问题 | R-merge-cross-category-forbidden；R-hard-no-cross-category-merge；R-merge-preconditions-P1-P4 | SKILL 3.3 跨品类禁止合并 | 一条 refined_request 跨多品类（灯+空调+电视） | 一条指令合入灯/空调/电视 |
| ParallelSplit **(新)** | 并行拆分同轮工具跨轮 | Agent执行问题 | R-parallel-no-split-rounds；R-dispatch-matrix；R-s1-forbidden-patterns；R-metadata-status-on-demand-broadset；R-hard-no-sequential-wait-batch | SKILL [A] 并行规则/[B] S1 禁止模式/调度矩阵 | parallel_metrics violation_patterns ∈ {S1_split,S2_split,S3_split} | read(tool-spec) 与 Topology 分两轮；多个 IoTAgent 逐个串行 |
| TopologyOrdering **(新)** | 未先查拓扑就控制 | Agent执行问题 | R-topology-first-mandatory；R-no-rollback-topology；R-iotagent-frozen-queue；R-hard-no-rollback-in-step4；R-dependency-arcs | SKILL 1.1/Step 4 入口 | IoTAgent/MetaData 早于 SearchIoTDeviceTopology，或 Step4 后回退查 Topology | 未查拓扑直接发 IoTAgent；执行后回退补拓扑 |
| ParamValueVague **(新)** | 参数模糊档位未落地 | Agent执行问题 | R-attribute-value-landed；R-atomic-instruction-contract；R-metadata-authoritative；R-function-name-purify；R-function-downgrade-fuzzy-only | SKILL 2.2 属性值落地/MetaData 锚定 | refined_request 含"舒适/低速运转"而非"设置为 X" | "风扇调到舒适的风速"；"风速调低"无档位 |
| AtomicViolation *(umbrella)* | 原子能力违规（兜底） | Agent执行问题 | R-atomic-single-device-action-value；R-atomic-instruction-contract | SKILL 2.2 | 复合意图未拆，且不属于 FunctionPointOverLimit/DuplicateCallNotMerged/CrossCategoryMerged | "打开台灯并调色温"未拆（且无 P4 超限） |
| ParamError *(umbrella)* | 参数错误（兜底） | Agent执行问题 | R-topology-empty-params；R-queue-empty-no-enqueue；R-iotagent-params-from-queue | SKILL 4.3；TOOL 参数约束 | device_id_list 空/refined_request 空/参数格式错，且不属于上述子类 | device_id_list 传空数组收到 405 |
| SceneIncomplete | 场景维度未全覆盖 | Prompt/业务策略缺口 | R-scene-closure-all-high-confidence；R-mixed-intent-split；R-sequential-task-split；R-hard-context-isolation | SKILL 2/3.4；SCENE | 高置信品类部分入队但维度缺，或混合/顺序任务漏拆 | "看书环境"只开灯未调空调；多任务漏拆 |
| Hallucination-Status | 状态回传与实际数据不符 | Agent执行问题 | R-metadata-authoritative；R-hard-no-fabrication | SKILL Step 6 话术；H-FactCheck | final_reply 状态描述与 SearchIoTDeviceStatus 返回不一致 | 设备关着说开着；数值/单位错 |
| StateConfusion | 混淆在线/开关/运行状态 | Agent执行问题 | R-metadata-authoritative | SKILL Step 1 状态加载 | 混淆 online/on/status 字段语义 | online=true 当开机，实际 status=0 关闭 |
| LogicGap | 未正面回答核心问题 | Agent执行问题 | R-final-no-question；R-result-type-strategy；R-hard-context-isolation | SKILL 5.2.2/5.2.1.1 | 回复相关但非核心判断 | 问"空调多少度"答"电量百分之百" |
| DataDenial | 否定已有数据拒绝回答 | Agent执行问题 | R-result-type-strategy；R-hard-no-fabrication | SKILL 5.2.2 | 已获完整数据却称信息不全拒绝 | 已查全部灯关闭却称"无法确认" |
| FormatViolation | 未按规范使用回复标签 | Agent执行问题 | R-output-syntax-contract；R-tag-combination-rules；R-hard-H1-template；R-hard-no-bare-text；R-hard-no-step1-3-output | SKILL 5.1/5.3 H1 | 裸文本/标签缺失/标签错用 | 回复未用 concise_summary 包裹 |
| ProactiveSuggestion | 查询类主动建议操控 | Agent执行问题 | R-ask-guard-P3-no-followup；R-final-no-question；R-hard-H2-no-question；R-hard-no-ask-after-done；R-detailed-answer-object-only | SKILL 5.4 P3/5.2.1.1/H2 | 查询后主动问"要不要关/开/调" | 问温度后说"要不要帮你调高" |
| EnglishInResponse | 话术含非专有名词英文 | Agent执行问题 | R-hard-H5-objective-concise | SKILL 5.3（StatusCheck） | 回复含非品牌名英文 | "热水器处于 standby 状态" |
| CommonSenseMisleading | 违反安全/生活常识结论 | Agent执行问题 | R-hard-H4-no-physical-hallucination；R-hard-H5-objective-concise | SKILL 5.3 H4/H5 | 给出违反常识结论 | — |
| InfoExposure | 回复暴露内部细节 | Agent执行问题 | R-output-syntax-contract | SKILL 5.1 | 暴露设备 ID/工具名/推理过程 | — |
| ExpressionFlaw | 话术机械/评价错误 | Agent执行问题 | R-result-type-strategy；R-scene-control-no-device-name；R-detailed-answer-object-only；R-hard-H3-no-evaluation | SKILL 5.2.2/5.2.4 | 话术机械/歧义/评价错误（Agent 侧） | 场景操控话术含设备名 |

#### EasyTask 专属（ClawIoTAnnotationCheckEasy，双维度评分）

下列分类沿用 v1.x 定义，规则锚定见各条；EasyTask 评测器不涉场景推理/置信度。详细定义见 v1.x 文档：EasyTask-IntentUnresolved（R-atomic-single-device-action-value）、EasyTask-ClarifyNoAction（R-ask-guard-P1-locatable-execute/R-exec-class-direct-vs-ask）、EasyTask-NegativeCmdNoAction（R-atomic-single-device-action-value）、EasyTask-UnsupportedNoAction（R-iotagent-client-exception-skip，非规则）、EasyTask-NoActionWithCorrectIntent（R-atomic-operation-principle）、EasyTask-ParamOmission（R-atomic-instruction-contract）、EasyTask-IntentOmission（R-mixed-intent-split）、EasyTask-SemanticDeviation（R-function-name-purify，非硬规则）、EasyTask-WebRoutingToNonIoT（R-admission-car-vs-home）。

### 3.2 非规则类（显式标注「非规则问题」）

| ID | display_name | 一级归因 | 说明 | trajectory 信号 |
|---|---|---|---|---|
| EnvFailure | 环境执行失败 | 运行环境问题 | mock 返回暂不支持/无响应/需授权/未找到；Agent 逻辑正确；score 通常 0.5 | IoTAgent result_preview 含"功能不支持/设备未找到/Client Exception/无响应/检查授权"；R-iotagent-client-exception-skip |
| SkillRoutingError | 技能路由错误 | 框架问题 | **硬前置规则**：只要轨迹未加载 iot-control 技能（`trajectory_summary.skill_loaded=False`）即统一归此类，不再叠加其他问题标签（见 §4.1）；框架未加载 iot-control 技能直接处理 IoT 请求（R-skill-load-parallel-topology 未生效，框架侧 fault） | tool_calls_summary 无 `skill_read`（name 含 iot-control）且无 `read iot-control/SKILL.md`（路径参数兼容 path/file_path/filePath/file/filename 键）；`trajectory_summary.skill_loaded=False` |
| Pipeline-MessageEmpty | 轨迹消息空 | 运行环境问题 | Pipeline 序列化 bug，某条 message content 为空导致评测失败 | stopReason/errorMessage 含 content empty |
| FlowInterruption **(新)** | 流程中断 | 框架问题 | 模型调用工具（非 RequestUserInfo）后无后续动作、无最终回复；属编排/框架层中断，不体现 Agent 能力，**计算指标前先过滤**，单独报告占比与影响 | 末条 assistant 消息含非 RequestUserInfo 工具调用，且其后无 assistant 消息/最终回复；适配器 `flow_interruption=True` |
| NoEffectiveExec **(新)** | 无有效执行 | Agent执行问题 | 非查询类（操控/场景类）评测 case 未调用执行类工具 IoTAgent（`iotagent_calls` 为空且 `has_iot_tool=True`=有查询类工具但无执行）；技能侧确定性分类（同 `FlowInterruption` 先例，**未注册评测器 `iot_eval_taxonomy.yaml`**）；**区别于评测器 prompt 豁免条款中的同名描述**（`claw_iot_annotation_check.py` 原则5：IoTAgent 被调但返回选择类 reply 致交互中断——彼为豁免，本类为问题） | `trajectory_summary.iotagent_calls` 为空 且 `has_iot_tool=True` 且 dataset_name 非查询类（含「场景/操控/意向性」） |
| AnnotationMismatch | 标注不一致 | Case数据问题 | 标注场景/高置信列表与 scene-inference 矩阵矛盾 | expected_result 与 SCENE 矩阵定义冲突 |
| EvaluatorTooStrict | 评测器过严 | 评测器问题 | explain 与 trajectory/规则不一致（如用户显式提及设备仍判需反问）；verify_violations 返回 verified=False 且人工确认评测器错 | 自动验证 verified=False + 人工复核 |
| ConclusionLag | 核心判断未首句给出 | 评测器问题 / Agent执行问题 | 数据准确但未结论先行；**主归因视 case**：评测器过严→评测器问题；确实滞后→Agent执行问题（锚定 R-query-template-positive） | final_reply 首句非核心判断 |
| LackInsight | 仅复读数据无评价 | 评测器问题 | 准确回传但无专业评价/闭环建议（StatusCheck 0.6） | final_reply 仅数据无评价 |
| Unclassified | 待人工复核 | 待人工复核 | explain 不足以自动归因 | explain 空/无法命中 |

> `ConclusionLag` / `ExpressionFlaw` 在 v1.x 存在主归因冲突（std 说评测器问题，yaml 说 Agent执行问题）。本版规则：先按 trajectory 判定 Agent 是否真有话术缺陷——有则 Agent执行问题，无（评测器误判）则评测器问题。
>
> `FlowInterruption` 为技能侧确定性分类（同 `Pipeline-MessageEmpty` 先例）：由适配器根据 trajectory 自动标记 `flow_interruption` flag，**未注册到评测器 `iot_eval_taxonomy.yaml`**，不作为 violations category 由评测器发出。子类型：`no_final_answer`（agent_output 去掉 `<explanation>` 片段后无实质文本）与 `has_final_answer_in_agent_output`（agent_output 有完整最终回复但轨迹在 toolResult 截断，属轨迹记录缺陷）。

## 4. 分类使用规则

### 4.1 severity 优先级（多因 case 取主分类）

> **过滤类**：`FlowInterruption`（流程中断）不参与 severity 排序——适配器已确定性标记 `flow_interruption=True` 的 case 在完成度/质量指标计算前先过滤，单独报告占比与对整体指标的影响（见 `flow_interruption_summary`），不进入常规问题分类。
>
> **技能未加载硬前置规则**：`trajectory_summary.skill_loaded=False`（轨迹未加载 iot-control 技能；加载信号＝`skill_read` 工具调用 name 含 `iot-control`，或 `read` 工具调用路径含 `iot-control/SKILL.md`——路径参数兼容 path/file_path/filePath/file/filename 多种键名，嵌套在 `xiaoai_web_call` 中的调用同样计入）的 case，主分类一律 `SkillRoutingError`、一级归因固定 `框架问题`，**不再叠加其他问题标签**（如 MissingHighConf、Hallucination-Status、NoToolCall、WrongSkill 等——不参与 severity 排序、不写入 `secondary_categories`）；评测器原始 labels 仍保留在 `raw_violation_categories` 供审计。原因：Agent 从未看到 IoT 业务规则，其下游行为标签（遗漏设备、状态幻觉等）无独立归因意义，根因在技能加载/路由链路。

一个 case 多个 violation 时，主二级分类按 severity 优先级取最高，其余写入证据摘要：

1. **0 分硬伤类**（blocker，正确性）：Hallucination-Device/Hallucination-Status、WrongDevice、HighRiskDirectControl、NoToolCall、NoEffectiveExec、TrueDisambiguationNotAsked、CrossCategoryMerged、TopologyOrdering、StateConfusion、LogicGap、DataDenial
2. **0 分合并/召回类**：FunctionPointOverLimit、DuplicateCallNotMerged、MissingHighConf、OverRecall、SceneIncomplete、WrongSkill、RequestUserInfoParamMissing、ParamValueVague
3. **兜底 umbrella**：ParamError、AtomicViolation（仅当具体子类信号不明确）
4. **效率类**：ParallelSplit（见 §4.3 特殊处理）
5. **非规则类**（通常 score 0.5/0.6）：EnvFailure、SkillRoutingError、AnnotationMismatch、EvaluatorTooStrict、ConclusionLag、LackInsight、ExpressionFlaw、FormatViolation、ProactiveSuggestion、EnglishInResponse

> **NoToolCall / NoEffectiveExec / MissingHighConf 互斥规则**：三者按 `has_iot_tool` + `iotagent_calls` 二分互斥——`has_iot_tool=False`（无任何查询类/执行类 IoT 工具）→ `NoToolCall`；`has_iot_tool=True` 且 `iotagent_calls` 空 → `NoEffectiveExec`（仅非查询类）；`iotagent_calls` 非空 且高置信遗漏 tag → `MissingHighConf`。非查询类无 IoTAgent 的 case 按 `has_iot_tool` 二分落 NoToolCall/NoEffectiveExec，不再判 MissingHighConf。

### 4.2 umbrella vs 子类优先

- 评测器发出 `ParamError` → 检查 trajectory 是否命中 `RequestUserInfoParamMissing`/`ParamValueVague`/`TrueDisambiguationNotAsked` 信号；命中则提升为子类，否则保留 `ParamError`。
- 评测器发出 `AtomicViolation` → 检查是否命中 `FunctionPointOverLimit`/`DuplicateCallNotMerged`/`CrossCategoryMerged`；命中则提升，否则保留 `AtomicViolation`。
- 无 violations 走 AI 路径时，优先匹配具体子类，兜底再考虑 umbrella。

### 4.3 ParallelSplit 特殊处理

`ParallelSplit` 是规则违反（R-parallel-no-split-rounds）但**通常不阻塞正确性**（效率 only）：

- case 非合规且**另有正确性 blocker** → 正确性 blocker 为主分类，`ParallelSplit` 写入证据摘要作共因。
- case 非合规且**无其他 blocker**（如满分 case 或仅效率问题）→ `ParallelSplit` 可为主分类（owner Model/Prompt）。
- 信号源：`parallel_metrics.json` 的 `violation_patterns`（S1_split/S2_split/S3_split），**不可**从 `pre_extracted_cases.json` 的 `tool_calls_summary` 计算（assistant 消息内分组已丢失）。

### 4.4 评测器适配

| 评测集 | 评测器 | 主要二级分类 |
|--------|--------|--------------|
| iot-claw-check | StatusCheck | Hallucination-Status, StateConfusion, DataDenial, WrongDevice, LogicGap, EnglishInResponse, ProactiveSuggestion, FormatViolation, ConclusionLag, LackInsight, ExpressionFlaw, CommonSenseMisleading, InfoExposure |
| iot-claw-scene | AnnotationCheck | Hallucination-Device, MissingHighConf, NoToolCall, NoEffectiveExec, AtomicViolation, WrongSkill, OverRecall, ParamError, HighRiskDirectControl, SceneIncomplete, EnvFailure, EvaluatorTooStrict, AnnotationMismatch + 新 8 类（RequestUserInfoParamMissing, TrueDisambiguationNotAsked, FunctionPointOverLimit, DuplicateCallNotMerged, CrossCategoryMerged, ParallelSplit, TopologyOrdering, ParamValueVague） |
| iot-claw-dapan | AnnotationCheckEasy | EasyTask-* + NoToolCall, NoEffectiveExec, WrongDevice |

### 4.5 置信度判定

| 置信度 | 条件 |
|--------|------|
| 高 | trajectory+raw+explain 三方交叉验证，归因明确；或自动验证 verified=True |
| 中 | 两方面证据支持，第三方面不足/微矛盾；或 verified=None |
| 低 | 仅一方面证据，或证据矛盾；verified=False 需人工复核 |

## 5. 归因判定优先级

case 可能命中多个一级归因时，**非规则层优先于规则层**（避免把环境/数据/评测器问题算到 Agent 头上）：

**非规则层**（按优先级）：
1. 运行环境问题 — errorMessage 含 429/超时/服务异常，或 IoTAgent 返回明确环境失败
2. 框架问题 — 框架未加载 iot-control 技能（SkillRoutingError；`trajectory_summary.skill_loaded=False` 为确定性信号，加载信号＝`skill_read` name 含 `iot-control` 或 `read` 路径含 `iot-control/SKILL.md`，见 §4.1 硬前置规则）
3. Case数据问题 — raw/annotation/环境状态矛盾
4. 评测器问题 — explain 与 trajectory/raw/规则不一致（含自动验证 verified=False 且人工确认评测器错）

**规则层**（非规则层均不适用时）：
5. Agent执行问题 — 业务规则清楚、case 数据正常、评测器合理，trajectory 确实违反规则
6. Prompt/业务策略缺口 — Agent 行为符合现有规则但业务目标未满足（规则边界争议）
7. 业务流程定义问题 — 业务流程定义本身矛盾/缺失

**兜底**：
8. 待人工复核 — 证据不足

## 6. 版本记录

| 版本 | 日期 | 变更 |
|------|------|------|
| 2.3.0 | 2026-10-09 | 收窄 `MissingHighConf`：须**有 IoTAgent 调用**（实操品类与 high_confidence 差集非空），无 IoTAgent 调用的情况改归新分类。新增 `NoEffectiveExec`（无有效执行）：非查询类（操控/场景类）case 未调用执行类工具 IoTAgent（`iotagent_calls` 空 且 `has_iot_tool=True`=有查询类工具但无执行），技能侧确定性分类（同 `FlowInterruption` 先例，未注册 `iot_eval_taxonomy.yaml`），区别于评测器 prompt 豁免条款同名描述。`NoToolCall` 对齐确定性信号 `has_iot_tool=False`（未调用任何查询类/执行类 IoT 工具），适用所有评测场景。三者按 `has_iot_tool`+`iotagent_calls` 互斥（见 §4.1）。基于 Run 14897（252 case，119 无 IoTAgent 中 36 has_iot_tool=True 误归 MissingHighConf/NoToolCall）实测归纳：重算后 NoToolCall 51（全 has_iot_tool=False）、NoEffectiveExec 23（全 has_iot_tool=True/iotagent 空）、MissingHighConf 2（全 iotagent 非空）。 |
| 2.2.0 | 2026-08-18 | `SkillRoutingError` 硬前置规则：轨迹未加载 iot-control 技能（`skill_loaded=False`；加载信号＝`skill_read` 工具调用 name 含 `iot-control`，或 `read` 工具调用路径含 `iot-control/SKILL.md`——路径参数兼容 path/file_path/filePath/file/filename 多种键名）的 case 主分类一律 SkillRoutingError（框架问题），不再叠加 MissingHighConf/Hallucination-Status/NoToolCall/WrongSkill 等其他问题标签（不写 secondary_categories）；评测器原始 labels 保留于 raw_violation_categories。WrongSkill 收窄为「已加载 iot-control 仍误选非 IoT 技能」。基于 Run-[上线]iot场景评测集20260703-座舱（348 case）实测归纳：SkillRoutingError 39 例（26.53%）为最大主分类，0×22/2×5/3×12；检测曾漏 `skill_read` 信号致 19 例假阴性（2026-08-18 修复）。 |
| 2.1.0 | 2026-08-18 | 新增 `FlowInterruption`（流程中断）过滤类分类：模型调用非 RequestUserInfo 工具后无后续动作。技能侧确定性检测（适配器 `flow_interruption` flag，未注册评测器 taxonomy），完成度/质量指标先过滤该类 case，报告单独输出占比与对整体指标的影响。基于 Run-IoT查询扩展场景评测集-0813_1316_7770（143 case，23 中断）实测归纳。 |
| 2.0.0 | 2026-07-01 | **业务规则锚定版**。一级归因归一为 8 类（新增 `框架问题`/`业务流程定义问题`，废弃 `混合问题`）。二级分类拆 `ParamError`/`AtomicViolation` umbrella，新增 8 个规则锚定子类（RequestUserInfoParamMissing, TrueDisambiguationNotAsked, FunctionPointOverLimit, DuplicateCallNotMerged, CrossCategoryMerged, ParallelSplit, TopologyOrdering, ParamValueVague）。每条规则违反类锚定 `iot-control-rules.md` 的规则 slug。同步注册到评测器 `iot_eval_taxonomy.yaml`。基于 iot-claw-scene_soundbox_260630_2300 (348 case, 57 非满分) 实测归纳。 |
| 1.2.0 | 2026-06-24 | 新增 EasyTask-WebRoutingToNonIoT、Pipeline-MessageEmpty |
| 1.1.0 | 2026-05-14 | 新增 EasyTask 专属 8 分类 |
| 1.0.0 | 2026-05-14 | 初始版本 |
