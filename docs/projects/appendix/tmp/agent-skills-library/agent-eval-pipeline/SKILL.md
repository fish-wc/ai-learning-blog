---
name: agent-eval-pipeline
description: |-
  混合架构提交 AgentEval 平台（http://agent-eval.ai.srv）评测任务：MCP 接管提交（create_eval_task）+ 监控（get_task）+ 数据集发现；CDP 仅保留最终导出 zip 下载。支持串行批量提交多个任务，可选"监控完成 → 导出 → 解压 → 分析"后处理。
  触发条件（满足任一激活）：
  1. 用户输入 /agent-eval-pipeline 命令；
  2. 用户要求"提交评测任务/作业"、"跑评测"、"发起评测"；
  3. 用户要求"批量提交"、"串行跑 N 个评测"、"一个接一个跑"；
  4. 用户描述中同时含"评测集/数据集"+"Agent"等关键词，并期望落地到 AgentEval 平台。
argument-hint: "[--no-confirm] [--dataset 317] [--agent xiaoaiclaw] [--eval '[正式上线]IOT_意向性'] [--only 1,3] [--skip-monitor] [--skip-analyze]"
allowed-tools: Bash(python3 *) Bash(curl *) Read Write
version: 0.2.0
---

# agent-eval-pipeline — AgentEval 评测提交（混合架构 MCP + CDP）

**混合架构**：
- **MCP**（`agent-eval-mcp` server）接管提交（`create_eval_task`）+ 监控（`get_task`）+ 数据集发现（`get_available_datasets`）。提交不开浏览器 tab，不依赖 CDP 表单自动化。
- **CDP** 仅保留最终导出 zip 下载（`download_extract.py`，临时开一个 monitor tab 做 fetch）。因为 MCP 的 `get_eval_task_result` 对已完成任务返回 500、对运行中任务 score=null，无法取全量数据，导出仍需走平台 export 接口。

> 详细使用手册、配置说明、CLI 参数表、错误排查见 `GUIDE.md`。

## 路径约定

> skill 加载时，系统会在上下文中注入：`Base directory for this skill: <path>`（以下用 `$SKILL_DIR` 指代）。
>
> - 配置：`$SKILL_DIR/config.yaml`（用户可改默认值）
> - 脚本：`$SKILL_DIR/scripts/*.py`（MCP 脚本不共享 CDP target；仅 `download_extract.py` 用 CDP）
>
> **所有路径使用 `$SKILL_DIR` 相对路径，禁止硬编码绝对路径。**

## 前置条件

| 条件 | 说明 | 何时需要 |
|---|---|---|
| Python 3.10+ / PyYAML | `pip install pyyaml` | 总是 |
| MCP `agent-eval-mcp` 已装 | `claude mcp add --transport http agent-eval-mcp <url> -H X-ClawToken:<token>`（一次性，凭证写入 `~/.claude.json`，脚本自动读取） | 提交/监控/数据集发现 |
| CDP Proxy（`web-access` skill） | Chrome 已开远程调试，proxy 在 3456 端口 | **仅下载导出时** |
| Chrome 登录态 | 用户 Chrome 已登录 `http://agent-eval.ai.srv` | **仅下载导出时** |

> 提交与监控**不需要** Chrome/CDP；只有"导出 zip 下载"那一步需要浏览器登录态。

## 触发流程

### 1. 启动检查

每次触发时：

1. **读 config**：加载 `$SKILL_DIR/config.yaml`；
2. **打印当前默认配置**（除非传 `--no-confirm`）：
   ```
   📋 当前默认配置（修改请编辑 config.yaml）：
     数据集: [上线]IoT意向性精简70条 (id=317)
     Agent: XA4.1慢系统 (key=xiaoaiclaw)
     评分器: [正式上线]IOT_意向性
     模型/环境/设备: mify/xiaomi/mimo-v2.5 / ptr / soundbox_with_screen
     UID 分配: manual (mask=389...)
     create_user: chenlin6
   确认提交？[y/N]
   ```
3. 若用户回复修改项，临时覆盖 config 后再继续（覆盖规则见 `GUIDE.md`）。

### 2. 提交（MCP `create_eval_task`）

`scripts/submit_eval.py` 调 MCP `create_eval_task`，**fire-and-forget**，返回 `task_id`（= 平台 run_id，即 URL `#/runs/<id>/monitor` 的 id）。

| 参数 | 来源 |
|---|---|
| `agent_type` | `config.agent.key` |
| `dataset_id` | `config.dataset.id` |
| `model_id` | `config.run.model` |
| `agent_config` | `{env, device, model, pass_threshold, concurrency (config.mcp.concurrency), mask_uid, uid_mode}`（手动模式带 mask_uid）；`run.skill_env_id` 非空时追加 `skillOverrideId`（skill 环境ID，`agent_type=xiaoaiclaw_skill` 必填，缺省平台报「小爱skill评测必须提供 skillOverrideId」） |
| `evaluators` | `config.evaluators` → `[{name, weight:1.0}]` |
| `dataset_version_num` | `config.dataset.version_num`（可选） |

> **评分器名直接用 config 里的名**：这些名（如 `[正式上线]IOT_意向性`）本身就是平台合法 evaluator name（`EVALUATOR_DISPLAY_NAMES` 的 key，key==value），**无需显示名→内部名映射**。

### 3. 监控运行状态（MCP `get_task`）

`scripts/monitor.py <task_id>` 通过 MCP `get_task` 按 `config.mcp.create_user` 过滤本人最近任务（平台共享，需缩小范围），本地筛 `task_id`，轮询到完成。

```bash
python3 scripts/monitor.py <task_id>            # 持续轮询（默认 30s）
python3 scripts/monitor.py <task_id> --once     # 只查一次
python3 scripts/monitor.py <task_id> --interval 60
```

完成判定：`status ∈ {completed, failed, cancelled}` 或 `progress` 的 `done/total` 中 done≥total。

> 注意：`completed_cases` 字段不可靠（已完成也可能显示 0）；以 `status` + `progress` 为准。

### 4. 提交后处理：导出 + 解压 + 分析（CDP 下载）

`scripts/download_extract.py <run_id> [--no-wait]` 一步完成"开 monitor tab → 导出 → 解压"。

> **⚠️ 强制约束：解压完成后，agent 必须立即调用 `Skill('analyze-xiaoaiclaw-eval-results', args='<eval_dir>')`，禁止自行拼凑分析报告。**

```bash
# 混合架构推荐用法（MCP 已确认完成时传 --no-wait 跳过 CDP 等待）
python3 scripts/download_extract.py 8538 --no-wait
python3 scripts/download_extract.py 8538 --no-wait --no-analyze   # 不触发分析
python3 scripts/download_extract.py 8538 --download-dir /tmp/eval

# 遗留用法（直接给一个已在 monitor 页的 tab）
python3 scripts/download_extract.py --target <targetId> --run 8538
```

行为：
1. 按 `run_id` 开一个 monitor 页 tab（`#/runs/<id>/monitor`），等 SPA + `API` 全局就绪；
2. （`--no-wait` 未传时）CDP 轮询监控页到完成；传了则跳过（MCP 已确认完成时用）；
3. **fire-and-poll 导出**：在页面后台 `fetch(API + '/runs/<id>/export/excel', {credentials:'include'})`，存 promise 到 `window`，Python 轮询就绪状态——规避 CDP proxy ~30s await 超时（服务端生成 zip 可能 >30s）；
4. **逐 chunk 读 body**：每次 `reader.read()` 一个 chunk（~16KB）回传 base64——规避一次读完整 body 超时；
5. 拼装写盘 → `zipfile` 解压到 `post_submit.extract_dir`；
6. 若 `post_submit.auto_analyze=true`，打印：
   ```
   📝 请触发分析 skill: /analyze-xiaoaiclaw-eval-results <eval_dir>
   ANALYZE_REQUEST|skill=analyze-xiaoaiclaw-eval-results|eval_dir=<path>|run_id=<id>|csv=<path>
   ```
   **这是强制信号，不是建议。** agent 必须调用 `Skill('analyze-xiaoaiclaw-eval-results', args='<eval_dir>')`。

**为什么导出走 CDP 而不走 MCP？** MCP 的 `get_eval_task_result` 对已完成任务返回 500、对运行中任务 score=null（服务端 bug，暂不可修），无法取全量评测数据；平台 export 接口（`/runs/<id>/export/excel`）返回完整 zip，但需要浏览器 origin + 登录 cookie 才能 fetch，故保留 CDP。

**为什么 fire-and-poll？** 实测 CDP proxy 的 `Runtime.evaluate` 单次 await 超时 ~30s（`sleep45s` → HTTP 500）。export zip 有两个慢点：① 服务端生成 zip（大数据集 >30s 才发 header）；② 一次读完整 body。两者都不能在单次 eval 里 await。fire-and-poll 把 fetch 放页面 event loop 后台跑、Python 只轮询就绪标志；逐 chunk 把 body 读拆成 N 次秒级 eval。全程无单次 eval >30s。

`post_submit` 配置：

| 字段 | 默认 | 作用 |
|---|---|---|
| `enabled` | `true` | 总开关 |
| `download_dir` | `~/ai/AgentLoopEval/evaluation_runs` | zip 落地目录 |
| `extract_dir` | `~/ai/AgentLoopEval/evaluation_runs` | 解压目录 |
| `auto_analyze` | `true` | 解压后是否触发分析 skill |
| `analyze_skill` | `analyze-xiaoaiclaw-eval-results` | 分析 skill 名（统一主干） |
| `monitor_interval` | `300` | CDP 等待完成的轮询间隔（秒） |

### 5. 批量串行提交（混合架构）

`scripts/batch_submit.py` 读 `config.batch.tasks`，按顺序逐个：**MCP 提交 → MCP 监控完成 → CDP 下载导出 → 解压 → 触发分析**，上一个跑完才开下一个。

```bash
python3 scripts/batch_submit.py                    # 询问确认
python3 scripts/batch_submit.py --no-confirm       # 跳过确认
python3 scripts/batch_submit.py --only 1,3          # 只跑第 1、3 个
python3 scripts/batch_submit.py --skip-analyze      # 不调分析
python3 scripts/batch_submit.py --skip-monitor      # 提交即返回(不监控不下载)
```

`config.yaml` 的 `batch` 段示例见 `GUIDE.md`。每项 task 可覆盖 `dataset` / `agent` / `evaluators` / `run` / `advanced`；不填的字段继承顶部默认。

### 6. agent 集成点

| 场景 | 行为 |
|---|---|
| 启动 | agent 读 `config.yaml` 打印默认，询问用户确认 |
| 运行中 | agent 监控 stdout，遇到 `ANALYZE_REQUEST` 行后调 `Skill('analyze-xiaoaiclaw-eval-results', args=eval_dir)` |
| 失败 | MCP 调用失败打印错误；CDP 下载失败保留 tab 截屏给用户接管 |
| 完成 | 打印 task_id 列表 + eval_dir。**然后必须**调 `Skill('analyze-xiaoaiclaw-eval-results', args=eval_dir)`，不可跳过 |

### 7. 反模式（Anti-Patterns）

| 反模式 | 后果 | 正确做法 |
|---|---|---|
| 传 `--no-analyze` 然后忘记手动调分析 skill | ANALYZE_REQUEST 被跳过，分析链断开 | 默认不传 `--no-analyze`；必须跳过时环境恢复后第一时间补调 `Skill('analyze-xiaoaiclaw-eval-results', args=eval_dir)` |
| 把 eval pipeline 的"完成"理解为"所有后处理已做完" | 下载+解压是前半段，分析是后半段，不可拆分 | 只有 `Skill('analyze-xiaoaiclaw-eval-results', ...)` 返回后才算 pipeline 完成 |
| 下载时忘记传 `--no-wait`（MCP 已确认完成） | CDP 重复等待，多耗几分钟 | MCP monitor 确认 completed 后，`download_run` 传 `no_wait=True`（batch_submit 已自动处理） |

**简单记忆规则：`download_extract.py` 输出里出现 `ANALYZE_REQUEST` 或 `最终评测目录` 时，下一步永远是 `Skill('analyze-xiaoaiclaw-eval-results', args=eval_dir)`——没有例外。**

## CLI 参数覆盖

| 参数 | 作用 | 示例 |
|---|---|---|
| `--no-confirm` | 跳过默认配置二次确认 | — |
| `--dataset <id>` | 覆盖 dataset.id | `--dataset 319` |
| `--agent <key>` | 覆盖 agent.key | `--agent openclaw` |
| `--eval "<name>"` | 追加评分器 | `--eval "[正式上线]IOT_查询类"` |
| `--env <env>` | 覆盖 env | `--env ptr` |
| `--device <dev>` | 覆盖 device | `--device phone` |
| `--model <m>` | 覆盖 model | `--model mify/xiaomi/mimo-v2.5-pro` |
| `--name "<n>"` | 覆盖 run.name | `--name "回归-2026-08-19"` |
| `--only 1,3` | 批量只跑指定 task | — |
| `--skip-monitor` | 批量:提交即返回 | — |
| `--skip-analyze` | 不触发分析 | — |
| `--no-wait` | 下载:跳过 CDP 等待(MCP 已确认完成时用) | — |

## 错误处理

- **MCP 调用失败**（401/500/超时）：检查 `~/.claude.json` 的 `agent-eval-mcp` 凭证（url/token）；token 可能过期，用 `claude mcp remove` + `claude mcp add` 重装。
- **CDP Proxy 未连接**（仅下载时）：调 `web-access` 的 `check-deps.mjs`，引导开 Chrome 远程调试。
- **导出 fetch 一直 pending**：服务端生成 zip 超时（`fetch_timeout` 默认 300s），调大或重试。
- **读 chunk 失败 `no reader`**：tab 被关或页面刷新导致 `window._evR` 丢失，重跑下载。

## 关键 DOM 入口（仅 download_extract 用）

```js
// export 接口(同源,带 cookie)
fetch((typeof API !== 'undefined' ? API : '/api') + '/runs/<id>/export/excel', {credentials:'include'})
```

## 复用与依赖

- **MCP**：`agent-eval-mcp` server（`scripts/_mcp_client.py` 封装 streamable-HTTP + SSE + 凭证自动发现）；
- **CDP Proxy**：复用 `web-access` skill 的 proxy（端口 3456），仅 `download_extract.py` 用；
- **登录态**：提交/监控无需；仅 CDP 下载需 Chrome 已登录 AgentEval 平台。
