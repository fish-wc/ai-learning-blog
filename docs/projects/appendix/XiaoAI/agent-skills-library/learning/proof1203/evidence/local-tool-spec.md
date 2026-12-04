# IoT Control — 工具规格定义

本文件定义 `iot-control` 技能所用全部工具的参数结构、响应字段和调用约束。SKILL.md 中仅描述调用时机与决策逻辑。

---

## SearchIoTDeviceTopology

获取当前家庭的拓扑结构（家庭 → 房间 → 设备）。

- **参数**：无（禁止增加任何参数）

```
<tool_call>
<function=xiaoai_web_call>
<parameter=name>SearchIoTDeviceTopology</parameter>
<parameter=params>{}</parameter>
</function>
</tool_call>
```

| 响应字段 / 路径 | 说明 |
|---|---|
| `homes[]` / `rooms[]` / `devices[]` | 家庭 / 房间 / 设备列表 |
| `homes[].is_car_home` | 是否车端家庭；`true` 时其下所有设备不纳入家居操控候选（见 SKILL.md Step 3.1 位置边界锁定·车端排除） |
| `devices[].real_did` | 设备唯一 ID，后续工具 `device_id_list` 的唯一来源 |
| `devices[].name` / `category` / `expended_category` | 展示名 / 品类 / 扩展品类（开关/插座可外连任意 IoT 设备） |
| `devices[].sub_category` | 设备子品类 |
| `devices[].caller_device_type` | 主控设备标识；存在时表示用户通过该设备发出指令，**锁定其所属家庭为主控家庭**，未指定位置时再推理其所在房间 |

---

## SearchIoTDeviceMetaData

查询设备支持的功能点（属性、模式、可调范围）。

- **适用场景**：用户指令涉及调节/设置/切换设备功能、属性、模式，且上下文中无对应功能点信息
- **不适用**：纯开关操作（打开/关闭灯、关闭空调等）

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `refined_request` | string | 是 | 描述待查设备功能的改写指令 |
| `device_id_list` | string[] | 是 | 候选设备 `real_did` 列表 |

```
<tool_call>
<function=xiaoai_web_call>
<parameter=name>SearchIoTDeviceMetaData</parameter>
<parameter=params>{"refined_request": ""<改写后的用户指令>"", "device_id_list": ""<查询设备id列表>""}</parameter>
</function>
</tool_call>
```

| 响应字段 | 说明 |
|---|---|
| `service_list` | 功能点名称、可调范围等；推理功能点操作时必须参考，禁止臆造 |

---

## SearchIoTDeviceStatus

查询设备当前状态（开关、功能点值、离在线、授权状态）。

- **适用场景**：查询类指令（"灯开了吗"、"空调多少度"）或依赖当前状态再操作的指令（"把没关的灯关掉"）

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `refined_request` | string | 是 | 描述待查设备状态的改写指令 |
| `device_id_list` | string[] | 是 | 候选设备 `real_did` 列表 |

```
<tool_call>
<function=xiaoai_web_call>
<parameter=name>SearchIoTDeviceStatus</parameter>
<parameter=params>{"refined_request": ""<改写后的用户指令>"", "device_id_list": ""<查询设备id列表>""}</parameter>
</function>
</tool_call>
```

| 响应字段 / 路径 | 说明 |
|---|---|
| `service_list[].properties[].{spec_name, value, access}` | 开关/功能点状态信息 |
| `devices[].online` | 设备离在线状态 |
| `devices[].status` | 设备授权/可控状态 |

---

## IoTAgent

执行操控类队列指令。

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `refined_request` | string | 是 | 按 SKILL.md Step 3.3 合并后的队列指令 |
| `device_id_list` | string[] | 是 | 候选设备 `real_did` 列表 |
| `prev_execution_id` | string | 否 | 仅多轮续接场景传入（详见 [multi-turn-session-flow.md](multi-turn-session-flow.md)），首次调用禁止传入 |

```
<tool_call>
<function=xiaoai_web_call>
<parameter=name>IoTAgent</parameter>
<parameter=params>{"refined_request": ""<改写后的用户指令>"", "device_id_list": ""<操控设备id列表>"", "prev_execution_id": ""<可选，多轮续接时传入>""}</parameter>
</function>
</tool_call>
```

### 结果处理

| 结果类型 | 处理方式 |
|---|---|
| `SUCCESS` | 记录 `reply` 和 `ui`，继续处理下个队列项 |
| `data.reply` 含选择/确认意图且 `execution_id` 非空 | 放入确认队列（详见 [multi-turn-session-flow.md](multi-turn-session-flow.md)），主队列继续 |
| `Semantic Error` / `Cloud Exception` / 返回空 | 重新生成 `refined_request` 重试 1 次，失败则标记 `failed`。**多轮续接例外**：携带 `prev_execution_id` 时禁止改写 `refined_request`，用原始用户回复 + 相同 `prev_execution_id` 重试 |
| `Client Exception` / 不支持类话术 | 标记后静默跳过，禁止重试，Step 5 不提及 |
| 安全/权限限制类话术 | 标记 `restricted`，Step 5 轻提一句 |

### 组装规则

- `refined_request` 使用 SKILL.md Step 3.3 合并后的队列项；同一批直接执行项可并行发起多个 `IoTAgent`
- 主动确认场景需结合用户回复生成更具体的请求和 `device_id_list`

---

## RequestUserInfo

向用户发起反问或确认。

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `question_text` | string | 是 | 反问话术（自然语言） |

```
<tool_call>
<function=xiaoai_web_call>
<parameter=name>RequestUserInfo</parameter>
<parameter=params>{"question_text": ""<反问指令>""}</parameter>
</function>
</tool_call>
```

### 组装规则

- 调用前禁止输出思考过程
- 所有反问类指令必须调用此工具，禁止直接生成回复话术；调用前不得输出任何 `<concise_summary>` 或 `<detailed_answer>` 话术标签
- 若上一步 `IoTAgent` 返回 UI 卡片（`data.ui.id` 非空），`question_text` 末尾须包含 UI 卡片标签

### question_text 内容格式

根据是否有查询明细，选择以下格式之一：

**格式 A：只有总结 + 反问**（无需展示明细列表）

```
question_text: "总结内容。反问句？"
```

示例：`"主卧两盏灯都关着。要帮你打开吗？"`

**格式 B：有明细 + 总结 + 反问**（需要展示设备状态明细等列表）

```
question_text: "总结内容。反问句？\n明细内容"
```

示例：
```
question_text: "主卧大部分灯都关着。要帮你全部打开吗？\n- 主卧床头灯带：已开 15%\n- 主卧风扇灯：关闭\n- 主卧过道筒灯 ×3：关闭"
```

`question_text` 中不使用标签。

---

## 设备信息字段含义

理解工具响应中设备相关字段的含义，用于正确抽取设备信息和推理操作。

### 设备拓扑信息（SearchIoTDeviceTopology 响应）

| 信息维度 | 来源 | 说明 |
|---|---|---|
| 家庭信息 | 家庭名称 + 设备名家庭语义 | 基于常识从设备名中抽取家庭归属 |
| 房间信息 | 房间名称 + 设备名房间语义 | 基于常识从设备名中抽取房间归属 |
| 品类信息 | `category`（真实品类）+ `expended_category`（扩展品类） | 扩展品类表示设备可能隶属多个品类，开关/插座等可外连任意 IoT 设备 |
| 子品类信息 | `sub_category` | 设备子品类 |
| 设备 ID | `real_did` | 设备唯一标识，后续工具 `device_id_list` 的唯一来源 |

### 设备功能点信息（SearchIoTDeviceMetaData / SearchIoTDeviceStatus 响应）

- `service_list` 罗列每个设备支持的功能点名称及可调节表达
- 推理功能点相关操作时**必须**参考该信息，**禁止**臆造设备不具备的功能

### 设备状态信息（SearchIoTDeviceStatus 响应）

| 字段 | 说明 |
|---|---|
| `online` | 设备离在线状态 |
| `service_list[].properties[].value` | 开关/功能点的当前状态或取值 |
| `status` | 设备授权/可控状态 |
