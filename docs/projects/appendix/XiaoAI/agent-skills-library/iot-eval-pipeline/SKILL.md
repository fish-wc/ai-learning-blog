---
name: iot-eval-pipeline
description: |-
  IoT 评测全流程自动化（Orchestrator batch 模式）：提交评测任务、等待完成、自动导出，然后委托 analyze-xiaoaiclaw-eval-results skill 完成指标汇总+分数分布+问题分类+飞书报告，最后记录到工作日志。
  触发条件（满足任一激活）：
  1. 用户输入 /iot-eval-pipeline 命令；
  2. 用户要求"跑评测"、"提交评测并出报告"、"自动化评测"、"评测全流程"；
  3. 用户要求"生成评测报告"并提供评测目录。
argument-hint: "submit [submit_batch_eval.sh args] [--config <path>] [--no-feishu] [--business-doc-dir <dir>] | report <eval_dir1> [eval_dir2 ...] [--no-feishu] [--business-doc-dir <dir>]"
arguments: [args]
allowed-tools: Bash(python3 *) Bash(bash *) Bash(ls *) Bash(find *) Bash(cat *) Bash(grep *) Bash(curl *) Read Glob Grep
---

## 任务

IoT 评测全流程自动化 Pipeline。支持两种模式：

### 模式 A：submit（提交评测 + 等待 + 出报告）

```
/iot-eval-pipeline submit [submit_batch_eval.sh 参数] [--config <path>] [--no-feishu] [--business-doc-dir <dir>]
```

submit 模式的参数来源优先级：**命令行参数 > 配置文件 > submit_batch_eval.sh 内置默认值**。命令行未指定的参数从配置文件加载；命令行指定了同名参数则覆盖配置文件。`--dataset` 是列表型：命令行一旦指定任意 `--dataset`，则整体覆盖配置文件的 `datasets` 列表（不合并）。

**配置文件**：默认 `${CLAUDE_SKILL_DIR}/config.yaml`（技能原始目录下，项目 `.claude/skills/iot-eval-pipeline` 经软链接引用），可用 `--config <path>` 指定其它路径。文件不存在则按纯命令行透传。配置项与 `submit_batch_eval.sh` 参数一一对应：

| 配置 key | 类型 | 说明 |
|---|---|---|
| `datasets` | 列表 | 评测集列表，每项 `FILE` 或 `FILE:CONFIG`，支持多项；对应多次 `--dataset` |
| `base-model` | 字符串 | 模型名，多个逗号分隔；`all` 用全部可选模型 |
| `device` | 字符串 | 主控设备：car / phone / glasses / tv / soundbox_with_screen |
| `override-config` | 字符串 | 全局 override 配置，被各 dataset 独立配置覆盖 |
| `sequential` | 布尔 | 多任务顺序执行 |
| `no-start-server` | 布尔 | 不启动 batch_server，直连已有服务 |
| `task-name` / `output-base-dir` / `host` / `port` | 字符串 | 同脚本参数；未配置则用脚本默认 |

> 布尔项：命令行出现对应 flag 即 on，否则取配置文件值。`--no-poll` 由 Skill 自动追加，不写入配置。

参数合并由 `scripts/resolve_submit_args.py` 完成（Skill 不自行拼装），最终 argv 透传给 `scripts/submit_batch_eval.sh`，并追加 `--no-poll`。支持脚本的全部能力：

```bash
# 多评测集各自绑定 override 配置 × 多模型（笛卡尔积）
/iot-eval-pipeline submit \
    --dataset resources/data/eval_datasets/iot/iot-claw-check.jsonl:iot_check_override.yaml \
    --dataset resources/data/eval_datasets/iot/iot-claw-dapan.jsonl:iot_check_override.yaml \
    --dataset resources/data/eval_datasets/iot/iot-claw-scene.jsonl:iot_check_override.yaml \
    --base-model "mify/xiaomi/mimo-v2-pro,mify/xiaomi/mimo-v2-omni" \
    --device soundbox_with_screen \
    --sequential

# 多评测集共用全局 override 配置
/iot-eval-pipeline submit \
    --dataset resources/data/eval_datasets/iot/iot-claw-check.jsonl \
    --dataset resources/data/eval_datasets/iot/iot-claw-dapan.jsonl \
    --override-config iot_check_override.yaml \
    --base-model all

# 直连已有 batch_server
/iot-eval-pipeline submit \
    --dataset resources/data/eval_datasets/iot/iot-claw-scene.jsonl:iot_check \
    --base-model "mify/xiaomi/mimo-v2-pro" \
    --no-start-server
```

**submit_batch_eval.sh 支持的参数**（全部可用）：

| 参数 | 说明 |
|------|------|
| `--dataset FILE[:CONFIG]` | 评测集路径，可附带 override 配置（短名自动解析到 `claw_override_config/`）。可多次指定 |
| `--override-config CONFIG` | 全局 override 配置，被各 `--dataset` 独立配置覆盖 |
| `--base-model MODELS` | 模型名，多个用逗号分隔；`all` 使用全部可选模型 |
| `--device DEVICE` | 主控设备：car / phone / glasses / tv / soundbox_with_screen |
| `--task-name PREFIX` | 任务名前缀（默认从数据集文件名推导） |
| `--output-base-dir DIR` | 输出根目录（默认 evaluation_runs） |
| `--no-start-server` | 不启动 batch_server，直连已有服务 |
| `--sequential` | 多任务顺序执行（等前一个完成再提交下一个） |
| `--host HOST` | 服务器地址（默认 127.0.0.1） |
| `--port PORT` | 服务器端口（默认 8009） |

**Skill 自动添加的参数**：`--no-poll`（由 Skill 自行通过 poll_tasks.py 轮询）

**Skill 专有参数**（不透传给脚本，由 `resolve_submit_args.py` 消费）：
- `--config <path>`：指定配置文件路径（默认 `${CLAUDE_SKILL_DIR}/config.yaml`）
- `--no-feishu`：不写入飞书文档，仅终端输出
- `--business-doc-dir <dir>`：透传给 `analyze-xiaoaiclaw-eval-results` skill 的业务流程定义目录

### 模式 B：report（仅从已完成目录生成报告）

```
/iot-eval-pipeline report <eval_dir1> [eval_dir2 ...] [--no-feishu]
```

参数说明：
- `eval_dir`：一个或多个已完成的评测结果目录路径
- `--no-feishu`：不写入飞书文档，仅终端输出

## 步骤

### Step 1: 解析参数

从 `$args` 中解析执行模式和参数。

- 如果首个参数是 `submit`，进入提交模式（Step 2-4）
- 如果首个参数是 `report`，跳转到 Step 5
- 如果参数是目录路径，自动识别为 report 模式
- 识别并提取 `--config <path>`，记录为 `config_path`（如有，默认 `${CLAUDE_SKILL_DIR}/config.yaml`）
- 识别并提取 `--no-feishu`，记录为标志 `no_feishu=true`
- 识别并提取 `--business-doc-dir <dir>`，记录为 `business_doc_dir`（如有）

> `--config` / `--no-feishu` / `--business-doc-dir` 是 Skill 专有参数，不透传给 `submit_batch_eval.sh`；由 Step 2 的 `resolve_submit_args.py` 统一消费剥离。

### Step 2: 提交评测任务（仅 submit 模式）

调用 `scripts/resolve_submit_args.py` 合并配置文件与命令行参数，产出最终 argv（优先级：CLI > 配置文件 > 脚本默认）。该脚本同时把 `--no-feishu` / `--business-doc-dir` 的解析结果打到 stderr 供 Skill 读取（`no_feishu=` / `business_doc_dir=`）。

```bash
FINAL_ARGS=$(python3 ${CLAUDE_SKILL_DIR}/scripts/resolve_submit_args.py \
    --config <config_path> \
    -- <用户传入的 submit_batch_eval.sh 参数，含 --no-feishu/--business-doc-dir>)
```

将 `FINAL_ARGS` 透传给脚本，并追加 `--no-poll`：

```bash
bash scripts/submit_batch_eval.sh ${FINAL_ARGS} --no-poll
```

> `submit_batch_eval.sh` 位于 `AgentLoopEval/scripts/` 下，需在该项目根目录执行（或用绝对路径）。脚本本身会处理 batch_server 的启动（除非用户指定了 `--no-start-server` 或配置文件设了 `no-start-server: true`）。

**解析脚本输出**：从 stdout 中提取所有 `task_id=<N>` 和最终的任务汇总表。记录所有提交成功的 task_id 和对应的 host:port。

### Step 3: 等待评测完成

使用 poll_tasks.py 在后台轮询任务状态：

```bash
python3 ${CLAUDE_SKILL_DIR}/scripts/poll_tasks.py \
    --host 127.0.0.1 --port 8009 \
    --task-ids <id1,id2,...> \
    --interval 30
```

将此命令通过 `run_in_background` 方式运行，收到完成通知后继续。

任务完成后，对每个 task 触发 export：
```bash
curl -sf -X POST "http://127.0.0.1:8009/api/batch/task/action" \
    -H "Content-Type: application/json" \
    -d '{"id": <task_id>, "action": "export"}'
```

### Step 4: 收集评测结果目录

从 poll_tasks.py 的输出 JSON 中提取所有 `task_dir` 路径，作为分析 skill 的输入。

### Step 5: 委托分析 skill

将所有评测目录传递给 `analyze-xiaoaiclaw-eval-results` skill 完成完整的分析和报告输出。

**submit 模式**（eval_dirs 来自 Step 4 的结果目录列表）：

```
Skill('analyze-xiaoaiclaw-eval-results', args='[--business-doc-dir <dir>] <eval_dir1> <eval_dir2> ...')
```

**report 模式**（eval_dirs 来自用户命令行参数）：

```
Skill('analyze-xiaoaiclaw-eval-results', args='[--business-doc-dir <dir>] <eval_dir1> <eval_dir2> ...')
```

该 skill 将自动完成以下全部工作：
1. 读取 review.xlsx 生成横向汇总表格（含指标：任务完成度、步数、token、时延）
2. 扫描目录、提取评测结果、解析 explain
3. 并行指标统计、工具 I/O 规模统计、效率指标统计
4. 分数分布统计
5. 问题分类分析：violations 快速路径 + AI 回退，含轨迹深度验证
6. 回写问题分类到 review.xlsx
7. 输出完整 Markdown 报告到终端
8. 飞书文档 + 飞书表格导出（会通过 AskUserQuestion 询问）

**关于飞书输出的交互处理**：
- 如果用户**未传** `--no-feishu`：分析 skill 询问飞书导出时，**自动确认"是"**（接受创建新文档）
- 如果用户**传了** `--no-feishu`：分析 skill 询问飞书导出时，**拒绝（"否"）**，仅保留终端报告

**关于 `--business-doc-dir`**：
- 如果用户在 pipeline 中传了 `--business-doc-dir <dir>`，在 Skill() args 中直接透传该参数
- 未传则不附加，分析 skill 会按"未提供业务流程定义目录"模式运行，在报告中标注

**容错**：如果分析 skill 执行失败（如分类器宕机、飞书 API 异常），eval 目录保留在磁盘上，可用 `/iot-eval-pipeline report <dirs>` 重新触发分析。

### Step 6: 记录工作日志

分析 skill 执行完毕后，将本次流水线工作记录到工作日志：

```
Skill('worklog', args='summarize')
```

该 skill 回顾本次对话中的工作内容，生成日报摘要写入 `~/.worklog/daily/` 下的当天日志文件。

> worklog 记录失败不影响整体评测流程，如有异常仅做终端提示。

## References

- `[始终]` [config.yaml](config.yaml) — submit 模式默认参数配置（datasets/base-model/device 等）
- `[始终]` [scripts/resolve_submit_args.py](scripts/resolve_submit_args.py) — 配置文件与命令行参数合并（CLI > 配置 > 脚本默认）
- `[始终]` [scripts/poll_tasks.py](scripts/poll_tasks.py) — 批量任务状态轮询脚本

## 重要约束

1. **不要自行拼凑分析报告**：指标汇总、分数分布、问题分类、报告格式化、飞书输出全部委托给 `analyze-xiaoaiclaw-eval-results` skill，禁止在 pipeline 中内联实现这些逻辑。`agent-eval-pipeline` 已有同类反模式警告（见其 Step 7），本 skill 遵循相同原则。
2. **submit 模式**的 batch_server 需要在本机运行。如果连接失败，提示用户先启动服务。
3. **submit_batch_eval.sh 透传时**，始终追加 `--no-poll`（由 Skill 自行通过 poll_tasks.py 轮询）。
4. **多评测目录** `analyze-xiaoaiclaw-eval-results` 原生支持多目录对比分析（其 Step 7），直接将所有目录以空格分隔传入即可。
5. **配置合并必须走 `resolve_submit_args.py`**：禁止在 Skill 中自行读 config.yaml 拼 argv。优先级 CLI > 配置 > 脚本默认；`--dataset` CLI 完全覆盖配置（不合并）；`--no-feishu` / `--business-doc-dir` / `--config` 是 Skill 专有，不进 argv。
