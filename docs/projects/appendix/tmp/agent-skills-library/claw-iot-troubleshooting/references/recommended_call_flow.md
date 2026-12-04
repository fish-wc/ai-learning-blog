# Claw 推荐调用流程

## 核心原则

**单独调用操作类接口（IoTAgent/OperateIoTDevice）是最常见的错误**。实际用户场景需要多工具协作。

## 推荐时序

### 场景 1：设备控制（推荐使用 OperateIoTDevice）

```
Step 1: SearchIoTDeviceTopology()
        → 获取设备列表，找到目标设备的 real_did
        → 确认设备 online=true

Step 2: SearchIoTDeviceMetaData(device_id_list=[real_did])
        → 获取设备支持的 spec 列表
        → 找到目标操作的 spec_id（property.x.y 或 action.x.y）

Step 3: OperateIoTDevice(device_spec_id_value=[
          {device_id: real_did, spec_id: "property.2.1", value: "true"}
        ])
```

### 场景 2：设备控制（简单操作，使用 IoTAgent）

```
Step 1: SearchIoTDeviceTopology()
        → 获取 room_id / home_id / device_id（可选）
        → 确认设备在线

Step 2: IoTAgent(
          refined_request="开客厅的灯",  // ≤20 字符，单操作
          room_id_list=["room_xxx"]
        )
```

### 场景 3：设备状态查询

```
Step 1: SearchIoTDeviceTopology()
        → 获取目标设备的 real_did

Step 2: SearchIoTDeviceStatus(device_id_list=[real_did])
        → 获取当前属性值
```

### 场景 4：复杂查询 + 条件操作

```
Step 1: SearchIoTDeviceTopology()

Step 2: SearchIoTDeviceStatus(
          refined_request="查询客厅灯开关状态",
          device_id_list=[...]
        )
        → 分析当前状态

Step 3: 根据状态决定是否操作
        → OperateIoTDevice(...)
```

## 反模式（应避免）

```
❌ 直接调用：
OperateIoTDevice(device_spec_id_value=[
  {device_id: "猜测的ID", spec_id: "猜测的spec_id", value: "true"}
])
→ device_id 和 spec_id 大概率错误

❌ 复合操作：
IoTAgent(refined_request="开灯打开主卧空调温度设为26度")
→ 多操作混合，应拆分为多次原子调用

❌ 用 IoTAgent 查复杂状态：
IoTAgent(refined_request="查询所有设备的所有状态")
→ 超出 IoTAgent 查询能力范围，应用 SearchIoTDeviceStatus
```

## IoTAgent Query 规范

| 规则 | 说明 |
|---|---|
| ≤ 20 字符 | 超过 30 字符降级到 smartmiot（理解能力更弱） |
| 单一设备品类 | 如"灯"或"吸顶灯"，不能同时控制灯和空调 |
| 单一动作 | 只含一种基础/复合动作 |
| 单一功能点 | 不能同时设置多个属性（如温度+风速） |
| 具体位置 | 如明确指定房间，则 query 中必须包含 |

正确示例：
- `"打开客厅吸顶灯"` ✓
- `"主卧空调设为26度"` ✓
- `"扫地机开始清扫客厅"` ✓

错误示例：
- `"打开灯和空调"` ✗（多品类）
- `"打开空调制热目标温度调为26度"` ✗（多功能点）
- `"我家里有几个灯是开的"` ✗（复杂查询，用 SearchIoTDeviceStatus 代替）
