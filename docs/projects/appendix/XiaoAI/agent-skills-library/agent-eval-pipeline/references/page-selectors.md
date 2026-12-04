# AgentEval 页面关键 DOM/JS 选择器

> 收集于 2026-06-23 实测。页面改版时**只改这一个文件**，其他脚本不需动。

## 全局函数（页面内置）

| 函数 | 作用 | 调用方式 |
|---|---|---|
| `goWizardStep(n)` | 切换 step 1/2/3 | `goWizardStep(2)` |
| `selectWizardDsOption(id)` | 选数据集 | `selectWizardDsOption(317)` |
| `selectWizardAgent(key)` | 选 Agent | `selectWizardAgent('xiaoaiclaw')` |
| `addEvalToConfig(name)` | 添加评分器 | `addEvalToConfig('IoT意向性评测-E2E')` |
| `updateWizardSummary()` | 刷新 step 摘要 | 删除评分器后建议调用 |
| `startRun()` | 提交运行 | `startRun()` |

## Step 摘要元素

| Step | 元素 ID | 选中后示例 |
|---|---|---|
| 1 | `wizard-step1-summary` | `[上线]IoT意向性精简70条 (70 条)` |
| 2 | `wizard-step2-summary` | `XA4.1慢系统` |
| 3 | `wizard-step3-summary` | `使用默认配置` / 含评分项摘要 |

## Step 1: 数据集

- 搜索/选择 input：`#wizard-ds-input`
- 下拉项 class：`.wizard-ds-option`
- 下拉项 onclick：`selectWizardDsOption(<id>)`（id 是数字，如 317）

## Step 2: Agent

- 卡片 class：`.connector-card`
- 卡片 onclick：`selectWizardAgent('<key>')`
- 已知 key 映射：
  - `xiaoaiclaw` → XA4.1慢系统
  - `xiaoainlp` → XA4.1全链路
  - `claudecode` → Claude Code
  - `openclaw` → OpenClaw
  - `miclaw` → MiClaw

## Step 3: 评分器

- 评分项删除按钮：所有 `<span>×</span>`（在 `#wizard-step3` 内）
- 评分项的"×"按钮本身有 onclick：`this.parentElement.remove();updateWizardSummary()`
- 添加评分器面板：`.add-eval-picker-panel`
- 搜索框：`#add-eval-search`，输入触发 `filterAddEvalList(value)`
- 添加项的 onclick：`addEvalToConfig('<name>')`
- 已知 IoT 相关评分器：
  - `IoT意向性评测-E2E`（mify_workflow, 完成度）
  - `IoT查询类评测-E2E`
  - `IoT基础功能评测-E2E`
  - `IoT多轮评测器`
  - `claw_iot_annotation_check`（rule+llm）
  - `claw_iot_status_check`（llm）
  - `iot多指令评测器_回复豁免`

## Step 3: 运行参数表单

| 字段 | 元素 ID | 类型 | 选项 |
|---|---|---|---|
| 运行名 | `run-name` | input text | — |
| 分配 UID 数量 | `run-concurrency` | input number | — |
| Agent 模型 | `run-model` | select | `mify/xiaomi/mimo-v2.5` 等 16 项 |
| 环境 | `run-env` | select | `ptr` / `p4t` / `prev` |
| 设备 | `run-device` | select | `phone` / `car` / `glasses` / `tv` / `soundbox_with_screen` / `iot_camera` |
| 通过阈值 | `run-pass-threshold` | input number | 默认 `0.8` |
| mask_uid（手动） | `run-mask-uid` | input text | — |
| 自动归因 | `run-auto-attribution` | input checkbox | — |
| 稳定性测试 | `run-stability` | input checkbox | — |

## 监控页（提交后跳转）

- URL hash：`#/runs/<id>/monitor`
- 进度展示元素 class 含 `progress` 或 `Progress`
- 进度文本通常匹配 `\\d+/\\d+`（如 `0/70 (0%)`）
- 4 个数字卡片 `.stat-card`，首行是 `已完成/失败/平均延迟/平均工具调用`，第二行是对应数值
- 状态文本（`运行中/已完成/已失败/失败/排队中/已取消`）出现在"进度:"那行下面
- 用例表 `table tbody tr`，最后一列的 `.badge` 是状态

## 导出接口

| 按钮 | 入口 | 实际请求 |
|---|---|---|
| 导出数据 | `exportExcel()` | `GET API + '/runs/<id>/export/excel'` |
| 导出 PDF | `exportReport('pdf')` | `GET API + '/runs/<id>/export/pdf'` |
| 导出数据(批量) | `exportBatchData()` | 不明 |

`API` 变量 = `/api`（来自 `window.API`）。

`download_extract.py` 用 `fetch(API + '/runs/<id>/export/excel', {credentials:'include'})` 拿 ArrayBuffer，base64 编码后回传 Python 写盘。注意：

- 接口偶发 500（服务端 bug），脚本会捕获并报错；
- 必须在监控页所在的同一个 tab 里 fetch，cookie 才带上；
- `Content-Disposition` 一般含 `filename`，脚本据此决定写盘文件名。

## 失败排查

| 现象 | 原因 | 修复 |
|---|---|---|
| `selectWizardDsOption is not defined` | 页面未完全加载 | 增加 sleep 或重试 |
| `数据集选择未生效` | id 不存在 | 在 step1 dropdown 里查实际 id |
| `agent.key 不在可用列表` | 平台新增了 agent | 在 step2 页面 hover 卡片看新 key |
| `提交后未跳转` | 参数校验失败 | 看 console 错误，截屏给用户 |
