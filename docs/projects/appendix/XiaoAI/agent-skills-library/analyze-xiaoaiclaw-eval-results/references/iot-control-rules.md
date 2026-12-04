---
name: iot-control-rules
version: 1.0.0
description: iot-control 技能业务规则目录。从 SKILL.md 及 references/ 抽取的可校验规则，作为 IoT 评测二级分类的锚定依据。分类标准 iot-eval-category-standard.md 按 slug 引用本文件。
---

# iot-control 业务规则目录

本文件是 IoT 评测二级分类的**规则锚定源**。每条规则有稳定 `slug`、名称、来源文件+段、一句话约束（引用原文关键词）、`applies_to_categories`（锚定的二级分类 ID）。规则原文以 `/home/cl/ai/xiaoaiclaw/xiaoaiclaw-ops/skills/iot-control/` 下的 SKILL.md 与 references/ 为准；本文件为精简索引，不重复大段原文。

来源缩写：`SKILL` = `SKILL.md`；`TOOL` = `references/tool-spec.md`；`SCENE` = `references/scene-inference-strategy.md`；`CAR` = `references/car-vs-home-intent-judge.md`；`MULTI` = `references/multi-turn-session-flow.md`。

> 工具代际说明：规则表中的 `IoTAgent` / `SearchIoTDeviceTopology` 等为旧版工具名；新版执行工具为 `OperateIoTDevice`（仅 `interaction_mode=operate` 计执行，`confirm_*/list_device` 为交互卡），合并查询为 `SearchIoTDevice`，分析脚本经 `scripts/iot_tools.py` 统一识别新旧两代。

## 1. 技能加载与路由

| slug | 名称 | 来源 | 约束（关键词） | applies_to_categories |
|---|---|---|---|---|
| R-skill-load-parallel-topology | tool-spec 必与 Topology 同轮并行加载 | SKILL [B] S1 启动规则 | 禁止 Step1 前单独预加载 tool-spec；`read(tool-spec)` 必须与 `SearchIoTDeviceTopology` 同轮并行 | SkillRoutingError, ParallelSplit, TopologyOrdering |
| R-skill-load-scene-on-demand | 场景/感受表达 S1 同轮加载 scene | SKILL S1 启动规则脚注† | 场景/模糊/感受表达必须在 S1 同轮追加 `read(scene-inference-strategy)` | SkillRoutingError, ParallelSplit |
| R-s1-forbidden-patterns | S1 禁止拆轮模式 | SKILL S1 禁止模式 | 禁止 read(tool-spec) 单独一轮；禁止 read+Topology 后单独 read(scene)；禁止先查 Topology 再判是否需 scene | ParallelSplit |
| R-admission-car-vs-home | 车载 vs 家居准入判定 | SKILL 准入判定；CAR Hard Rules | 座舱明确操控座舱设备/「车上的…」→车载转 system-control；家居设备→iot-control | WrongSkill |
| R-not-use-exclusions | 不使用本技能的场景 | SKILL When to Use | 手机/音箱系统功能、App 内操作、非米家设备、参数问答/故障诊断、信息检索不使用本技能 | WrongSkill |

## 2. 拓扑/元数据/状态查询

| slug | 名称 | 来源 | 约束 | applies_to_categories |
|---|---|---|---|---|
| R-topology-empty-params | Topology 参数为空 | SKILL S1 表；TOOL SearchIoTDeviceTopology | `params: {}`，禁止增加任何参数 | ParamError |
| R-topology-once-per-request | 当前请求内 Topology 最多一次 | SKILL Step 1.1 | 已获拓扑后禁止重查，只能基于已有拓扑缩小候选 | TopologyOrdering |
| R-topology-first-mandatory | 需定位设备/生成 device_id_list 时首次必查拓扑 | SKILL Step 1.1 | 需定位家庭/房间/设备或生成 device_id_list 且尚未查 Topology→必须调用 | TopologyOrdering |
| R-no-rollback-topology | Step 4 执行阶段禁止回退补拓扑 | SKILL Step 1.1 / Step 4 入口 | Step 4 后不得回退重查 Topology | TopologyOrdering |
| R-metadata-status-on-demand-broadset | MetaData/Status 按需宽集一次性同轮加载 | SKILL Step 1.2 | 需同时加载 MetaData+Status 时必须同轮并行，禁止顺序拆轮 | ParallelSplit |
| R-high-confidence-must-execute-after-query | 高置信设备查询后必须继续 IoTAgent | SKILL Step 1.2 | 高置信设备查询功能/状态后必须继续 IoTAgent 操控，禁止只查询后收尾或反问 | MissingHighConf, NoEffectiveExec |
| R-device-id-list-from-topology | device_id_list 来自拓扑 real_did | SKILL device_id_list 构建；TOOL | real_did 是后续工具 device_id_list 的唯一来源 | WrongDevice, Hallucination-Device |
| R-metadata-authoritative | MetaData service_list 为唯一权威源 | SKILL Step 2.2 MetaData 锚定；TOOL | 原子指令及 refined_request 以 service_list 为权威，禁止臆造设备不具备的功能 | Hallucination-Device, ParamValueVague |
| R-no-metadata-no-fabrication | 禁止无功能点信息臆造请求或参数 | SKILL Step 2.1/2.2 | 缺 MetaData/Status 时按矩阵补充 S2，不得臆造 | Hallucination-Device, ParamError |
| R-query-empty-no-brute-force | 状态查询空结果禁止改写扩范围 | SKILL Step 4.5 | service_list 空属数据未上报，直接记录空结果，禁止扩范围/加不相关设备暴力查询 | OverRecall |

## 3. 设备选择与品类闭包

| slug | 名称 | 来源 | 约束 | applies_to_categories |
|---|---|---|---|---|
| R-select-by-location-device-attribute | 通用筛选三维度 | SKILL Step 3.1 通用筛选 | 按 位置/设备品类子品类设备名/属性 三维度筛选 | WrongDevice |
| R-hard-exclude-soundbox | 硬排除音箱 | SKILL Step 3.1 硬排除 0 | soundbox 任何路径不得进候选集、不得传入 device_id_list、不得作 IoTAgent 目标 | OverRecall, WrongDevice |
| R-master-location-priority-query | 主控位置优先（仅查询类） | SKILL Step 3.1 特殊筛选 2 | 未指定位置且主控房间有候选→仅保留主控房间 | WrongDevice |
| R-exec-class-direct-vs-ask | 执行类别判定（直接执行/直接反问） | SKILL Step 3.2 | 明确指令默认直接执行；模糊按置信度/位置指向性判定；任一适用直接反问即反问 | MissingHighConf, HighRiskDirectControl, TrueDisambiguationNotAsked |
| R-atomic-instruction-contract | 原子指令对象契约 | SKILL 原子指令对象契约 | [动作]+[对象:单一品类/子品类或设备名]+[可选属性值取自 MetaData] | AtomicViolation, ParamValueVague |
| R-atomic-single-device-action-value | 原子指令单一性 | SKILL Step 2.2 校验清单 | 单一设备+单一动作意图+单一功能值；全量词忠实 | AtomicViolation, FunctionPointOverLimit |
| R-attribute-value-landed | 属性值落地用「设置为」句式 | SKILL Step 2.2 MetaData 锚定 | 属性值取自 MetaData 可选值/范围，用「设置为」；禁止「舒适/低速运转」等模糊值 | ParamValueVague |
| R-function-name-purify | 功能名/模式名净化 | SKILL Step 2.3 | 含括号/斜杠符号时省略符号内容仅保留主名称纯文本 | ParamValueVague |
| R-function-downgrade-fuzzy-only | 功能点降级仅限意向性模糊指令 | SKILL Step 2.3 功能点降级 | 仅模糊指令且无目标功能点/感受词无法映射时可降级开关；明确指令缺功能点保留下发不降级 | ParamValueVague |
| R-mixed-intent-split | 混合意图必须先拆后分类 | SKILL 混合意图拆分 | 明确+模糊部分先拆，明确直接执行，模糊按场景推理；禁止整体只按一种处理 | SceneIncomplete, AtomicViolation |
| R-sequential-task-split | 多连续任务按顺序词拆分 | SKILL 多连续任务拆分 | 含「之后/然后/再/接着」拆独立子任务；子任务 N 歧义不阻塞 N-1 | SceneIncomplete |
| R-merge-same-category-class | 同品类+同执行类别合并 | SKILL Step 3.3 指令合并 | 同品类+同执行类别原子指令合并产 refined_request，只减调用不改语义 | DuplicateCallNotMerged |
| R-merge-cross-category-forbidden | 跨品类禁止合并 | SKILL Step 3.3 跨品类禁止合并 | 不同品类必须拆为独立 IoTAgent 并行执行，禁止合入同一条 refined_request | CrossCategoryMerged |
| R-merge-preconditions-P1-P4 | 合并前提 P1-P4 | SKILL Step 3.3 合并前提 | P1 位置忠实/P2 位置不添加/P3 全量语义补充/P4 单条 refined_request 最多 3 功能点超出拆分 | FunctionPointOverLimit, CrossCategoryMerged |
| R-merge-action-no-conflict | 动作无冲突才可合并 | SKILL Step 3.3 合并规则 | 禁止合并方向相反动作（开+关）或同属性不同值；设备集不同不合并 | DuplicateCallNotMerged, CrossCategoryMerged |
| R-queue-empty-no-enqueue | device_id_list 为空禁止入队 | SKILL Step 3.4 | 入队前 device_id_list 为空→禁止入队/继续判定/工具调用，直接 Step 5 兜底 | ParamError, NoToolCall |
| R-queue-scene-closure | 场景指令按场景闭包入队 | SKILL Step 3.4 | 按场景闭包入队，可用高置信不得漏召，矩阵外不得擅自召回，高危覆盖优先 | MissingHighConf, OverRecall |
| R-scene-matrix-closed-set | 场景矩阵高/低置信为闭集 | SCENE 使用原则 | 命中矩阵行后高置信+低置信是候选闭集；除用户显式点名外不得召回矩阵外品类 | OverRecall |
| R-scene-closure-all-high-confidence | 场景命中闭包全召回高置信 | SCENE 场景命中闭包 | 用户位置/主控/场景范围内的高置信品类必须全部入队；非高危高置信直接执行 | MissingHighConf, SceneIncomplete |
| R-scene-trigger-word-normalize | 场景触发词归一映射 | SCENE 场景触发词归一 | 看剧→游戏影音；放松→休息放松（禁漂移休闲养身）；刺眼→日照遮阳；脏衣服→洗衣晾衣 | WrongSkill, SceneIncomplete |
| R-location-inference-precise | 位置推理忠实原文 | SKILL Step 2.3 位置推理 | 指定具体位置→指令含该位置不推理他房；未指定→禁含具体位置；房间名精确匹配优先，禁止因包含关系房间名反问 | WrongDevice, RequestUserInfoParamMissing |

## 4. 高风险品类确认

| slug | 名称 | 来源 | 约束 | applies_to_categories |
|---|---|---|---|---|
| R-highrisk-definition | 高危设备定义与品类表 | SCENE 高危设备说明 | 非用户显式指定设备+动作时必须先确认禁止直接执行；含厨电/大功率发热(电暖器暖风机/足浴盆/电热毯水暖毯)/洗涤/电源开关/饮水液体/开窗器 | HighRiskDirectControl |
| R-highrisk-override-priority | 高危覆盖优先级 | SCENE 高危覆盖优先级 | 设备同属场景高置信和高危时高危优先；仅表达场景/目标→高危进直接反问禁直接执行；同场景非高危高置信仍直接入队 | HighRiskDirectControl |
| R-highrisk-confirm-only-yes-no | 高危反问只问是否执行 | SKILL 5.4 P2；反问场景格式 | question_text 必须是风险确认（「是要帮你把电暖器打开吗？」），禁止收集参数（调几度/太热太冷），须命名具体设备 | HighRiskDirectControl, RequestUserInfoParamMissing |
| R-highrisk-route-s1b-s4 | 场景推理含高危走 S1-B→S4 确认 | SKILL 调度矩阵 | 命中低置信/高危时 S4=RequestUserInfo（低置信），高置信 S3 直接执行 | HighRiskDirectControl |

## 5. 反问/消歧规则

| slug | 名称 | 来源 | 约束 | applies_to_categories |
|---|---|---|---|---|
| R-ask-only-two-cases | 仅两类允许反问 | SKILL 5.4 反问契约 | 仅 Step 3.2 判「直接反问」+ IoTAgent 返回选择/确认类 reply 且 execution_id 非空 可反问 | TrueDisambiguationNotAsked, RequestUserInfoParamMissing |
| R-ask-silent-before-call | 反问调用前完全静默 | SKILL 5.4；TOOL RequestUserInfo 组装规则 | 直接调用 RequestUserInfo；调用前不输出 explanation/标签/自然语言 | FormatViolation |
| R-ask-gates-G1-G3 | 反问准入三门槛同时满足 | SKILL 5.4 G1-G3 | G1 真歧义（已可唯一确定→直接执行）/G2 引导 IoT/G3 聚焦控制（禁收集主观偏好或参数细节）；三门槛同时满足 | TrueDisambiguationNotAsked |
| R-ask-guard-P1-locatable-execute | P1 可定位优先执行禁反问 | SKILL 5.4 P1 | 设备/位置可由拓扑或场景确定时必须执行，禁止反问（明确单指令、场景高置信属此） | MissingHighConf, NoToolCall |
| R-ask-guard-P3-no-followup | P3 已完成禁追问 | SKILL 5.4 P3 | 查询后禁问开关调；操控成功后禁问还需要别的吗；已查询/已成功/未找到/不支持时不得反问 | ProactiveSuggestion |
| R-ask-location-disambiguation | 位置指代特例家庭/房间消歧 | SKILL 5.4 位置指代特例 | 主控无锚点+多家庭/房间无法唯一定位→真歧义可反问家庭/房间；能唯一确定→P1 直接执行 | TrueDisambiguationNotAsked |
| R-ask-device-selection-via-iotagent | 设备选择消歧须由 IoTAgent 触发 | SKILL 5.4 末段 | 设备选择消歧（哪台洗衣机）必须由 IoTAgent 返回触发，严禁查完拓扑主动发起 | TrueDisambiguationNotAsked, RequestUserInfoParamMissing |
| R-ask-question-text-format | question_text 组装格式 | TOOL RequestUserInfo question_text 内容格式 | 格式 A 总结+反问；格式 B 明细+总结+反问；不使用标签；上步有 UI 卡片则末尾含 UI 标签 | RequestUserInfoParamMissing |

## 6. IoTAgent 控制执行

| slug | 名称 | 来源 | 约束 | applies_to_categories |
|---|---|---|---|---|
| R-iotagent-frozen-queue | Step 4 进入前队列冻结 | SKILL Step 4 首段 | 本步只消费队列项；禁止重筛设备/扩大 device_id_list/回退补查/重套 2.2 原子规范 | TopologyOrdering, OverRecall |
| R-iotagent-batch-parallel | 同批直接执行-操控类同轮并行 | SKILL Step 4.2 | 同批所有直接执行-操控类必须同轮并行 IoTAgent；禁止逐个等待或边执行边补 | ParallelSplit, DuplicateCallNotMerged |
| R-iotagent-params-from-queue | IoTAgent 参数来自合并队列项与精筛列表 | SKILL Step 4.3；TOOL IoTAgent | refined_request 用 3.3 合并项；device_id_list 用 3.1 精筛；禁止复用 Step 1 宽集；首次禁传 prev_execution_id | OverRecall, ParamError |
| R-iotagent-retry-once | Semantic/Cloud Error 重试一次 | SKILL Step 4.4；TOOL | 重新生成 refined_request 重试 1 次；重试保持原动作方向不变仅修正属性值/参数格式 | ParamValueVague |
| R-iotagent-client-exception-skip | Client Exception/不支持静默跳过 | SKILL Step 4.4 | 标记后静默跳过禁止重试，Step 5 禁止提及 | EnvFailure |
| R-iotagent-retry-direction-locked | 重试不得翻转动作方向 | SKILL Step 4.4 重试不变量 | 重试 refined_request 保持原动作方向（开/关/调节）不变 | AtomicViolation |
| R-atomic-operation-principle | 原子操作与执行优先原则 | SKILL 执行优先原则 | 除直接反问/IoTAgent 返回确认外所有可定位目标必须执行/查询；已完成/查询结果/未找到/不支持不得追问 | MissingHighConf, NoToolCall, ProactiveSuggestion |

> **MissingHighConf / NoEffectiveExec 锚定说明（v2.3.0）**：锚定 `MissingHighConf` 的规则（`R-high-confidence-must-execute-after-query`、`R-exec-class-direct-vs-ask`、`R-queue-scene-closure`、`R-scene-closure-all-high-confidence`、`R-ask-guard-P1-locatable-execute`、`R-atomic-operation-principle`）均**要求有 IoTAgent 调用**才适用——无 IoTAgent 调用的非查询类 case 改归 `NoEffectiveExec`（无有效执行），不再判 `MissingHighConf`/`NoToolCall`。`NoEffectiveExec` 为技能侧确定性分类，未注册 `iot_eval_taxonomy.yaml`，详见 `iot-eval-category-standard.md §3.2/§4.1`。

## 7. 最终回复/话术规范

| slug | 名称 | 来源 | 约束 | applies_to_categories |
|---|---|---|---|---|
| R-output-syntax-contract | 输出语法契约（最高优先级） | SKILL 输出语法契约 | 过程只用 explanation；最终只用 concise_summary（+detailed_answer）；反问只调 RequestUserInfo 调用前不输出；标签外禁自然语言 | FormatViolation |
| R-tag-combination-rules | 标签组合规则 | SKILL 5.1 组合规则 | 总结播报→concise_summary；+查询明细→+detailed_answer；有反问→不输出任何标签/自然语言 | FormatViolation |
| R-final-no-question | 最终回复禁问规则 | SKILL 5.2.1.1 | 非反问路径必须句号结束，不得含问号/疑问语气/后续建议；禁查询后问开关调、未找到后问设备名、成功后问还需要别的吗 | ProactiveSuggestion, LogicGap |
| R-result-type-strategy | 结果类型话术策略 | SKILL 5.2.2 | 全部成功短句确认；部分成功先确认再半句异常；全部失败客观说明不反问；静默失败不进话术；功能不支持一句话句号结束 | LogicGap, ExpressionFlaw |
| R-query-template-positive | 查询类话术正向模板 | SKILL 5.2.3 | 必须套模板陈述事实，句号结束，不跨到操控或反问 | ConclusionLag, LogicGap |
| R-control-template-positive | 操控类话术正向模板 | SKILL 5.2.4 | 全部/部分/全部失败/条件/不支持各有模板；语气干脆句号结束禁解释补充 | LogicGap, ExpressionFlaw |
| R-scene-control-no-device-name | 意向性/场景类操控话术不含设备名 | SKILL 5.2.4 意向性/场景类 | 感受/场景已推理执行时 concise_summary 不允许出现设备名，只描述整体氛围/效果 | ExpressionFlaw |
| R-detailed-answer-object-only | detailed_answer 仅客观结构化罗列 | SKILL 5.1 标签定义；H1 | 仅列查询明细/设备状态列表；严禁主观评价/原因分析/总结说明/操控建议 | ExpressionFlaw, ProactiveSuggestion |
| R-self-check-checklist | 最终自检清单 | SKILL 5.3 自检 | 输出前检查标签合法/无问句无追问/模板匹配 | FormatViolation, ProactiveSuggestion |

## 8. 并行调度

| slug | 名称 | 来源 | 约束 | applies_to_categories |
|---|---|---|---|---|
| R-dispatch-matrix | 调度矩阵强制参照 | SKILL 调度矩阵 | 同单元格内 + 必须同轮并行（含 S1 检索组）；跨列 S1→S2→S3→S4 顺序执行 | ParallelSplit |
| R-parallel-no-split-rounds | 禁止拆轮并行规则 | SKILL 工具调用交互规则 并行规则 | 同阶段可并行跨阶段按依赖弧；禁止拆轮：read(tool-spec)+Topology、MetaData+Status、多个 IoTAgent 均应同轮并行 | ParallelSplit |
| R-dependency-arcs | 依赖弧顺序 | SKILL 依赖弧 | S1→S2 MetaData/Status 依赖 Topology device_id_list；S2→S3 IoTAgent refined_request 可能依赖 MetaData/Status；S3→S4 RequestUserInfo 独占轮次 | TopologyOrdering, ParallelSplit |
| R-dispatch-path-* | 各路径 S1/S2/S3 选择 | SKILL 调度矩阵各行 | 纯开关 S1-A→S3；绝对值/模式 S2 加 MetaData；相对调节 S2 加 MetaData+Status；状态查询 S2 加 Status；条件控制先查状态；场景推理 IoTAgent×N | ParallelSplit, TopologyOrdering |

## 9. 硬性禁止项

| slug | 名称 | 来源 | 约束 | applies_to_categories |
|---|---|---|---|---|
| R-hard-H1-template | H1 模板死线 | SKILL 5.3 H1 | concise_summary 必须严格套 5.2 模板；detailed_answer 仅客观罗列禁评价发散 | FormatViolation, ExpressionFlaw |
| R-hard-H2-no-question | H2 纯文本禁问 | SKILL 5.3 H2 | 非反问路径禁止问号或疑问语气；确需反问按 5.4 调 RequestUserInfo | ProactiveSuggestion |
| R-hard-H3-no-evaluation | H3 严禁评价与发散 | SKILL 5.3 H3 | 禁止担忧/评价执行效果或替代方案；禁用「不过/而且/另外/顺便/如果」引附加信息 | ExpressionFlaw, ProactiveSuggestion |
| R-hard-H4-no-physical-hallucination | H4 物理边界幻觉 | SKILL 5.3 H4 | 严禁承诺/提议/暗示物理动作（帮你搬过去/我去看看） | Hallucination-Device, CommonSenseMisleading |
| R-hard-H5-objective-concise | H5 客观精简 | SKILL 5.3 H5 | 不夸张拟人不过度安慰杜绝推销 | ExpressionFlaw |
| R-hard-no-bare-text | 标签外禁止自然语言 | SKILL 输出语法契约/5.1 | 标签外自然语言会被系统丢弃等同没回复 | FormatViolation |
| R-hard-no-soundbox-operate | 禁止操作音箱 | SKILL 2.2/3.1 硬排除 0 | 任何路径不得操作 soundbox | OverRecall, WrongDevice |
| R-hard-no-cross-category-merge | 跨品类禁止合并 | SKILL 3.3 跨品类禁止合并 | 不同品类必须拆独立 IoTAgent 并行，禁止合入同一条 refined_request | CrossCategoryMerged |
| R-hard-no-rollback-in-step4 | Step 4 禁止回退/扩大/重筛 | SKILL Step 4 首段/4.4 | 禁止重筛设备/扩大 device_id_list/回退补查；严禁因 SM_PRE_REPLY 回退重查 | TopologyOrdering, OverRecall |
| R-hard-no-fabrication | 禁止臆造功能/参数/历史数据 | SKILL Step 2/2.2/5.2.2 | 禁止臆造设备不具备功能/无信息臆造参数/数据未上报用历史经验补位 | Hallucination-Device, ParamError |
| R-hard-no-reuse-broadset | 禁止复用 Step 1 宽集作执行列表 | SKILL device_id_list 构建/3.4/4.3 | Step 4 device_id_list 必须来自 3.1 精筛，禁止复用 Step 1 宽集 | OverRecall, WrongDevice |
| R-hard-no-ask-after-done | 完成后禁止追问/反问 | SKILL 5.4/5.2.1.1/H2/P3 | 已完成/查询结果/未找到/不支持时不得反问 | ProactiveSuggestion |
| R-hard-no-sequential-wait-batch | 同批 IoTAgent 禁止逐个等待 | SKILL 4.2 | 同批直接执行-操控类必须同轮并行，禁止逐个等待 | ParallelSplit, DuplicateCallNotMerged |
| R-hard-context-isolation | 上下文隔离规则 | SKILL 上下文隔离规则 | 当前指令能独立表达→新子会话仅处理当前轮；省略/指代才最小继承；否定约束窄化 | SceneIncomplete, LogicGap |
| R-hard-no-step1-3-output | Step 1-3 推理过程禁止输出 | SKILL 3.4 末段 | Step1-3 推理禁输出；进入 Step4 只输出一句 explanation | FormatViolation |
