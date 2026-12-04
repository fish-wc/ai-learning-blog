# IoTAgent 支持品类列表

IoTAgent 当前支持约 70 个品类（iotCopilot 路由约 60 个）。

## 支持品类（英文 category）

```json
{
  "light": 1,
  "air-conditioner": 1,
  "airer": 1,
  "vacuum": 1,
  "fan": 1,
  "curtain": 1,
  "air_purifier": 1,
  "switch": 1,
  "router": 1,
  "outlet": 1,
  "camera": 1,
  "heater": 1,
  "bath_heater": 1,
  "television": 1,
  "tv-box": 1,
  "stb": 1,
  "projector": 1,
  "split-tv": 1,
  "foot_bath": 1,
  "water_heater": 1,
  "mopping_machine": 1,
  "vacuum_cleaner": 1,
  "fridge": 1,
  "cooker": 1,
  "clothes_dryer": 1,
  "dishwasher": 1,
  "washer": 1,
  "speaker": 1,
  "air_fresh": 1,
  "thermostat": 1,
  "air_monitor": 1,
  "humidifier": 1,
  "dehumidifier": 1,
  "temperature_humidity_sensor": 1,
  "diffuser": 1,
  "window_opener": 1,
  "mirror": 1,
  "flowerpot": 1,
  "dryer": 1,
  "kettle": 1,
  "health_pot": 1,
  "water_dispenser": 1,
  "nas": 1,
  "water_purifier": 1,
  "hood": 1,
  "integrated_stove": 1,
  "electric_blanket": 1,
  "ceiling_fan": 1,
  "boiler": 1,
  "gateway": 1,
  "video_doorbell": 1,
  "control_panel": 1,
  "control-panel": 1,
  "pet_feeder": 1,
  "pet_drinking_fountain": 1,
  "cat_litter_box": 1,
  "fish_tank": 1,
  "laptop": 1,
  "coffee_machine": 1
}
```

## 正在迁移的品类（2026.6.30 前迁移到 iotCopilot）

当前由 smartmiot 提供服务（理解能力较弱）：
- 走步机（运动类）
- 跑步机（运动类）
- 电机控制
- 厨电类 ×7
- 继电器
- 驱蚊器
- 艾灸盒
- 智能床
- 智能沙发
- 按摩椅
- 智能枕
- 按摩仪
- 垃圾桶
- 杀菌灯

## 能力限制

- **查询类**：仅支持开关(on)、状态(status)、温湿度、耗材剩余量。其他复杂属性查询请用 `SearchIoTDeviceStatus`
- **电视**：仅支持打开/关闭
- **音箱**（speaker）：**禁止操作**
- **query 超长降级**：超过 30 字符的 query 会降级到 smartmiot，可能出现理解偏差

## 判断品类是否支持

1. 从 `SearchIoTDeviceTopology` 返回的设备的 `category` 字段获取品类
2. 对照上方支持列表判断是否在其中
3. 不在列表中的品类请使用 `OperateIoTDevice`（需配合 `SearchIoTDeviceMetaData` 获取 spec_id）
