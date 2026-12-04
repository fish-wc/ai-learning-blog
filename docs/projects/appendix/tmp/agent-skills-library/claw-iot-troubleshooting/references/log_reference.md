# 日志字段速查(claw-iot-troubleshooting)

SKILL.md 的 §2.1 精简过,深挖某条日志/trace 字段时来这里查。

## 一、IoTToolController 打出的日志模板

代码位置:`app/com/xiaomi/ai/code/controller/mcp/IoTToolController.scala`

| 阶段 | 日志模板 | 打印位置 | 用途 |
|---|---|---|---|
| 收到请求 | `<requestId> <apiName> request body: <jsonBody>` | `handleMcpRequest:147` | 抓入参 JSON,check 参数格式 |
| 成功返回 | `<requestId> <apiName> success result=<result>` | `:178` | 拿到 response 全文 |
| catch 异常 | `<requestId> <apiName> failed` + stack | `:185` | 服务侧 500 的根因 |
| 参数解析失败 | `<apiName> param invalid: <msg>` / `<apiName> json parse error: <msg>` | `:192/199` | 使用方 400 根因(⚠️ 不带 requestId 前缀) |
| TCA done | `<requestId> searchAutomationTCA done, status=<S> result=<R>` | `:70` | 业务级状态(HTTP 200 但 TCA 失败要看这里) |
| Scene done | `<requestId> createAutomationScene done, status=<S>, scene_id=<id>` | `:98` | 创建结果确认 |

## 二、mcp.* trace 字段(仅前 3 个查询工具)

**⚠️ 只有 `searchIoTDeviceTopology` / `searchIoTDeviceMetaData` / `searchIoTDeviceStatusData` 走 `handleMcpRequest` 统一分支(`:137`),会打这些 trace。** `operateIoTDevice` / `searchAutomationTCA` / `createAutomationScene` 各自独立 action 分支,只有 `PerfCounter` 打点,没有 `mcp.*` trace。

| trace 字段 | 含义 | 排查用途 |
|---|---|---|
| `mcp.api_name` | 工具名 | 与 apiName 一致,冗余 check |
| `mcp.start_time` / `mcp.finish_time` | Unix 时间戳 | 定位请求窗口 |
| `mcp.cost_ms` | 入口到 response 总耗时 | 判超时(>5000ms 可疑) |
| `mcp.homes_count` / `mcp.rooms_count` / `mcp.devices_count` | 拓扑规模 | 判断返回是否为空 / 是否命中家庭 |
| `mcp.devices_real_did_count` | 去重后 real_did 数 | 与 Claw 期望的设备数对比 |
| `mcp.urn_map_size` | urn 映射数 | 空则说明 devices 都缺 `urnType` |
| `mcp.exception` | catch 到的异常 message | 500 的直接原因 |

## 三、自动化场景 FAIL_* 状态码

代码位置:`app/com/xiaomi/ai/code/controller/model/AutomationModels.scala:132-295`

**searchAutomationTCA(`SearchAutomationTCAResponse.StatusFail*`):**

| status | 归属 | 常见根因 |
|---|---|---|
| `FAIL_HOME_MISMATCH` | 使用方 | 传的 device_id 跨家庭(日志:`<rid> searchTCA 跨家庭阻断`,`AutomationTCAService:55`) |
| `FAIL_VALUE_INVALID` | 使用方 | 参数格式非法 |

**createAutomationScene(`CreateAutomationSceneResponse.StatusFail*`):**

| status | 归属 | 常见根因 |
|---|---|---|
| `FAIL_HOME_MISMATCH` | 使用方 | 跨家庭(日志:`createScene precheck failed`,`AutomationCreateService:90`) |
| `FAIL_HOME_LAT_LNG_MISSING` | 使用方 | 日出日落触发但家庭没配经纬度 |
| `FAIL_TCA_NOT_FOUND` | 使用方 | TCA 里引用了不存在的 sc_id / tr_id / ac_id |
| `FAIL_VALUE_INVALID` | 使用方 | spec_id / value 与 meta 定义不符 |
| `FAIL_MIOT_REJECT` | 米家侧 | 米家拒绝(日志:`editAutomationScenario failed`,`AutomationCreateService:125`) |
| `FAIL_INTERNAL` | 本服务 | 内部异常 |

**searchAutomationScene(`SearchAutomationSceneResponse.StatusFail*`):**

| status | 归属 | 常见根因 |
|---|---|---|
| `FAIL_HOME_ID_MISSING` | 使用方 | 没传 home_id(或传 0)。需先调 `searchIoTDeviceTopology` 拿家庭列表再传入 home_id(`AutomationSceneQueryService.searchScenes` 前置校验) |
| `FAIL_INTERNAL` | 本服务 | 内部异常 |

**关键下行米家日志锚点:**
- `<rid> GetSceneTCAConfigV3 request body / response status=` — `AutomationTCAService:185/196`
- `<rid> EditAutomationScenario request body / response status=` — `AutomationCreateService:1031/1042`
- `GetSceneTCAConfigV3 response parse failed` / `EditAutomationScenario response parse failed` — 米家协议变了,反序列化失败(本服务)
- `unknown TCA trigger shape` — `AutomationTCAService:356`,米家返回的 TCA 结构本服务不认识

## 四、常用查询组合

```bash
# 只看某次调用的入参
o11y hera log query --app-name iot-agent-skill \
  --keyword 'message: "<rid>" AND message: "request body"' --start -24h

# 只看失败
o11y hera log query --app-name iot-agent-skill \
  --keyword 'message: "<rid>" AND (message: "failed" OR message: "param invalid" OR message: "status=FAIL_")' --start -24h

# 只看某工具的调用记录(不带 rid,批量看使用模式)
o11y hera log query --app-name iot-agent-skill \
  --keyword 'message: "operateIoTDevice request body"' --start -1h

# 用 mcp.* trace 字段做筛选(仅 3 个查询工具)
o11y hera log query --app-name iot-agent-skill \
  --keyword 'message: "<rid>" AND mcp.cost_ms: >5000' --start -24h

# 按时间戳升序拉全链路(用于分组每次 tool_call 到本服务的日志)
o11y hera log query --app-name iot-agent-skill \
  --keyword 'message: "<rid>"' --start -24h \
  | jq -r '.hits[] | "\(.["@timestamp"]) \(.message)"' | sort
```

## 五、ES 兜底(不推荐,仅 o11y 不可用时)

```json
indexName: "prod_hera_index_125031"
{
  "query": { "match_phrase": { "message": "<request_id>" } },
  "size": 500,
  "sort": [{ "timestamp": { "order": "asc" } }]
}
```

## 六、常见服务日志线索(定位到具体 service)

| 日志关键字 | 代码位置 | 归属 |
|---|---|---|
| `property not found for realDid:` | `DeviceExecutionService:73` | 使用方:spec_id 该设备没有 |
| `action input parameters missing for realDid:` | `:90` | 使用方:action input 没传全 |
| `action not found for realDid:` | `:99` | 使用方:spec_id 猜错 |
| `device or spec not found for realDid:` | `:162` | 使用方:did 不在拓扑内 或 与 spec_id 品类不匹配 |
| `mcpConfig is null, skip fetching properties` | `IoTDeviceTopologyService:186` | 本服务:配置未加载 |
| `fetchAllReadableProperties returned empty` | `:220` | 中性:设备无可读属性 |
| `fetchAllReadableProperties failed` | `:245` | 米家侧:RPC 失败 |

**通用套路:** 日志抓关键字 → 用 `grep -n '<关键字>' app/` 定位代码 → 读上下文确认走的哪条分支 → 回日志验闭环。
