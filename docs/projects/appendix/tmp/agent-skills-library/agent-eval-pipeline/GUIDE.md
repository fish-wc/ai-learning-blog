# agent-eval-pipeline 使用指南

> 混合架构提交 AgentEval 平台（`http://agent-eval.ai.srv`）评测任务：**MCP 接管提交 + 监控 + 数据集发现；CDP 仅保留最终导出 zip 下载**。支持提交后"等待完成 → 导出数据 → 解压 → 分析"全链路自动化。

## 这是什么

AgentEval 平台是组内的 Agent 评测系统。原流程需浏览器登录、进三步表单手动选数据集/Agent/评分器/8+ 项参数、提交后等完成、手动点导出下载 zip、解压、调分析 skill。

`agent-eval-pipeline` 把提交与监控交给 **MCP**（`agent-eval-mcp` server，不依赖浏览器表单自动化），仅把"导出 zip 下载"保留给 **CDP**（平台 export 接口需浏览器登录 cookie）。参数通过 `config.yaml` 持久化，每次触发先打印当前默认让你确认。

> **为什么混合？** MCP 的 `get_eval_task_result` 对已完成任务返回 500、对运行中任务 score=null（服务端 bug），无法取全量数据；而 MCP 的 `create_eval_task` / `get_task` 稳定可靠。故 MCP 做提交+监控，CDP 做导出下载——各取所长。

## 适用场景

- 经常跑同一组数据集 + Agent 的回归评测；
- 多人共享同一组默认参数；
- 跑完后想自动拿到分析简表，不想手动下载解压再调脚本；
- 需要为不同项目（IoT / 工具 / 安全）维护多套默认参数。

## 快速使用

### 1. 触发方式

在 Claude Code 中：

```
/agent-eval-pipeline                         # 打印默认配置，询问后提交
/agent-eval-pipeline --no-confirm            # 跳过确认直接提交
/agent-eval-pipeline --dataset 319           # 临时换数据集
/agent-eval-pipeline --agent openclaw        # 临时换 Agent
/agent-eval-pipeline --env ptr --device phone  # 临时换环境/设备
```

### 2. 手动运行脚本

```bash
SKILL=~/.claude/skills/agent-eval-pipeline   # 或真实路径

# 提交(MCP,不开浏览器)
python3 $SKILL/scripts/submit_eval.py --no-confirm
# → ✅ 已提交,task_id=8538
# → 监控页: http://agent-eval.ai.srv/#/runs/8538/monitor

# 监控(MCP get_task 轮询)
python3 $SKILL/scripts/monitor.py 8538            # 持续轮询
python3 $SKILL/scripts/monitor.py 8538 --once     # 只查一次

# 下载导出(CDP,临时开 monitor tab;MCP 已确认完成时 --no-wait)
python3 $SKILL/scripts/download_extract.py 8538 --no-wait

# 批量串行(混合:MCP 提交→MCP 监控→CDP 下载)
python3 $SKILL/scripts/batch_submit.py --no-confirm
python3 $SKILL/scripts/batch_submit.py --only 1,3
```

### 3. 批量提交（多个任务串行）

`scripts/batch_submit.py` 读 `config.batch.tasks`，**按列表顺序逐个跑完整流程**：
MCP 提交 → MCP 监控完成 → CDP 下载导出 → 解压 → 触发分析 → 开下一个。

每项 task 可覆盖 `dataset` / `agent` / `evaluators` / `run` / `advanced`；不填的字段继承顶部默认。

`config.yaml` 示例：

```yaml
batch:
  enabled: true
  fail_fast: false               # 任一失败是否立即停；false = 继续下一个
  tasks:
    - name: "[上线]IoT意向性精简70条"
      dataset: {id: 317, name: "[上线]IoT意向性精简70条"}
      evaluators: ["[正式上线]IOT_意向性"]
    - name: "[上线]IoT查询类精简20条"
      dataset: {id: 318, name: "[上线]IoT查询类精简20条"}
      evaluators: ["[正式上线]IOT_查询类"]
    - name: "[上线]IoT大盘精简10条"
      dataset: {id: 319, name: "[上线]IoT大盘精简10条"}
      evaluators: ["[正式上线]IOT_基础功能"]
```

执行示例：

```
$ python3 scripts/batch_submit.py --no-confirm --only 3 --skip-monitor --skip-analyze
📦 批量提交(混合架构 MCP+CDP):共 1 个 task(fail_fast=False)
  [1] [上线]IoT大盘精简10条

[Task 1/1] [上线]IoT大盘精简10条
📦 Task: [上线]IoT大盘精简10条
  dataset: [上线]IoT大盘精简10条 (id=319)
  agent:   XA4.1慢系统 (xiaoaiclaw)
  eval:    [正式上线]IOT_基础功能
  model:   mify/xiaomi/mimo-v2.5
  env/dev: ptr / soundbox_with_screen
  ✅ 已提交(MCP),task_id=8538

📊 批量执行结果
  [1] ✅ [上线]IoT大盘精简10条 → task 8538
成功 1/1
```

**注意事项**：
- 串行是指任务之间串行；任务内仍按"MCP 提交 → MCP 监控完成 → CDP 下载 → 解压 → 分析"；
- 某个 task 的"等待完成"时间长（4h+）会阻塞整个 batch；
- `--skip-monitor` 改成"提交即返回"（只派单不监控不下载，适合快速派单后用 `monitor.py` + `download_extract.py` 手动收尾）；
- `--only 1,3` 临时只跑几个，配合 `batch.enabled=true`。

## 前置条件

| 条件 | 说明 | 何时需要 |
|---|---|---|
| Python | 3.10+ | 总是 |
| PyYAML | `pip install pyyaml` | 总是 |
| MCP `agent-eval-mcp` | `claude mcp add --transport http agent-eval-mcp <url> -H X-ClawToken:<token>`（一次性；凭证写入 `~/.claude.json`，`_mcp_client.py` 自动读取） | 提交/监控/数据集发现 |
| Chrome 远程调试 | `chrome://inspect/#remote-debugging` 勾选 | **仅下载导出时** |
| `web-access` skill | CDP Proxy 在 3456 端口 | **仅下载导出时** |
| 登录态 | Chrome 已登录 `http://agent-eval.ai.srv` | **仅下载导出时** |
| `analyze-xiaoaiclaw-eval-results` skill | 仅 `post_submit.auto_analyze=true` 时需要 | 分析后处理 |

### 安装 MCP（一次性）

```bash
claude mcp add --transport http agent-eval-mcp \
  http://one.mi.com/hubs-server/mcp/streamableHttp/agent-eval-mcp \
  -H X-ClawToken:<你的token>
```

凭证存入 `~/.claude.json` 的 `mcpServers.agent-eval-mcp`。`_mcp_client.py` 优先级：env `AGENT_EVAL_MCP_URL`/`AGENT_EVAL_TOKEN` > `~/.claude.json` > `config.yaml` 的 `mcp.url`/`mcp.token`。

### Chrome 远程调试开启（仅下载需要）

1. Chrome 地址栏输入 `chrome://inspect/#remote-debugging`
2. 勾选 "Allow remote debugging for this browser instance"
3. 验证：`node ~/.claude/skills/web-access/scripts/check-deps.mjs` 应输出 `proxy: ready`

## 配置详解

`config.yaml` 是用户改主入口，所有字段都作为下次默认。

```yaml
# === MCP(混合架构)===
# 凭证优先从 ~/.claude.json 的 mcpServers.agent-eval-mcp 读取(claude mcp add 写入处,单一源);
# 也可用 env AGENT_EVAL_MCP_URL / AGENT_EVAL_TOKEN 覆盖,或在此填 mcp.url / mcp.token。
mcp:
  create_user: "chenlin6"     # get_task 按 create_user 过滤本人任务(平台共享,缩小范围);他人使用请改
  concurrency: 5              # create_eval_task 的 agent_config.concurrency

# === 数据集 ===
dataset:
  id: 317
  name: "[上线]IoT意向性精简70条"

# === Agent ===
agent:
  key: "xiaoaiclaw"           # 对应 MCP create_eval_task 的 agent_type
  display: "XA4.1慢系统"

# === 评分器(MCP evaluators[].name 直接用此名,无需映射)===
# 这些名本身就是平台合法 evaluator name(EVALUATOR_DISPLAY_NAMES 的 key)。
evaluators:
  - "[正式上线]IOT_意向性"

# === 运行参数 ===
run:
  name: ""                    # 空 = 自动
  uid_mode: "manual"          # auto | manual
  uid_count: 3
  mask_uid: "389...||715...||320..."   # 手动模式填
  model: "mify/xiaomi/mimo-v2.5"
  env: "ptr"                  # ptr | p4t | prev
  device: "soundbox_with_screen"
  pass_threshold: 0.8

advanced:
  auto_attribution: false
  stability_test: false

# === 提交后处理(监控走 MCP,导出走 CDP)===
post_submit:
  enabled: true
  download_dir: "~/ai/AgentLoopEval/evaluation_runs"
  extract_dir: "~/ai/AgentLoopEval/evaluation_runs"
  auto_analyze: true
  analyze_skill: "analyze-xiaoaiclaw-eval-results"
  monitor_interval: 300
```

### 常用数据集 ID

| id | 名称 | 条数 |
|---|---|---|
| 317 | [上线]IoT意向性精简70条 | 70 |
| 318 | [上线]IoT查询类精简20条 | 20 |
| 319 | [上线]IoT大盘精简10条 | 10 |
| 320 | [上线]IoT精简100集合 | 100 |

### 常用 Agent key

| key | 显示名 |
|---|---|
| `xiaoaiclaw` | XA4.1慢系统 |
| `xiaoainlp` | XA4.1全链路 |
| `claudecode` | Claude Code |
| `openclaw` | OpenClaw |
| `miclaw` | MiClaw |

### 常用评分器

config 里的 evaluator 名直接可用（= 平台 `EVALUATOR_DISPLAY_NAMES` 的 key）：

| 名称（config 里直接填） | 说明 |
|---|---|
| `[正式上线]IOT_意向性` | 意向性 E2E |
| `[正式上线]IOT_查询类` | 查询类 E2E |
| `[正式上线]IOT_基础功能` | 基础功能 E2E |
| `claw_iot_annotation_check` | 内部名（意向化完成率） |
| `claw_iot_status_check` | 内部名（状态查询完成率） |
| `claw_iot_annotation_check_easy` | 内部名（功能集完成率·简单） |

## 完整工作流示例

**场景**：用默认配置跑 IoT 意向性评测集，提交后等完成 + 自动分析。

```bash
cd ~/.claude/skills/agent-eval-pipeline

# 1. 提交(MCP)
python3 scripts/submit_eval.py --no-confirm
# → ✅ 已提交,task_id=8538
# → 监控页: http://agent-eval.ai.srv/#/runs/8538/monitor

# 2. 监控到完成(MCP)
python3 scripts/monitor.py 8538
#   → MCP 监控 task 8538(每 30s)
#     [18:06:30] 运行中  0/10  (已完成 0)
#     [18:18:12] 已完成  10/10  分数 0.82
#     ✅ 已完成(status=completed)

# 3. 下载导出(CDP,MCP 已确认完成故 --no-wait)
python3 scripts/download_extract.py 8538 --no-wait
# → 打开 monitor 页(下载用): http://agent-eval.ai.srv/#/runs/8538/monitor
# → 跳过等待,直接导出 run 8538
# → 下载 Run-...8538.zip (183820 bytes, 14 chunks)
# → 解压到 ~/ai/AgentLoopEval/evaluation_runs/Run-...8538/
# 📝 请触发分析 skill: /analyze-xiaoaiclaw-eval-results <eval_dir>
# ANALYZE_REQUEST|skill=analyze-xiaoaiclaw-eval-results|eval_dir=...|run_id=8538
# (agent 看到后调 Skill('analyze-xiaoaiclaw-eval-results', ...),由该 skill 写飞书报告)
```

**最终产出**：
- `~/ai/AgentLoopEval/evaluation_runs/Run-...8538.zip` — 平台导出的原始 zip
- `~/ai/AgentLoopEval/evaluation_runs/Run-...8538/所有数据.csv` — 解压后
- 飞书分析报告链接（由 `analyze-xiaoaiclaw-eval-results` 产出）

## CLI 参数一览

| 参数 | 作用 | 示例 |
|---|---|---|
| `--no-confirm` | 跳过默认配置确认 | — |
| `--dataset <id>` | 覆盖 dataset.id | `--dataset 319` |
| `--agent <key>` | 覆盖 agent.key | `--agent openclaw` |
| `--eval "<name>"` | 追加评分器 | `--eval "[正式上线]IOT_查询类"` |
| `--env <env>` | 覆盖 run.env | `--env ptr` |
| `--device <dev>` | 覆盖 run.device | `--device phone` |
| `--model <m>` | 覆盖 run.model | `--model mify/xiaomi/mimo-v2.5-pro` |
| `--name "<n>"` | 覆盖 run.name | `--name "回归-2026-08-19"` |
| `--only 1,3` | 批量只跑指定 task | — |
| `--skip-monitor` | 批量:提交即返回 | — |
| `--skip-analyze` | 不触发分析 | — |
| `--no-wait` | 下载:跳过 CDP 等待 | — |
| `--once` | 监控:只查一次 | — |
| `--interval <sec>` | 监控间隔 | `--interval 60` |
| `--download-dir <path>` | 覆盖下载目录 | `--download-dir /tmp/eval` |

## 错误排查

| 现象 | 原因 | 修复 |
|---|---|---|
| MCP 调用 401/凭证错误 | token 过期或 `~/.claude.json` 未配 | `claude mcp remove agent-eval-mcp` 后重新 `claude mcp add ... -H X-ClawToken:<token>` |
| MCP 调用 500/超时 | agent-eval-mcp server 临时不可用 | 稍后重试；持续失败联系平台同学 |
| `proxy not ready`（下载时） | Chrome 未开远程调试 | `chrome://inspect/#remote-debugging` 勾选 |
| 导出 fetch 一直 pending | 服务端生成 zip 超时（>fetch_timeout 300s） | 调大 `fetch_timeout` 或重试 |
| `读 chunk 失败: no reader` | tab 被关或页面刷新 | 重跑 `download_extract.py` |
| `导出接口返回 500` | 任务未真正完成 / 平台 bug | 用 `monitor.py --once` 复核 status；换 run 验证 |
| 监控一直"运行中" | 后台还在跑 | 调长 `--interval`；浏览器手动看进度 |
| `create_eval_task 未返回 task_id` | 参数问题（agent_type/dataset_id 错） | 核对 config；用 `get_available_datasets` 查数据集 |

## 目录结构

```
agent-eval-pipeline/
├── SKILL.md                  # skill 入口(frontmatter + 流程)
├── GUIDE.md                  # 本文件(用户使用手册)
├── config.yaml               # 用户可改的默认参数
├── scripts/
│   ├── _common.py            # CDP 调用 + config 加载 + CLI 解析(仅 download 用 CDP 部分)
│   ├── _mcp_client.py        # MCP streamable-HTTP 客户端 + 凭证自动发现
│   ├── submit_eval.py        # MCP create_eval_task 提交
│   ├── monitor.py            # MCP get_task 监控(按 task_id)
│   ├── download_extract.py   # CDP 导出下载(fire-and-poll + 逐 chunk)+ 解压 + 触发分析
│   └── batch_submit.py       # 混合串行编排(MCP 提交→MCP 监控→CDP 下载)
└── references/
    ├── page-selectors.md     # DOM/JS 入口(仅下载用)
    └── field-mapping.md      # config → 控件 ID(历史,部分已不适用)
```

## 复用与依赖

- **MCP**：`agent-eval-mcp` server（`scripts/_mcp_client.py` 封装 streamable-HTTP + SSE + preamble 解析 + 凭证自动发现）；
- **CDP Proxy**：复用 `web-access` skill 的 proxy（端口 3456），仅 `download_extract.py` 用；
- **登录态**：提交/监控无需；仅 CDP 下载需 Chrome 已登录 AgentEval 平台；
- **不会修改用户已有 tab**：CDP 下载在自己创建的临时 tab 中进行，下载完立即关闭。

## FAQ

**Q: "分析"步骤到底做了什么？**

`agent-eval-pipeline` 不直接 spawn 跑分析脚本，而是打印一行 `ANALYZE_REQUEST|...`。当前 agent 识别后调 `Skill('analyze-xiaoaiclaw-eval-results', args='<eval_dir>')`（统一分析主干）。该 skill 产出 `analysis_manifest.json` / `analysis_categories.json` / `评测结果简表.csv` / `评测分析报告.md` 并写飞书文档。

之所以"信号 + agent 触发"而不是"脚本直跑"，是因为写飞书文档需要 agent 上下文（要 MCP 工具），纯脚本无法完成。

**Q: 不想自动分析怎么办？**

- 关闭：`post_submit.auto_analyze: false`（配置层）；
- 跳过本次：`download_extract.py --no-analyze`（CLI 层）；
- 跳过批量里的所有任务：`batch_submit.py --skip-analyze`。

**Q: 为什么提交走 MCP 而不走 CDP 表单自动化？**

CDP 表单自动化（选数据集/选 Agent/配评分器/startRun）依赖页面 DOM 结构，平台改版易碎；且多步 assert 任一失败就卡住。MCP `create_eval_task` 一次调用、参数清晰、fire-and-forget，稳定得多。

**Q: 为什么导出下载还走 CDP？**

MCP `get_eval_task_result` 对已完成任务返回 500、运行中 score=null（服务端 bug，暂不可修），取不到全量数据。平台 export 接口（`/runs/<id>/export/excel`）返回完整 zip，但需浏览器登录 cookie，故保留 CDP。

**Q: 下载时为什么用 fire-and-poll + 逐 chunk？**

CDP proxy 的 `Runtime.evaluate` 单次 await 超时 ~30s。服务端生成 zip（大数据集 >30s）和一次读完整 body 都会超时 → HTTP 500。fire-and-poll 把 fetch 放页面后台跑、Python 轮询就绪标志；逐 chunk 把 body 读拆成 N 次秒级 eval。实测 100 条数据集（21MB / 1173 chunks）稳定下载。

**Q: 多个 run 同时跑怎么办？**

MCP 提交/监控天然支持多 task 并行（不同 task_id 各自 `monitor.py`）；CDP 下载串行（每次开一个临时 tab）。

**Q: 我想为不同项目维护多套配置？**

复制 `config.yaml` 为 `config.iot.yaml` / `config.tools.yaml`，调用时通过环境变量 `AGENTEVAL_CONFIG=config.tools.yaml python3 scripts/...`（需小改 `_common.py:CONFIG_PATH` 接受 env override）。
