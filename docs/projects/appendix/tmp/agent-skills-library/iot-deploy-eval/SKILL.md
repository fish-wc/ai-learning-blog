---
name: iot-deploy-eval
description: |-
  一键编排：构建指定分支并部署到 ptr 评测环境（xiaoai-claw-iot 预览空间），健康通过后自动提交 IoT 评测全流程（提交→轮询→导出→分析报告→工作日志）。
  本 skill 只做编排与失败短路，部署逻辑委托 claw-iot-deploy，评测逻辑委托 iot-eval-pipeline，不重复实现。
  触发条件（满足任一激活）：
  1. 用户输入 /iot-deploy-eval 命令；
  2. 用户要求"部署并评测"、"部署后跑评测"、"一键部署评测"、"提交代码后自动评测"。
argument-hint: "[<branch>] [--no-feishu]"
arguments: [args]
allowed-tools: Skill Bash(curl:*) Bash(echo:*)
---

## 任务

把"提交代码后部署到测试环境 → 提交评测"串成端到端流水线。部署目标 `xiaoai-claw-iot`（ptr 评测环境，deploy_id 102226），评测默认 `xc_env: ptr`（`orchestrator/config/default.yaml:120`），两者同一被测环境，链路对齐。

## 参数

```
/iot-deploy-eval <branch> [--no-feishu]
```

- `<branch>`：要构建部署的分支名（可选）。未传则默认当前 git 分支。传给 claw-iot-deploy。
- `--no-feishu`：可选，透传给 iot-eval-pipeline，最终报告不写飞书。

## 步骤

### Step 1: 解析参数

从 `$args` 提取 `branch` 和可选的 `--no-feishu` 标志。若未传分支，用当前 git 分支兜底：

```bash
git rev-parse --abbrev-ref HEAD
```

拿到分支名后，在 Step 2 的 confirm gate 里连同解析来源（"用户指定" / "当前分支"）一并展示给用户确认，避免误部署无关分支。`git rev-parse` 失败（不在 git 仓库）才询问用户。

### Step 2: 部署到 ptr 评测环境

委托 claw-iot-deploy skill 执行构建+发布+健康验证：

```
Skill('claw-iot-deploy', args='<branch>')
```

- claw-iot-deploy 内置 confirm gate（共享预览环境，强制确认），**必须保留**，不可绕过。用户确认后继续。
- 等待 MiFlow 构建完成、Matrix 发布完成、健康检查返回 200。

**失败短路**：若构建失败、发布失败或健康检查未通过 → **停止**，不进入 Step 3。报告失败原因和（如适用）已回滚的状态。不提交评测。

### Step 3: 探活本地 batch_server

iot-eval-pipeline 的 config.yaml 是 `no-start-server: true`（直连已有 batch_server，不自行启动）。提交评测前必须确认本地 batch_server 在线：

```bash
curl -sf --max-time 5 "http://127.0.0.1:8009/api/batch/tasks" >/dev/null \
  && echo "batch_server: alive" \
  || echo "batch_server: DOWN"
```

- **alive** → 进入 Step 4。
- **DOWN** → **停止**，提示用户先启动 batch_server（`cd AgentLoopEval && python -m orchestrator.batch_server`），不提交评测。部署已完成（既成事实），不回滚。

### Step 4: 提交评测全流程

委托 iot-eval-pipeline 执行 submit 模式（提交→轮询→导出→分析报告→工作日志）：

```
Skill('iot-eval-pipeline', args='submit [--no-feishu]')
```

- 评测参数从 `${CLAUDE_SKILL_DIR}/../iot-eval-pipeline/config.yaml` 加载（datasets/base-model/device 等已预置 soundbox 配置），无需再传 `--dataset` 等。
- `--no-feishu` 按用户传入决定是否附加。
- iot-eval-pipeline 内部会完成：提交 batch 任务、poll_tasks 轮询、export、委托 analyze-xiaoaiclaw-eval-results 出报告、记录 worklog。

**失败短路**：若评测提交失败或分析 skill 异常 → 报告失败，但**不回滚部署**（部署是既成事实；eval 目录保留可用 `/iot-eval-pipeline report <dirs>` 重试分析）。

### Step 5: 汇总

两端都成功后，简要汇总：部署的 branch+commit+tag、deploy_id、健康状态、评测 task_id 列表、报告产出位置。任一步失败则如实报告失败在哪一步。

## 重要约束

1. **只编排，不重写**：部署逻辑全部走 claw-iot-deploy，评测逻辑全部走 iot-eval-pipeline。禁止在本 skill 内联实现构建/发布/评测/报告逻辑。
2. **confirm gate 不可绕过**：claw-iot-deploy 的部署确认门是共享预览环境的安全机制，必须由用户显式确认后才继续。
3. **失败短路**：deploy 失败 → 不评测；batch_server 探活失败 → 不评测；eval 失败 → 不回滚 deploy。每一步失败都停止并报告，不自动重试或跳过。
4. **分支只传 deploy**：eval 不需要分支/commit，它只认被测环境已是新镜像（ptr）。deploy 健康通过即可触发 eval。
5. **环境对齐前提**：本 skill 假设 `xiaoai-claw-iot` 部署空间 == 评测 `xc_env: ptr` 背后的服务。若部署侧路由变更导致两者分离，需先重新确认环境映射再使用本 skill。
