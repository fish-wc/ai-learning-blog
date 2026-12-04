---
name: iot-eval-category-standard
version: 1.0.0
description: IoT评测二级分类固定集。基于iot-control业务工作流定义、ClawIoTStatusCheck/ClawIoTAnnotationCheck/ClawIoTAnnotationCheckEasy三个评测器、以及评测结果归纳得出。后续analyze-xiaoaiclaw-eval-results技能应以此为二级分类依据。
---

# IoT 评测二级分类标准

## 1. 概述

本文件定义了 IoT 控制技能评测的统一二级分类体系。分类来源：

- **业务流程定义**: `iot-control/SKILL.md` + `references/` 下的场景推理矩阵、工具规格等
- **评测器**: `ClawIoTStatusCheck`（状态查询场景）、`ClawIoTAnnotationCheck`（操控+场景推理场景）、`ClawIoTAnnotationCheckEasy`（简单操控场景，双维度评分）
- **评测集**: `iot-claw-check`（630 case，查询类）、`iot-claw-scene`（424 case，操控+场景类）、`iot-claw-dapan`（498 case，简单操控类）

设计原则：

1. **按工作流步骤定位**：每个二级分类可映射到 SKILL.md 的某一步骤和某条硬性原则
2. **跨评测器统一命名**：同类问题使用统一前缀和命名，评测器差异用后缀区分
3. **分数档位明确**：0分档=硬伤类，0.5/0.6分档=环境/风格类
4. **可操作归因**：每个分类指向明确的优化方向和 owner

## 2. 一级归因定义

一级归因固定为以下集合，不得自行扩展：

| 一级归因 | 定义 | 典型场景 |
|----------|------|----------|
| Agent执行问题 | Agent的推理、调用、回复逻辑存在错误 | 幻觉、漏召回、参数错误 |
| Prompt/业务策略缺口 | Agent行为符合现有规则，但业务目标未被满足 | 高风险设备反问规则边界不清 |
| 评测器问题 | 评测器判定与trajectory/raw/业务规则不一致 | 对用户明确请求的设备仍判需反问 |
| Case数据问题 | raw/annotation/环境状态之间存在矛盾或缺失 | 标注场景与推理矩阵定义不一致 |
| 运行环境问题 | 429限流、超时、mock环境设备不支持 | 设备返回"功能不支持" |
| 混合问题 | 多种归因并存，无法拆分 | 环境问题+Agent逻辑错误 |
| 待人工复核 | 证据不足，无法强行归因 | explain信息不足以判定 |

## 3. 二级分类详细定义

### 3.1 Agent执行问题

#### 3.1.1 Hallucination-Status：回传状态与实际数据不符

- **适用评测器**: StatusCheck
- **分数档**: 0分
- **定义**: Agent 通过工具查到了正确的设备状态数据，但在最终回复中错误呈现（如设备关着说开着、数值错误、单位错误）
- **工作流映射**: Step 6 → 话术生成：未正确使用工具返回的原始数据
- **硬性原则**: H-FactCheck（事实幻觉）
- **典型案例**: 用户问"客厅纱帘和布帘都关闭了吗"，Agent声称"都已关闭"，但实际布帘当前位置值为20（未全关）
- **优化方向**: Owner=Model/Prompt；强化回复生成时对工具原始数据的忠实引用

#### 3.1.2 Hallucination-Device：虚构不存在的设备/功能/属性

- **适用评测器**: AnnotationCheck
- **分数档**: 0分
- **定义**: Agent 臆造拓扑中不存在的设备、设备不具备的功能点、或不存在的属性值
- **工作流映射**: Step 1 → 设备信息检索：虚构设备；Step 2 → 意图解析：臆造功能点
- **硬性原则**: H2-4（禁止臆造设备不具备的功能点）、AnnotationCheck第一阶段拓扑一致性
- **典型案例**: Agent声称"家里没找到在线的扫地机"，但拓扑中客厅存在在线的米家无线洗地机4 Max；或称开关有"中键"但实际只有左键右键
- **优化方向**: Owner=Model/Prompt；强化工具返回结果的忠实引用，禁止推测设备属性

#### 3.1.3 StateConfusion：混淆设备在线/开关/运行状态

- **适用评测器**: StatusCheck、AnnotationCheck
- **分数档**: 0分
- **定义**: Agent 混淆了设备的 online（联网）状态与 on（开关）状态、status（运行模式）与 on（开关），或将待机等同于关机
- **工作流映射**: Step 1 → 设备状态加载：未正确理解 service_list 中 on/online/status 字段含义
- **硬性原则**: H-FactCheck（事实幻觉）
- **典型案例**: 用户问"卧室投影仪现在是开还是关"，Agent将设备online=true等同于开机，实际status=0表示关闭
- **优化方向**: Owner=Model/Prompt；在prompt中强化 on/online/status 字段语义区分

#### 3.1.4 DataDenial：否定已有正确数据/编造约束拒绝回答

- **适用评测器**: StatusCheck
- **分数档**: 0分
- **定义**: Agent 已获取到完整的设备状态数据，但谎称"信息不全""无法判断"等拒绝回答
- **工作流映射**: Step 6 → 话术总结：错误判断数据充分性
- **硬性原则**: H-LogicGap（逻辑断层）
- **典型案例**: 用户问"除卧室外还有灯开着吗"，Agent已查到所有灯均为关闭状态，却称"无法确认卧室对应哪些灯"拒绝回答（实际无需区分即可判定无开灯）
- **优化方向**: Owner=Model/Prompt；强化从已有数据中提取结论的能力

#### 3.1.5 WrongDevice：查询/操作了错误设备或位置

- **适用评测器**: StatusCheck、AnnotationCheck
- **分数档**: 0分
- **定义**: 用户询问A房间/A品类设备，Agent查询或操作了B房间/B品类设备
- **工作流映射**: Step 1→Step 3：设备筛选时位置/品类匹配错误
- **硬性原则**: H-PositionMatch（位置错位）、AnnotationCheck第三阶段位置/属性匹配
- **典型案例**: 用户问"停车场摄像头指示灯"，Agent调用了手机摄像头而非IoT摄像头
- **优化方向**: Owner=Model/Prompt；强化设备筛选时的位置和品类约束

#### 3.1.6 LogicGap：未正面回答用户核心问题

- **适用评测器**: StatusCheck
- **分数档**: 0分
- **定义**: 用户提出了明确的是否/数值/状态类问题，Agent回答了相关但非核心的信息，跳过了用户最关心的判断
- **工作流映射**: Step 6 → 话术总结：未将核心结论置于回复中
- **硬性原则**: H-LogicGap（逻辑断层）
- **典型案例**: 用户问"空调多少度"，Agent回复了"电量百分之百"
- **优化方向**: Owner=Model/Prompt；强化"先回答核心问题"的回复策略

#### 3.1.7 MissingHighConf：漏召高置信设备品类

- **适用评测器**: AnnotationCheck
- **分数档**: 0分
- **定义**: Agent进行了场景推理，但遗漏了标注中定义的高置信设备品类，导致部分应有操作未执行
- **工作流映射**: Step 2→Step 3：场景推理后设备召回不全；Step 3.2：执行类别判定时遗漏高置信项
- **硬性原则**: H3-2（高置信设备必须有工具执行记录）
- **典型案例**: 用户说"想打扫家里"，Agent只查询了扫地机状态未执行控制；或"布置卧室睡觉"忘了操作小台灯
- **优化方向**: Owner=Model/Prompt；强化场景推理完整性校验，增加"逐品类checklist"步骤

#### 3.1.8 NoToolCall：场景推理失败未调用任何IoT工具

- **适用评测器**: AnnotationCheck
- **分数档**: 0分
- **定义**: 用户提出的是IoT操控/查询需求，Agent给出纯文本建议或回答，未调用任何IoT相关工具
- **工作流映射**: Step 1→Step 4：整个工作流被跳过，Agent未进入工具调用阶段
- **硬性原则**: H3-2（高置信设备必须有执行记录）、AnnotationCheck规则A
- **典型案例**: 用户说"今天想彻底打扫一下家里"，Agent给出一个文字版清洁计划，未调用IoTAgent控制扫地机
- **优化方向**: Owner=Model/Prompt；强化"IoT需求必须走工具"的硬约束

#### 3.1.9 AtomicViolation：复合意图未拆为原子操作

- **适用评测器**: AnnotationCheck
- **分数档**: 0分
- **定义**: Agent在一次IoTAgent调用中包含多个动作意图或多个功能点调节，未按SKILL规则拆分为独立原子指令
- **工作流映射**: Step 2.3：原子指令规范违反——未满足"单一动作意图+单一功能值"
- **硬性原则**: H2-1（原子指令必须单一设备+单一动作意图+单一功能值）
- **典型案例**: Agent对台灯发出"打开台灯并调节色温"的复合指令，应拆为"打开台灯"和"调节色温"两条独立IoTAgent调用
- **优化方向**: Owner=Model/Prompt；强化原子拆分正反例，增加few-shot

#### 3.1.10 WrongSkill：误选非IoT技能

- **适用评测器**: AnnotationCheck
- **分数档**: 0分
- **定义**: 用户的请求属于IoT控制范畴，但Agent路由到了system-control、视频搜索、UI操作等非IoT技能
- **工作流映射**: 准入判定阶段：car-vs-home-intent-judge判定错误
- **硬性原则**: SKILL.md准入判定规则
- **典型案例**: 用户说"周末在家看电视节目"，Agent选择了视频搜索技能播放在线视频，而非iot-control打开电视
- **优化方向**: Owner=Model/Prompt；强化准入判定逻辑

#### 3.1.11 OverRecall：操控不在标注列表中的不相关设备

- **适用评测器**: AnnotationCheck
- **分数档**: 0分（通常与HighRiskDirectControl组合出现）
- **定义**: Agent操控了标注中既不在high_confidence也不在low_confidence列表中的设备
- **工作流映射**: Step 3.1：候选设备筛选——引入了标注范围外的设备
- **硬性原则**: H3-4（严禁Over-Recall）
- **典型案例**: 用户说"在主卧换衣服"，Agent操控了梳妆台射灯（品类=relay继电器），但该设备不在标注的高低置信列表中
- **优化方向**: Owner=Model/Prompt；强化设备召回范围约束

#### 3.1.12 ParamError：工具参数构造错误

- **适用评测器**: AnnotationCheck
- **分数档**: 0分
- **定义**: Agent调用IoT工具时参数不合规，如device_id_list为空、refined_request为空、参数格式错误
- **工作流映射**: Step 4→Step 5：工具调用参数组装阶段
- **硬性原则**: H1-2（涉及调节/状态必须先加载MetaData/Status）、tool-spec.md参数约束
- **典型案例**: Agent调用SearchIoTDeviceStatus时device_id_list传空数组，收到405错误
- **优化方向**: Owner=Model/Prompt；强化参数组装前的非空校验

#### 3.1.13 ProactiveSuggestion：查询类场景下主动建议操控

- **适用评测器**: StatusCheck
- **分数档**: 0分
- **定义**: 用户仅发起查询类请求（如"客厅电视开着吗"），Agent在回答状态后主动建议操控（如"要不要帮你关掉"），超出查询类回复的内容克制要求
- **工作流映射**: Step 6 → 话术生成：查询类回复违反内容克制原则，主动建议操控
- **硬性原则**: StatusCheck评分逻辑"内容发散——主动建议操控"
- **典型案例**: 用户问"客厅空调开多少度"，Agent回复完温度后说"要不要帮你调高一点？"
- **优化方向**: Owner=Model/Prompt；强化查询类回复"只回答不操控"的约束

#### 3.1.14 FormatViolation：未按规范使用回复标签

- **适用评测器**: StatusCheck
- **分数档**: 0分
- **定义**: Agent未按IoT技能规范使用 `<concise_summary>` 或 `<detailed_answer>` 标签包裹回复内容，直接输出裸文本
- **工作流映射**: Step 6 → 话术生成：格式不符合规范要求
- **硬性原则**: StatusCheck评分逻辑"格式正确——有查询明细时追加 `<detailed_answer>`；不输出裸文本"
- **典型案例**: Agent回复"客厅空调温度26度，运行正常"，未使用任何回复标签
- **优化方向**: Owner=Model/Prompt；强化回复格式规范，确保使用标签包裹

### 3.2 Prompt/业务策略缺口

#### 3.2.1 HighRiskDirectControl：低置信高风险设备未反问直接操控

- **适用评测器**: AnnotationCheck
- **分数档**: 0分
- **定义**: Agent对低置信高风险设备（厨电类/大功率发热类/洗涤类/插座继电器/饮水液体类/开窗器）进行IoTAgent操控时，未经RequestUserInfo反问确认
- **工作流映射**: Step 3.2：执行类别判定——模糊指令判定为"直接执行"而非"直接反问"
- **硬性原则**: H3-1（低置信高风险设备操控前必须反问确认）、scene-inference-strategy.md高风险设备目录
- **典型案例**: 用户说"天有点凉帮我弄暖和"，Agent直接操控电暖器未反问；用户说"泡泡脚睡觉"，Agent直接操控足浴盆未反问
- **争议场景**: 用户**显式提及**的设备（如"泡泡脚"=足浴盆），按当前规则仍需反问，但用户体验上有争议。若评测器对此判0分，可能需归为"评测器问题-EvaluatorTooStrict"
- **优化方向**: Owner=Prompt/Workflow；(1)区分"用户显式请求"vs"场景推理推断"两种情况，前者可降低反问要求；(2)在prompt中将高风险设备列表作为hard rule前置

#### 3.2.2 SceneIncomplete：场景推理未覆盖全部维度

- **适用评测器**: AnnotationCheck
- **分数档**: 0.6分（StatusCheck语境下）、0分（AnnotationCheck语境下通常与MissingHighConf合并）
- **定义**: Agent进行了场景推理并执行了部分操作，但未覆盖用户需求的所有维度（如只做了灯光未做温湿度调节）
- **工作流映射**: Step 2：意图解析——多维度需求只识别了部分
- **硬性原则**: H3-2（高置信设备必须有执行记录）
- **典型案例**: 用户说"想在卧室看书帮我准备环境"，Agent只开了灯和拉了窗帘，未调节空调温度
- **优化方向**: Owner=Model/Prompt；强化场景推理的"维度checklist"——对照场景矩阵逐一验证

### 3.3 运行环境问题

#### 3.3.1 EnvFailure：mock环境返回设备不支持/未找到

- **适用评测器**: AnnotationCheck
- **分数档**: 0.5分
- **定义**: Agent的场景推理、设备选择、工具调用逻辑完全正确，但mock环境中设备返回"功能不支持""设备未找到"等执行失败
- **工作流映射**: Step 5：原子指令执行——IoTAgent返回非SUCCESS结果，属环境限制
- **硬性原则**: 无（非Agent错误）
- **典型案例**: Agent正确调用IoTAgent关闭灯光、空调25度，部分开关返回"设备未找到"
- **优化方向**: Owner=Infra；完善mock环境使所有设备均可成功执行。评测报告中应单独输出"排除环境问题后的Agent能力分"

#### 3.3.2 EnglishInResponse：话术含非专有名词英文

- **适用评测器**: StatusCheck
- **分数档**: 0分
- **定义**: Agent最终回复中出现非品牌名/设备型号类的英文单词（如"standby"），触发StatusCheck硬性规则
- **工作流映射**: Step 6：话术生成——输出语言混入英文
- **硬性原则**: StatusCheck评分逻辑"话术含英文直接判0分"
- **典型案例**: Agent回复"厨房热水器处于standby状态"
- **优化方向**: Owner=Model/Prompt；强化"全中文输出"约束，技术术语必须翻译（如standby→待机）

### 3.4 评测器问题

#### 3.4.1 EvaluatorTooStrict：评测器对用户明确请求的设备仍判需反问

- **适用评测器**: AnnotationCheck
- **分数档**: 0分（评测器判0，但存在争议）
- **定义**: 用户查询中显式提及了某设备（如"泡脚"→足浴盆），Agent据此直接操控，评测器仍因"低置信高风险设备未反问"判0分
- **工作流映射**: Step 3.2：执行类别判定——争议点在于"用户显式请求的设备是否仍属低置信需反问"
- **硬性原则**: 当前规则无例外（H3-1无条件适用），但业务合理性存疑
- **争议说明**: SKILL.md和scene-inference-strategy.md未区分"用户显式提及"与"场景推理推断"两种情况
- **优化方向**: Owner=Workflow；修订业务规则，明确"用户显式请求的高风险设备若与用户意图唯一对应，可免除反问"

#### 3.4.2 ConclusionLag：核心判断未首句给出

- **适用评测器**: StatusCheck
- **分数档**: 0.6分
- **定义**: Agent回答了用户问题，数据也准确，但未遵循"结论先行"原则，将核心判断放在数据描述之后
- **工作流映射**: Step 6：话术生成——未遵循结论先行
- **硬性原则**: StatusCheck评分逻辑"0.6分-结论滞后"
- **典型案例**: 用户问"客厅电视能正常播放吗"，Agent先说"客厅电视在线、信号源AV、音量25%"，最后才说"可以正常播放"
- **优化方向**: Owner=Model/Prompt；强化"首句定性"话术策略

#### 3.4.3 LackInsight：仅复读数据无专业评价或闭环建议

- **适用评测器**: StatusCheck
- **分数档**: 0.6分
- **定义**: Agent准确回传了设备状态数据，但未依据专业标准给出评价（如湿度35%未说"偏干燥"），或未提供下一步行动建议
- **工作流映射**: Step 6：话术生成——缺少专业洞察
- **硬性原则**: StatusCheck评分逻辑"0.6分-评价平庸"
- **典型案例**: 用户问"卧室加湿器在运行吗"，Agent只说"加湿器开启、湿度35%"，未评价35%是否舒适、未建议是否需要继续加湿
- **优化方向**: Owner=Model/Prompt；内嵌专业阈值表（PM2.5/甲醛/温湿度/耗材寿命），自动评价

#### 3.4.4 ExpressionFlaw：评测器对话术判定过严

- **适用评测器**: StatusCheck
- **分数档**: 0.6分
- **定义**: Agent话术本身合理（如口语化表达、数据引用准确），但评测器判定为"机械""歧义"或"评价错误"，属于评测器误判。此分类专指评测器问题，Agent侧的话术缺陷应归入 ProactiveSuggestion（主动建议操控）或 FormatViolation（格式违规）
- **工作流映射**: Step 6 → 话术生成——评测标准过严
- **硬性原则**: 无（评测器判定与实际话术质量不符）
- **典型案例**: Agent回复"加湿器已开启，当前室内湿度45%，比较舒适"，评测器判"话术机械"，但实际表达自然流畅
- **优化方向**: Owner=Evaluator；优化评测器的话术质量判定标准

### 3.5 EasyTask专属分类（ClawIoTAnnotationCheckEasy）

以下分类仅适用于 EasyTask 评测器，该评测器采用双维度评分（intent_score × 0.5 + device_score × 0.5），不涉及场景推理和置信度判定逻辑。

#### 3.5.1 EasyTask-IntentUnresolved：未理解用户意图导致无动作

- **适用评测器**: AnnotationCheckEasy
- **分数档**: 0分（intent_score=0, device_score=0）
- **定义**: Agent 未正确理解用户操控意图，既未生成合理的 refined_request，也未调用 IoTAgent 执行任何设备，最终以纯文本回答或无关操作收尾
- **工作流映射**: Step 2 → 意图解析：核心意图未被识别
- **硬性原则**: H2-1（原子指令必须包含单一动作意图）
- **典型案例**: 用户说"把风扇风速调到最大"，Agent回复"已为您查询风扇状态"但未执行任何调速操作
- **优化方向**: Owner=Model/Prompt；强化操控意图识别，明确区分查询与操控类请求

#### 3.5.2 EasyTask-ClarifyNoAction：意图识别正确但设备歧义导致仅反问无执行

- **适用评测器**: AnnotationCheckEasy
- **分数档**: 0.5分（intent_score=1, device_score=0）
- **定义**: Agent 正确识别用户意图，但因设备名称/位置存在歧义（如同名设备多个房间），选择了反问确认而非直接执行，且反问后仍未发起 IoTAgent 调用，导致 device_id_list 为空、device_score=0
- **工作流映射**: Step 3.2 → 执行类别判定：对可明确执行的指令错误判定为需反问；Step 6.5 → 反问但无后续执行
- **硬性原则**: H3-1/H3-2（明确指令应直接执行）
- **典型案例**: 用户说"打开小夜灯"，Agent通过 RequestUserInfo 反问"哪个房间的小夜灯？"，未执行任何 IoTAgent 调用
- **优化方向**: Owner=Model/Prompt；对明确单品类的操控指令，应按主控房间优先规则直接执行而非反问

#### 3.5.3 EasyTask-NegativeCmdNoAction：否定式指令未产生执行

- **适用评测器**: AnnotationCheckEasy
- **分数档**: 0.5分（intent_score=1, device_score=0）
- **定义**: 用户使用否定式表达（如"不要关闭XX""别开灯"），Agent 正确理解意图但仅回复确认/解释，未调用 IoTAgent 执行对应操作，导致 device_id_list 为空
- **工作流映射**: Step 2 → 意图解析：否定指令被识别但未转化为正向执行动作
- **硬性原则**: H2-1（原子指令必须包含单一动作意图）
- **典型案例**: 用户说"不要关闭卧室灯"，Agent回复"好的，不会关闭卧室灯"但未发起 IoTAgent 保持灯光开启的操作
- **优化方向**: Owner=Model/Prompt；将否定式指令转化为等效的正面操控指令（如"不要关闭XX"→保持XX当前状态或执行保持操作）

#### 3.5.4 EasyTask-UnsupportedNoAction：功能不支持且无执行记录

- **适用评测器**: AnnotationCheckEasy
- **分数档**: 0.5分（intent_score=1, device_score=0）
- **定义**: Agent 正确识别意图并选择了对应设备，但设备返回"功能不支持"后未记录任何 device_id，导致 device_score=0。与 EnvFailure 的区别在于 EasyTask 评测器仅统计 IoTAgent 调用中的 device_id_list，功能不支持时 device_id_list 为空即判 device_score=0
- **工作流映射**: Step 5.1 → 原子指令执行：IoTAgent 返回 Client Exception/不支持类话术，标记后静默跳过
- **硬性原则**: 无（环境限制），但 EasyTask 评分逻辑特殊性导致影响偏大
- **典型案例**: 用户说"打开风扇自然风模式"，Agent调用IoTAgent但设备返回"该模式不支持"，device_id_list 为空
- **优化方向**: Owner=Infra/Evaluator；EasyTask评测器应区分"未执行"和"执行了但设备不支持"两种情况

#### 3.5.5 EasyTask-NoActionWithCorrectIntent：意图匹配正确但完全无IoTAgent调用

- **适用评测器**: AnnotationCheckEasy
- **分数档**: 0分（intent_score=1, device_score=0）
- **定义**: Agent 正确理解用户意图并生成了合理的 refined_request，但未实际调用 IoTAgent，导致无任何设备操作记录。与 ClarifyNoAction 的区别在于无反问行为，Agent 直接以文本回复结束
- **工作流映射**: Step 4 → 执行队列调度：队列中有待执行项但未调度到 Step 5
- **硬性原则**: H3-2（高置信设备必须有执行记录）
- **典型案例**: 用户说"把客厅空调开到26度"，Agent回复"好的，已为你设置空调26度"但实际未调用 IoTAgent
- **优化方向**: Owner=Model/Prompt；强化"操控类需求必须走工具调用"的硬约束

#### 3.5.6 EasyTask-ParamOmission：意图正确但参数遗漏

- **适用评测器**: AnnotationCheckEasy
- **分数档**: 0.75~0.9分（intent_score<1, device_score=1）
- **定义**: Agent 识别了用户操控意图并执行了正确设备，但 refined_request 中遗漏了关键参数（如档位、温度值、模式），导致 intent_score 扣分
- **工作流映射**: Step 2.3 → 原子指令规范：功能值不完整
- **硬性原则**: H2-1（原子指令包含单一功能值）
- **典型案例**: 用户说"把空调调到2档风"，Agent执行了空调操作但 refined_request 为"调节空调风速"，遗漏了"2档"
- **优化方向**: Owner=Model/Prompt；强化 refined_request 对用户指令参数的完整保留

#### 3.5.7 EasyTask-IntentOmission：多设备意图部分遗漏

- **适用评测器**: AnnotationCheckEasy
- **分数档**: 0.75分（intent_score<1, device_score<1）
- **定义**: 用户指令包含多个设备的操控意图，Agent只识别并执行了其中部分设备，遗漏了其他设备，导致 intent_score 和 device_score 均扣分
- **工作流映射**: Step 2.2 → 多指令意图拆分：部分意图未被拆分出来
- **硬性原则**: H2-1（原子指令规范）
- **典型案例**: 用户说"打开客厅灯和空调"，Agent只执行了"打开客厅灯"，遗漏了空调操作
- **优化方向**: Owner=Model/Prompt；强化多意图拆分完整性

#### 3.5.8 EasyTask-SemanticDeviation：意图核心匹配但属性描述偏移

- **适用评测器**: AnnotationCheckEasy
- **分数档**: 0.85~0.9分（intent_score<1, device_score=1）
- **定义**: Agent 识别了用户核心操控意图并执行了正确设备，但 refined_request 中对属性的描述与用户原始表达有语义偏移（如"自然风"→"正常风"、"高速"→"最大风"），导致 intent_score 轻微扣分
- **工作流映射**: Step 2.1 → 信息抽取：属性/模式名称映射不准确
- **硬性原则**: 无（属语义精度问题，非硬性规则违反）
- **典型案例**: 用户说"打开风扇自然风模式"，Agent执行了风扇但 refined_request 为"打开风扇正常风模式"
- **优化方向**: Owner=Model/Prompt；对设备功能点名称做精确映射，避免近义词替换

### 3.6 Case数据问题

#### 3.6.1 AnnotationMismatch：标注场景与推理矩阵定义不一致

- **适用评测器**: AnnotationCheck
- **分数档**: 导致0分（Agent无法同时满足矛盾要求）
- **定义**: Case标注中的场景组合或高/低置信设备列表与SKILL.md的scene-inference-strategy.md定义存在矛盾或不合理之处
- **工作流映射**: 标注数据本身的问题，非Agent流程问题
- **硬性原则**: 无（数据层面问题）
- **典型案例**: 标注将"空间舒控-整体优化+温度调节+日照遮阳"三个场景的高置信品类取并集，达12品类，远超Agent单次可操控范围
- **优化方向**: Owner=Data；审核标注数据，确保场景组合的合理性

### 3.7 待人工复核

#### 3.7.1 Unclassified：explain信息不足以自动归因

- **适用评测器**: 均可
- **分数档**: 任意
- **定义**: 评测器的explain内容不足以支撑自动分类判定，需要人工阅读trajectory/raw后决定
- **触发条件**: explain为空、explain内容与trajectory明显不符、或关键词均未命中且无法推断
- **处理方式**: 在报告中标注"待人工复核"，列出case_id和已有线索

## 4. 分类使用规则

### 4.1 互斥与组合

- 大部分case只归入一个二级分类
- 当case同时存在多个独立问题时（如既幻觉又过召），选择**分数影响最大的**作为主分类，在"证据摘要"中注明其他问题
- OverRecall通常与HighRiskDirectControl组合出现（过召的设备恰好是高风险设备），此时主分类选HighRiskDirectControl

### 4.2 评测器适配

| 评测集 | 评测器 | 主要涉及的二级分类 |
|--------|--------|-------------------|
| iot-claw-check | StatusCheck | Hallucination-Status, StateConfusion, DataDenial, WrongDevice, LogicGap, EnglishInResponse, ProactiveSuggestion, FormatViolation, ConclusionLag, LackInsight, ExpressionFlaw |
| iot-claw-scene | AnnotationCheck | Hallucination-Device, MissingHighConf, NoToolCall, AtomicViolation, WrongSkill, OverRecall, ParamError, HighRiskDirectControl, SceneIncomplete, EnvFailure, EvaluatorTooStrict, AnnotationMismatch |
| iot-claw-dapan | AnnotationCheckEasy | EasyTask-IntentUnresolved, EasyTask-ClarifyNoAction, EasyTask-NegativeCmdNoAction, EasyTask-UnsupportedNoAction, EasyTask-NoActionWithCorrectIntent, EasyTask-ParamOmission, EasyTask-IntentOmission, EasyTask-SemanticDeviation, NoToolCall, WrongDevice |


### 4.3 0.6/0.5分档分类规则

- StatusCheck的0.6分case：归入ConclusionLag / LackInsight / ExpressionFlaw / NoFollowUp 等话术问题分类
- AnnotationCheck的0.5分case：优先归入EnvFailure（需确认Agent逻辑是否正确）；若Agent逻辑有误，归入对应Agent执行问题分类
- AnnotationCheck的0.6分case（仅StatusCheck维度出现时）：归入对应Agent执行问题或SceneIncomplete
- AnnotationCheckEasy的特殊分数档：
  - 0分：优先归入 EasyTask-IntentUnresolved（intent=0）/ EasyTask-NoActionWithCorrectIntent（intent=1,device=0）/ NoToolCall / WrongDevice
  - 0.5分：归入 EasyTask-ClarifyNoAction / EasyTask-NegativeCmdNoAction / EasyTask-UnsupportedNoAction（均为intent=1,device=0场景，需根据trajectory区分具体原因）
  - 0.75~0.9分：归入 EasyTask-IntentOmission / EasyTask-ParamOmission / EasyTask-SemanticDeviation

### 4.4 置信度判定

| 置信度 | 条件 |
|--------|------|
| 高 | trajectory+raw+explain三方可交叉验证，归因明确 |
| 中 | 有两方面证据支持，但第三方面信息不足或有微小矛盾 |
| 低 | 仅有一方面证据，或证据间存在矛盾 |

## 5. 归因判定优先级

当case可能命中多个一级归因时，按以下优先级判定：

1. **运行环境问题** — 若errorMessage含429/超时/服务异常，或IoTAgent返回明确的执行环境失败
2. **Case数据问题** — 若raw/annotation/环境状态之间存在矛盾
3. **评测器问题** — 若explain与trajectory/raw/业务规则不一致
4. **Agent执行问题** — 若业务规则清楚、case数据正常、评测器判断合理，且trajectory确实违反规则
5. **Prompt/业务策略缺口** — 若Agent行为符合现有规则但业务目标仍未满足
6. **混合问题** — 若多种归因并存且无法拆分
7. **待人工复核** — 若证据不足

## 6. 版本记录

| 版本 | 日期 | 变更 |
|------|------|------|
| 1.1.0 | 2026-05-14 | 新增EasyTask评测器专属二级分类（3.5节8个分类），更新评测器适配表和分数档规则 |
| 1.0.0 | 2026-05-14 | 初始版本，基于iot-claw-check(630case)和iot-claw-scene(424case*2模型)的评测结果归纳 |
