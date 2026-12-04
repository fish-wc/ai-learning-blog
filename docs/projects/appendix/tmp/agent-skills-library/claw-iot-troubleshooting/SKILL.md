---
name: claw-iot-troubleshooting
description: 排查本服务(iot-agent-skill)提供给慢系统/Claw 的 MCP IoT 工具使用问题。本服务通过 IoTToolController 暴露 6 个工具,分两个业务场景:【场景一 IoT 设备控查】searchIoTDeviceTopology、searchIoTDeviceMetaData、searchIoTDeviceStatusData(URL 是 .../searchIoTDeviceStatus)、operateIoTDevice——面向"有什么设备/什么状态/帮我控制";【场景二 IoT 设备自动化】searchAutomationTCA、createAutomationScene——面向"配了哪些自动化/帮我配一个"。两场景服务实现、错误码语义、日志模板均不同,不能混着排。Claw 使用方经常不看文档、参数传错、调用序列不合理,然后报问题给我们。核心能力:(1) 快速判断是"使用方用错了"还是"真的是我们服务的问题";(2) 识别常见误用模式(缺少前置查询、参数格式错误、命名不一致 requestId vs request_id、能力边界外使用、跨家庭查询、自动化场景 HTTP 200 但业务 FAIL_* 失败);(3) 提供标准的"这是使用方问题"回复模板,包含正确用法示例。当 Claw 团队报告工具调用问题(返回错误、结果不符预期、超时、HTTP 200 但业务失败、自动化创建失败等)时必须使用此 skill。注意:IoTAgent 工具是上层 Claw 服务提供的(不是本服务),但它会调用本服务的主链路,如涉及主链路问题需结合 iot-troubleshooting skill。
---

# Claw/慢系统 IoT 工具使用问题排查

## 定位

判断 Claw 报的问题是**使用方用错了**(约 80%)、**本服务 bug**(约 15%),还是**米家侧限制**(约 5%),并给使用方可执行的修复建议。

## 本服务提供的 6 个工具(两个场景)

代码入口:`app/com/xiaomi/ai/code/controller/mcp/IoTToolController.scala`,apiName 常量在 `IotMcpApi.scala`,路由在 `conf/routes:7-12`。

### 场景一:IoT 设备控查(4 个)

走 `handleMcpRequest` 统一分支,`code=200/400/500` 三态,共享 `mcp.*` trace(前 3 个查询工具才有)。

| apiName | 路由(POST) | 类型 | service 入口 |
|---|---|---|---|
| `searchIoTDeviceTopology` | `/iot/api/v1/searchIoTDeviceTopology` | 查询 | `IoTDeviceTopologyService` |
| `searchIoTDeviceMetaData` | `/iot/api/v1/searchIoTDeviceMetaData` | 查询 | 同上 |
| `searchIoTDeviceStatusData` | `/iot/api/v1/searchIoTDeviceStatus` ⚠️ | 查询 | 同上 |
| `operateIoTDevice` | `/iot/api/v1/operateIoTDevice` | 操作 | `DeviceExecutionService` |

**推荐调用序列:** `topology → metaData → operateIoTDevice/statusData`。跳步是最大宗的误用模式。

### 场景二:IoT 设备自动化(2 个)

**不走** `handleMcpRequest`,各自独立 action;业务失败用结构化 `FAIL_*` 状态码而非 HTTP 4xx/5xx。

| apiName | 路由(POST) | 类型 | service 入口 |
|---|---|---|---|
| `searchAutomationTCA` | `/iot/api/v1/searchAutomationTCA` | 查询 | `AutomationTCAService.searchTCA` |
| `createAutomationScene` | `/iot/api/v1/createAutomationScene` | 操作 | `AutomationCreateService.createScene` |

**自动化依赖控查:** 自动化工具不自成体系,规则里的 `real_did` / `spec_id` **必须**从场景一的 topology/metaData 拿。排查自动化失败时,先反查 requestId 前置是否有正确的 topology/metaData 调用。

## 三个必看的坑

1. **命名不一致**
   - `searchIoTDeviceStatusData` 是**日志关键字/apiName**,但 URL 去掉了 `Data` 后缀:`/iot/api/v1/searchIoTDeviceStatus`
   - `operateIoTDevice` 请求字段是驼峰 **`requestId`**(见 `ExecDeviceRequest`),其他 5 个工具是 snake_case **`request_id`**(见 `IoTAgentMCPRequest`)

2. **HTTP 200 ≠ 业务成功**
   - 所有 6 个工具 HTTP 永远 200(`Results.Ok(...)` 全局包裹)
   - 控查场景:成败看 `ApiResponse.code`(200/400/500)
   - 自动化场景:`code` 永远 200,成败看 `data.answer.status` / `data.status` 的 `SUCCESS` / `FAIL_*`
   - Claw 报"返回 200 怎么没成功" → 90% 是没读 `data.*.status`

3. **同一 requestId 内 Agent 会多次调用工具**
   - Agent 是循环推理:一次 query 内可能调 20+ 次 tool_call,**全部共享同一 requestId**
   - 日志里 `<rid> <apiName> request body:` 会重复多条,不能只看第一条
   - `failed` 只反映某一次失败,前后可能有成功调用
   - 排查前必须**按时间戳分组**,每组独立分析

## 排查方法

### Step 1:先拿 Agent 上下文全貌(复现平台 或 Claw 评测 HTML)

**在拉服务日志之前**——服务日志只有本服务收到 request 后的信息,Agent 端的规划/多轮/工具链只有从下面两个源头能拿到。**Claw 主动报的问题往往是评测 case**,复现平台不一定有记录,要认得两个源头。

**源头 A:复现平台**(线上真实用户请求)

```
MCP:mcp__case_playback__get_case_detail
参数:type="REQUEST_ID", value="<request_id>"
      (或 type="SESSION_ID" 拉整段多轮)
```

读:`nlp_domain`(`AgentAuto` = 走本 skill;`iotCopilot` = 走 `iot-troubleshooting`)、`plan` / `conversation`、`tool_call_list`(每次 `tool_name` / `tool_args_summary` / `tool_outcome`)、`srv_tts`(用户听到的话术)。

**源头 B:Claw 评测 HTML**(评测 case,复现平台查不到时 Claw 直接提供)

形如 `https://cdn.cnbj1.fds.api.mi-img.com/large-lm/wangsiwen/slow_sys/eval_html/<request_id>_<yyyyMMdd_HHmmss>` 的链接。用 `WebFetch` 拉。页面结构:
- **顶部元信息**:`request_id` / `trace_id` / `session_id` / `plan_time_ms` / `tool_time_ms`(每步耗时)
- **用户 Query + Case Meta + System Prompt**:Agent 面对什么任务、有哪些工具可用
- **Real Messages**(多轮对话):Agent 的 `thinking` 块 + 每次 `tool_call`(工具名/入参/出参完整) + `tool_result`
- **Extra Info** 里的 `expected_result`:评测的预期结果,和实际执行对比
- **异常标记**(如 `Client Exception`)会显式高亮

**两个源头的选用:**
- Claw 发链接 → 直接 WebFetch 那个 URL(评测 case 就在里面)
- Claw 只给 requestId → 先试复现平台;查不到再问 Claw 要评测 HTML 链接

**读什么(通用):**
- Agent thinking 块揭示决策路径 —— 判断 Agent 意图是否合理
- 每次 tool_call 的入参/出参 —— 判断 Agent 是否传错参数、本服务返回是否符合预期
- `expected_result` vs 实际执行 —— 快速判断是"Agent 决策错"还是"本服务返回错"

### Step 2:o11y CLI 拉服务日志

**统一入口** `o11y hera log query`,**禁止**直查 `elasticsearch` MCP。

**一次拉全,存文件再 grep——不要反复查 o11y。** 后续所有分析都在本地文件搜,不再发起新的 o11y 查询。

```bash
# 一步到位:拉全量到文件(不知时间用 -24h 兜底)
o11y hera log query --app-name iot-agent-skill \
  --keyword 'requestId: "<rid>"' --start -24h \
  > /tmp/<rid>_logs.txt
```

兜底仍 0 条 → 评测 case 大概率没落生产库,让使用方在线上复现拿新 rid。

**日志文件里必看的行(grep 这几个就够了):**

| grep 关键字 | 包含信息 |
|---|---|
| `skill input devices` | 每台设备的 `type`(URN)、`model`、`real_did`、`online`、`home_name` |
| `searchIoTDeviceStatusData success result` | 最终返回的 homes/devices/service_list 全量 |
| `fetchAllReadableProperties done` | 属性 RPC 批次数、成功条数、耗时 |
| `buildStatusDataResponse done` | 最终家庭数、设备总数 |
| `filterHomesByRag apply` | RAG 裁剪是否生效 |
| `<real_did>` | 某台设备的所有关联日志 |

**设备 URN 直接从日志拿,不要绕弯。** `skill input devices` 行里每台设备的 `type` 字段就是 URN(如 `"type":"urn:miot-spec-v2:device:curtain:0000A00C:xiaomi-acn009:1"`)。需要查 spec 时直接用这个 URN 调 `spec_helper.py get_instance`,不要先去查 model 名再反查 URN。

**时间窗口**(需要精确时间时才用,大多数情况 `-24h` 够了):

- **评测 HTML 文件名 `_yyyyMMdd_HHmmss` 是报告生成时间,不是请求时间**,两者可能差几小时。真实时间从 HTML 内提取:`grep -oE '[01][0-9]-[0-3][0-9] [0-2][0-9]:[0-5][0-9][^<"]*GMT\+8' /tmp/eval.html`
- `--start / --end` 只认 unix 秒或相对时间,可读时间会报 `strconv.ParseInt`

```bash
START=$(date -d '2026-06-29 21:35:00' +%s)
END=$(date -d '2026-06-29 22:05:00' +%s)
o11y hera log query --app-name iot-agent-skill \
  --keyword 'message: "<rid>"' --start $START --end $END \
  > /tmp/<rid>_logs.txt
```

**多次调用分组规则**(需要区分同一 rid 下多次 tool_call 时):

1. 以每条 `<rid> <apiName> request body:` 为分组起点
2. 到下一条 `request body:` / `success result=` / `failed` 前的日志算一组
3. **每组独立分析**——第 1 次成功不代表第 2 次不失败

**和复现平台交叉核对:** 复现平台 `tool_call_list` 有 N 条 → o11y 就该有 N 组 `request body:`。**数量对不上**说明有调用没打到本服务(路由/网络),或本服务异常没落日志。

日志模板/`mcp.*` trace 字段/自动化 `FAIL_*` 全表 → 见 [`references/log_reference.md`](references/log_reference.md)。

### Step 3:关键字回代码定位分支

日志抓到关键字后,`grep -n '<关键字>' app/` 直接定位代码,读上下文确认走的哪条分支。**光看日志只知道结果,不知道判断条件**——同一条日志(如 `precheck failed`)背后常常对应多个失败分支。

## 常见误用模式(80% 的问题在这)

### 场景一:控查

- **模式 1:不查拓扑就瞎猜 did** —— 日志无 topology 记录,直接 operateIoTDevice / statusData
- **模式 2:不查 spec 就瞎猜 spec_id** —— 日志无 metaData 记录,operateIoTDevice 报 `property not found` / `action not found`
- **模式 3:参数格式错误** —— `param invalid` / `json parse error`(包含 `requestId` vs `request_id` 命名坑)
- **模式 4:一次查太多导致超时** —— `mcp.cost_ms > 5000`,`device_id_list` 长度过大
- **模式 5:能力边界外使用** —— 控制不支持语控的品类、查 write-only 属性,米家错误码 `status=-704010000`

### 场景二:自动化

- **模式 6:跨家庭调用** —— `FAIL_HOME_MISMATCH` / 日志 `跨家庭阻断`
- **模式 7:只看 HTTP 200 忽略业务 FAIL_*** —— 响应体里 `data.answer.status` / `data.status` 是 `FAIL_*`,使用方没解析

## 定责与回复模板

| 场景 | 判断依据 | 责任归属 |
|---|---|---|
| A 使用方问题(~80%) | 命中任一误用模式 / 400 / 自动化 `FAIL_HOME_MISMATCH`&`FAIL_VALUE_INVALID`&`FAIL_TCA_NOT_FOUND` / 调用序列缺前置 | Claw 团队 |
| B 本服务问题(~15%) | 使用方调用正确但 500 / 自动化 `FAIL_INTERNAL` / 返回不符文档 | 本服务 |
| C 米家/设备(~5%) | 设备离线、米家错误码(`status=-2` / `-704010000` 等)、`FAIL_MIOT_REJECT` | 米家团队 |

**A 场景回复模板:**

```markdown
## 问题定位:使用方调用不当

### 根因
[命中模式 X,附日志证据:第 N 次 tool_call,参数 ...]

### 使用方需要修改
1. [具体修改点]
2. [正确调用示例]

### 参考文档
- references/iot_tool_apis.md — 完整入参出参
- references/recommended_call_flow.md — 正确调用时序
```

**B 场景回复模板:**

```markdown
## 问题定位:本服务 bug

### 根因
[通过 grep 定位到的具体代码分支]

### 需要修复
- 文件:app/com/xiaomi/ai/code/controller/<xxx>.scala
- 行号:[grep 定位后填]
- 修复建议:[具体方案]
```

## 特殊 case:IoTAgent 工具问题(不是本服务)

IoTAgent 工具由**上层 Claw 服务**提供,内部封装了对本服务 `/copilot-skill` 主链路的调用。

**定责:**
1. 用 o11y 找 `copilotSkillRequest` + request_id,取 `skillResponse` 日志
2. 看 `payload.instructions` 是否完整
   - 完整但 Claw 未收到 → **IoTAgent 工具层问题**(上层 Claw 服务负责)
   - 主链路返回本身有问题 → **主链路问题**(本服务负责,用 `iot-troubleshooting` skill)

## 参考文档

- [`references/log_reference.md`](references/log_reference.md) — 日志模板、`mcp.*` trace、`FAIL_*` 全表、查询组合
- [`references/iot_tool_apis.md`](references/iot_tool_apis.md) — 6 个工具的完整入参/出参定义
- [`references/recommended_call_flow.md`](references/recommended_call_flow.md) — 正确调用时序和示例
- [`references/iot_agent_supported_categories.md`](references/iot_agent_supported_categories.md) — 已支持品类列表
- [主链路错误码](../iot-troubleshooting/references/miot_error_codes.md) — 米家下行错误码
