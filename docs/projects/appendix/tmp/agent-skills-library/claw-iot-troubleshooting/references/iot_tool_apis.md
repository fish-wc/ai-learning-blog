# IoT Tool API 定义

## IoTAgent

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `refined_request` | string | 是 | 用户 query，建议 ≤ 20 字符 |
| `device_id_list` | array | 否 | 候选设备 real_did 列表 |
| `room_id_list` | array | 否 | 候选房间 ID 列表 |
| `home_id_list` | array | 否 | 候选家庭 ID 列表 |
| `prev_execution_id` | string | 否 | 多轮会话时传上一轮的 execution_id |

返回示例：
```json
{
  "code": 200,
  "msg": "OK",
  "data": {
    "status": "SUCCESS",
    "reply": "好的，已关闭客厅吸顶灯",
    "instructions": "[]",
    "extra_system": "设备展示UI卡片",
    "execution_id": "2n4QF"
  }
}
```

**错误返回**：
```json
{
  "code": 500,
  "msg": "Failed",
  "data": {
    "status": "Semantic Error",
    "execution_id": "2n4QF"
  }
}
```

---

## OperateIoTDevice

直接按 spec_id 操作设备，**无语义理解**，支持全部米家品类。

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `device_spec_id_value` | array | 是 | 操作列表 |

每个操作项：
```json
{
  "device_id": "1234",           // real_did，必填
  "spec_id": "property.2.1",     // property.{s}.{p} 或 action.{s}.{a}，必填
  "value": "true"                // property 类必填；action 类可不传
}
```

有 in 参数的 action（如电饭煲开始煮饭）需额外传对应 property：
```json
[
  {"device_id": "1234", "spec_id": "action.2.1"},
  {"device_id": "1234", "spec_id": "property.2.2", "value": "quick_mode"}
]
```

返回示例：
```json
{
  "operate_result": [
    {"real_did": "1234", "spec_id": "property.2.1", "status": 0, "sub_status": 0, "description": "success"},
    {"real_did": "5678", "spec_id": "property.2.1", "status": -2, "sub_status": -2, "description": "rpc request timeout"}
  ]
}
```

**状态码**：`0`=成功，`-1`=RPC 失败，`-2`=RPC 超时，其他负数见米家错误码。

---

## SearchIoTDeviceTopology

无入参，返回用户所有家庭/房间/设备的拓扑结构。

返回结构（简化）：
```json
{
  "homes": [
    {
      "id": 405001498985,
      "name": "我的家",
      "rooms": [
        {
          "id": "405001498986",
          "name": "客厅",
          "devices": [
            {
              "real_did": "x1",
              "name": "客厅吸顶灯",
              "category": "light",
              "sub_category": "ceiling_light",
              "urn_type": "urn:miot-spec-v2:device:light:...",
              "online": true,
              "room_id": "405001498986",
              "home_id": "405001498985"
            }
          ]
        }
      ]
    }
  ]
}
```

关键字段：
- `real_did`：设备 ID，用于其他工具的 `device_id_list`
- `online`：是否在线，离线设备操作会失败
- `urn_type`：设备型号 URN，用于 SearchIoTDeviceMetaData
- `category`：英文品类（对应 IoTAgent 支持品类列表）

---

## SearchIoTDeviceStatus

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `refined_request` | string 或 array | 否 | 用于筛选相关设备的 query |
| `device_id_list` | array | 否 | 指定设备 real_did，为空则全量 |
| `device_with_spec_id_list` | array | 否 | 指定设备+属性，格式 `{real_did}.property.{s}.{p}` |

返回结构与 Topology 相似，但每个设备的 device 对象中额外包含 `properties` 数组（当前属性值）。

---

## SearchIoTDeviceMetaData

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `device_id_list` | array | 否 | 指定设备 real_did |

返回每个设备支持的 spec（property 列表和 action 列表），包含每个 spec 的 `service_id`、`property_id`/`action_id`、`access`（read/write/notify）、`type`、`value_range` 等。

返回的 spec_id 格式即为 OperateIoTDevice 所需的格式：`property.{service_id}.{property_id}`。
