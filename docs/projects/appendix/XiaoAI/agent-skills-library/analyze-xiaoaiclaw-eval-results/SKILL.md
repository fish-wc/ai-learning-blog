---
name: analyze-xiaoaiclaw-eval-results
description: |-
  统一分析 xiaoaiclaw IoT 慢系统评测结果。兼容两种输入格式：
  1) cases 目录下每个 case 目录包含 record.json、trajectory.json、raw.json（可选 review.xlsx）；
  2) 所有数据.csv（可选 汇总指标.csv，cases 目录下可选 eval_result.json、trajectory.json）。
  输出统一标准的中文 Markdown 分析报告、问题分类、轨迹/并行/效率指标和可审计中间产物。
  review.xlsx 仅作为可选的人工分类回写目标；没有 review.xlsx 时仍输出完整报告和评测结果分类.csv。
  支持 --business-doc-dir、--feishu/--no-feishu、--no-writeback 等参数指令和多目录横向对比（详见 SKILL.md「参数」一节）。
argument-hint: "<eval-dir>... [--business-doc-dir <dir>] [--feishu|--no-feishu] [--feishu-folder <token|名称>] [--feishu-doc <doc_token>] [--no-sheet] [--no-writeback] [--full-score <value>] [--detail-sheet <name>] [--model-name <name>] [--report-name <name>]"
allowed-tools: Bash(python3 *) Bash(ls *) Bash(wc *) Bash(cp *) Bash(find *) Bash(feishu *) Read Glob Grep mcp__feishu-mcp-pro__doc_create mcp__feishu-mcp-pro__doc_append mcp__feishu-mcp-pro__doc_rename mcp__feishu-mcp-pro__drive_info mcp__feishu-mcp-pro__drive_list mcp__feishu-mcp-pro__drive_mkdir mcp__feishu-mcp-pro__drive_move mcp__feishu-mcp-pro__drive_delete AskUserQuestion
---

## 任务

分析一个或多个 IoT 慢系统评测结果目录，输出统一标准的结构化中文报告。

本技能是正式分析主干，兼容以下两种输入：

### A. 原生 Case JSON 格式

```text
<eval_dir>/
├── config.yaml
├── review.xlsx                 # 可选；用于汇总和回写
└── cases/
    └── <case_id>/
        ├── record.json
        ├── trajectory.json
        ├── raw.json
        └── ...
```

### B. CSV 导出格式

```text
<eval_dir>/
├── 所有数据.csv                # 必需
├── 汇总指标.csv                # 可选
└── cases/
    └── <case_id>/
        ├── eval_result.json     # 可选
        └── trajectory.json      # 可选
```

> `review.xlsx` 是可选的分类回写目标，不是完整报告的必要输入。CSV 格式没有
> `review.xlsx` 时，不得降级成只有简表的“评测简报”，仍必须输出完整 Markdown 报告。

## 参数

本技能通过 slash command 调用，所有参数从 `$ARGUMENTS` 解析。参数可任意顺序出现，支持 `--flag value` 与 `--flag=value` 两种写法；未识别的 flag 不中断分析，记录到“数据源与分析边界”即可。

### 位置参数与核心 flag

| 参数 | 必需 | 类型 | 默认 | 说明 |
|------|:----:|------|------|------|
| `<eval-dir>...` | 是 | 路径（≥1） | — | 一个或多个评测结果目录，支持原生 Case JSON 与 CSV 导出两种格式 |
| `--business-doc-dir <dir>` | 否 | 路径 | 无 | 业务流程定义目录；未提供时业务结论受限（见“分析边界”） |

### 行为 flag

| flag | 作用 | 默认行为 |
|------|------|----------|
| `--feishu` | 直接写入飞书，跳过第 12 步的“是否写入飞书”确认 | 不传则在第 12 步询问 |
| `--no-feishu` | 跳过飞书输出且不询问 | — |
| `--feishu-folder <token\|名称>` | 飞书目标文件夹 token 或可解析名称 | “评测报告”文件夹（token `A6CNft186lGrQEdZbmzcrtwdnug`） |
| `--feishu-doc <doc_token>` | 追加到已有飞书文档而非新建；隐含 `--feishu` | 新建文档 |
| `--no-sheet` | 配合 `--feishu`：只写文档，不生成飞书表格 | 同时生成文档 + 表格 |
| `--no-writeback` | 跳过 `review.xlsx` 回写（只读分析模式）；仍输出 `评测结果分类.csv` | `review.xlsx` 存在则回写 |
| `--full-score <value>` | 覆盖满分分数值（回写与分数分布用） | 从数据自动识别 |
| `--detail-sheet <name>` | 指定 `review.xlsx` detail sheet | 行数最多的 `detail_*` sheet |
| `--model-name <name>` | 覆盖报告标题与基本信息中的模型名 | 从目录名/配置推断 |
| `--report-name <name>` | 覆盖本地报告文件名前缀 | `评测分析报告` |

### 解析规则

1. `--business-doc-dir <dir>` 之后的下一个 token 是业务目录；其余非 flag token 为 `eval_dirs`。
2. **无参数守则**：`$ARGUMENTS` 为空或解析后 `eval_dirs` 为空时，**立即停止**，不得扫描文件系统、不得猜测或拼接路径、不得读取任何评测数据、不得进入后续任何步骤。必须调用 `AskUserQuestion` 工具提示用户输入至少一个评测目录路径——问题文本明确写"未检测到评测目录参数，请提供要分析的评测结果目录绝对路径（可多个，用空格分隔）"，header 为"评测目录"；选项至少包含"手动输入路径（推荐）"与"扫描常见位置列出候选目录"两个，由用户选择是手动填写还是先扫描 `~/下载`、`evaluation_runs` 等位置；用户给出有效路径并经存在性校验通过后，才继续第 3 步及之后的主流程。在拿到有效路径前禁止执行任何与评测数据相关的 Bash 命令。
3. 位置参数中的占位哨兵 `无` / `none` / `-` 一律忽略（兼容“未提供业务目录”的写法），不计入 `eval_dirs`，但报告须如实记录未提供业务目录。
4. 提供 `--business-doc-dir` 但目录不存在时停止，提示修正路径。
5. `--feishu` 与 `--no-feishu` 互斥；同时出现以 `--no-feishu` 为准。
6. `--feishu-doc` 隐含 `--feishu`；`--no-sheet` 仅在飞书输出开启时生效。
7. `--no-writeback` 不影响 `评测结果分类.csv` / `analysis_categories.json` 的产出，只跳过 Excel 回写。
8. 未提供 `--business-doc-dir` 时继续分析，报告“业务规范覆盖情况”写明未提供，且不得对业务流程定义是否合理、矛盾或遗漏下强结论。

### 调用示例

```bash
# 最小：单目录，无业务目录，飞书在第 12 步询问
/analyze-xiaoaiclaw-eval-results /home/cl/下载/Run-IoT查询扩展场景评测集-0805_1550_6655

# 多目录横向对比 + 业务目录
/analyze-xiaoaiclaw-eval-results --business-doc-dir /path/to/iot-spec dirA dirB

# 直出飞书、跳过确认、指定文件夹，不回写 review.xlsx
/analyze-xiaoaiclaw-eval-results --feishu --feishu-folder 评测报告 --no-writeback dirA

# 追加到已有飞书文档
/analyze-xiaoaiclaw-eval-results --feishu-doc T9j5dybbCoB7GWxzbxIc3QBNnJg dirA

# 显式声明无业务目录（等价于不传 flag，哨兵被忽略）
/analyze-xiaoaiclaw-eval-results 无 /home/cl/下载/Run-...0805_1550_6655
```

## 先读哪些资料

按任务阶段读取 reference，避免把所有细节都塞进主流程：

| 阶段 | 必读/按需 | 文件 | 用途 |
|------|-----------|------|------|
| 全流程 | 必读 | [references/analysis-procedure.md](references/analysis-procedure.md) | 输入识别、适配、统计、回写和缓存流程 |
| 分类验证 | 必读 | [references/case-analysis-and-verification.md](references/case-analysis-and-verification.md) | 非满分 case 分类、一级归因、验证 checklist、典型案例规则 |
| 分类标准 | 必读 | [references/iot-eval-category-standard.md](references/iot-eval-category-standard.md) | 固定二级分类集、umbrella 子类提升、ParallelSplit 等标准 |
| 报告/飞书 | 需要输出报告或飞书时读 | [references/report-output-and-feishu.md](references/report-output-and-feishu.md) | 统一 Markdown 报告、多目录对比、飞书输出 |
| IoT 规则 | 提供业务目录或需复核 IoT 流程时读 | [references/iot-control-rules.md](references/iot-control-rules.md) | 通用 IoT 流程规则补充；业务目录内容优先于本文件 |
| 脚本索引 | 需要运行脚本时读 | [scripts/README.md](scripts/README.md) | 脚本职责、命令和输出 |

## 统一输入适配原则

1. 先用 `scripts/input_adapter.py` 自动识别目录格式。
2. 两种输入都归一为统一 case 模型，至少包含：
   - `case_id/request_id`
   - `query`
   - `status`
   - `score`
   - `criteria/evaluators`
   - `reasoning`
   - `violations`
   - `trajectory_summary`
   - `evidence_sources`
3. CSV 格式默认生成 `<eval_dir>/.analysis_compat/` 兼容目录，供第一技能已有的 trajectory、并行、效率和工具 I/O 脚本复用。
   - 适配成功后，manifest 中的 `analysis_root` 与 `compat_eval_dir` 都指向该兼容目录；
   - 后续确定性统计脚本统一使用 `analysis_root`，不要直接把原始 CSV 目录当作 cases 目录读取。
4. 兼容目录是派生数据，不得修改原始 `所有数据.csv`、`汇总指标.csv`、`cases/`。
5. 适配器不生成假的 `review.xlsx`。
6. 缺失 `汇总指标.csv` 时，不得跳过问题分类；应使用 `所有数据.csv` 的逐 case 字段重算可用聚合指标。
7. 原始 evaluator 分类必须同时保留：
   - `raw_category`
   - `normalized_category`
   - `category_label`
8. 分类必须区分：
   - `primary_category`：每个问题 case 一个主分类，用于不重复计数；
   - `secondary_categories`：允许多标签，用于保留共因和问题命中分布。

## 主流程

### 0. 解析参数与准备

1. 按「参数」一节解析 `$ARGUMENTS`：识别 `--business-doc-dir <dir>` 与各行为 flag（`--feishu`/`--no-feishu`/`--feishu-folder`/`--feishu-doc`/`--no-sheet`/`--no-writeback`/`--full-score`/`--detail-sheet`/`--model-name`/`--report-name`），其余非 flag token 为 `eval_dirs`；忽略 `无`/`none`/`-` 哨兵。把解析结果（业务目录、eval_dirs、各 flag 原值）记入报告“数据源与分析边界”，供审计追溯；后续步骤按这些 flag 行为执行。
2. 先判断 `eval_dirs` 是否为空：为空时按「解析规则」第 2 条「无参数守则」执行——立即用 `AskUserQuestion` 提示用户输入评测目录路径，不得扫描文件系统或猜测路径，在拿到并校验通过有效路径前不进入第 3 步及之后任何步骤。非空时再校验每个 `eval_dir` 存在，不存在的目录同样停止并提示用户修正路径。
3. 运行输入适配器：

```bash
python3 "$SKILL_DIR/scripts/input_adapter.py" "<eval_dir>"
```

4. 检查 `<eval_dir>/analysis_manifest.json`：
   - `source_format`
   - `analysis_root`
   - `compat_eval_dir`
   - `data_quality`
   - `summary_metrics`
5. 如果提供 `business_doc_dir`，校验目录存在并加载业务规范包；否则报告中标注业务分析边界。
6. 对每个目录记录：
   - 是否存在 `review.xlsx`
   - 是否存在 `所有数据.csv`
   - 是否存在 `汇总指标.csv`
   - `raw.json/annotation` 是否可用
   - trajectory 是否可用
   - evaluator result 是否可用

### 1. 读取业务规范包

提供 `business_doc_dir` 时：

1. 主文档优先级：`SKILL.md` → `README.md` → 目录下其他 Markdown。
2. 如存在 `references/`，按需读取工具规格、准入判定、核心流程、评分/验收标准等文件。
3. 整理：
   - 主文档路径、标题/版本
   - 已读取 references
   - 核心流程步骤
   - hard rules / 禁止项
   - 工具调用时机与参数约束
   - 最终回复和交互规则
4. 无业务目录时可以做基于 evaluator explanation、trajectory 和 agent_output 的分析，但不得强判业务流程定义本身的问题。

### 2. 读取统一数据

优先读取：

```text
<eval_dir>/normalized_eval.json
<eval_dir>/analysis_manifest.json
```

逐 case 至少确认：

```text
request_id
query
status
score
agent_output/final_reply
criteria/evaluators
violations/reasoning
trajectory_summary
error_message/stop_reason
evidence_sources
```

对于 CSV 格式：

- evaluator 列动态发现 `<评测器名>_score` / `<评测器名>_explanation`；
- explanation JSON 优先解析 `data.outputs`，其次 `outputs`，最后保留原文；
- trajectory 优先读取 `cases/<case_id>/trajectory.json`，缺失时解析 CSV 内嵌 trajectory；
- `eval_result.json` 可作为 CSV 的结构补充；
- explanation 解析失败不得中断全量分析，要在“评测器健康检查”中记录。

### 3. 汇总统计

每个目录先完成：

1. 总 case 数；
2. completed / failed / unscored；
3. 已评分 case 数；
4. 分数分布；
5. 平均分、median、P95（如可用）；
6. 平均步数、轮次、工具调用数；
7. 平均端到端时延、首步时延；
8. 输入/输出/总 token；
9. evaluator 覆盖率；
10. trajectory 解析覆盖率；
11. 流程中断 case 数与占比（`analysis_manifest.json.flow_interruption_summary`）；
12. 过滤流程中断后的分数分布与平均分/满分率/零分率（`summary_metrics_excluding_interruption`）。

平均分分母必须是已评分 case，而不是总 case。

完成度/质量指标（平均分、满分率、零分率、bad 率、问题分类占比）以**过滤流程中断后**的口径为主；资源/性能指标（步数、轮次、token、时延、并行、效率）保持全量口径。

分数桶统一为：

```text
满分
非满分-已评分
未评分
Pipeline 失败
```

失败 case 不得被强制转换为 0 分。

### 4. 运行确定性统计脚本

对每个目录：

```bash
# 目录级可审计预提取；CSV 格式使用 compat_eval_dir
python3 "$SKILL_DIR/scripts/review_xlsx_utils.py" pre-extract "<analysis_root>" \
  --output "<eval_dir>/pre_extracted_cases.json"

# 统一输出辅助明细简表；不依赖 review.xlsx
python3 "$SKILL_DIR/scripts/export_eval_summary_csv.py" \
  --normalized "<eval_dir>/normalized_eval.json" \
  --output "<eval_dir>/评测结果简表.csv"

# 并行指标：必须读取原始 trajectory 的 assistant toolCall 分组
python3 "$SKILL_DIR/scripts/analyze_parallel_metrics.py" "<analysis_root>" \
  --output "<eval_dir>/parallel_metrics.json" \
  --case-csv "<eval_dir>/parallel_metrics_cases.csv"

# IoT 效率指标
python3 "$SKILL_DIR/scripts/iot_efficiency_metrics.py" "<analysis_root>" \
  --json "<eval_dir>/efficiency_metrics.json"

# 工具 I/O
python3 "$SKILL_DIR/scripts/tool_io_char_stats.py" "<analysis_root>" \
  --json "<eval_dir>/tool_io_summary.json" \
  --csv "<eval_dir>/tool_io_calls.csv"
```

脚本失败时不中断主报告，但必须写入：

```text
指标不可用
失败脚本
错误原因
是否使用回退口径
```

### 5. 分析非满分、未评分和失败 case

1. 分数低于满分的 case 进入问题分类。
2. 未评分和 Pipeline 失败 case 单独进入“未评分/失败 Case 分析”。
3. 有 evaluator 原生 `violations` 时：
   - 保留 raw label；
   - 使用仓库 taxonomy 归一；
   - 仍需用 trajectory 抽样验证。
4. 无 violations 时，结合：
   - reasoning；
   - agent_output；
   - trajectory_summary；
   - 业务规范包；
   - evaluator 规则；
   进行人工归纳。
5. 无 violations 场景的非满分 case 分类，标准入口是 `scripts/classify_pipeline.py`（替代旧的 `classify_cases.py` 逐 tag 匹配路径）：

```bash
python3 "$SKILL_DIR/scripts/classify_pipeline.py" \
  "<eval_dir>/normalized_eval.json" "<eval_dir>/analysis_categories.json" \
  --parallel-metrics "<eval_dir>/parallel_metrics.json" \
  [--llm | --no-llm] [--model mimo-v2.5-pro] [--workers 4] [--full-score v]
```

   流水线分层：L0 硬前置（skill_loaded/flow_interruption）→ L1 信号检测（detector 无条件运行，确定性命中直接定主分类；评测器 tag 仅作佐证）→ L2 LLM 结构化分类（`classify_cases_llm.py`，taxonomy 约束 + evidence_quote 逐字校验；LLM 不可用或 `--no-llm` 时回退 tag 分类）→ L3 置信度与分歧复核队列。回归基线：`python3 "$SKILL_DIR/scripts/test_classification_fixtures.py"`（golden fixtures 全绿后才允许改动 detector/prompt）。
6. `429`、超时、服务异常等问题，优先归为运行环境或 Pipeline 问题；轨迹以 toolResult 结尾的 case 先核对 `flow_interruption` flag——已标记的归入流程中断（框架问题，见第 5 步第 8 条），未标记的按运行环境/Pipeline 处理。
7. CSV 格式没有 `raw.json/annotation` 时，不得仅凭 evaluator explanation 强判 Case 数据问题或业务流程定义问题。
8. `flow_interruption=True` 的 case（流程中断：模型调用非 RequestUserInfo 工具后无后续动作）不进入常规问题分类；单独进入“流程中断分析”，并参与指标影响计算。

### 6. 判定一级归因

按以下优先级，避免把非 Agent 问题误算给 Agent：

1. `运行环境问题`
2. `框架问题`
3. `Case数据问题`
4. `评测器问题`
5. `Agent执行问题`
6. `Prompt/业务策略缺口`
7. `业务流程定义问题`
8. `待人工复核`

每个 case 只选择一个 `primary_attribution`；共因写入证据摘要和 `secondary_categories`。

### 7. 主分类与多标签分类

> **硬前置规则（先于一切分类与 severity 排序）**：轨迹未加载 iot-control 技能（`trajectory_summary.skill_loaded=False`；加载信号＝`skill_read` 工具调用 name 含 `iot-control`，或 `read` 工具调用路径含 `iot-control/SKILL.md`——路径参数兼容 path/file_path/filePath/file/filename 多种键名）的 case，主分类一律 `SkillRoutingError`、一级归因固定 `框架问题`，不再叠加其他问题标签（如 MissingHighConf、Hallucination-Status、NoToolCall、WrongSkill）；`secondary_categories` 置空，评测器原始 labels 保留在 `raw_violation_categories` 供审计。详见 `references/iot-eval-category-standard.md` §4.1。

报告必须同时输出两种口径：

#### 7.1 主问题分类分布

每个 case 只计入一个主分类，分母为已评分问题 case 数（**已过滤流程中断 case**；中断 case 单独在“流程中断分析”中统计，不重复计入问题分类）。

#### 7.2 问题命中分布

保留所有 evaluator violations 和人工补充标签。同一个 case 可以同时命中多个分类，因此各分类数量之和可能超过问题 case 总数。

每个分类必须包含：

- case 数；
- 占比及分母；
- 分数范围；
- 典型表现；
- 评测器推理摘要（从 `reasoning`/`explain` 提取 1-2 句核心判断原文）；
- 代表 case；
- 证据摘要；
- 一级归因；
- 建议 Owner；
- 验证状态；
- 置信度；
- 是否需人工复核。

### 8. 代表 Case 轨迹验证

只对报告展示的代表 case 和少量矛盾样例做验证，不输出全量逐 case 明细。

优先使用：

```text
pre_extracted_cases.json.trajectory_summary
```

必要时读取完整 trajectory。

至少验证：

| 分类 | 验证项 |
|---|---|
| NoToolCall / 未调用 IoT 工具 | 是否确实没有 IoT 相关工具（has_iot_tool=False） |
| WrongDevice | 设备/位置/品类是否与 query 匹配 |
| Hallucination-Status | final_reply 是否与工具返回一致 |
| NoEffectiveExec / 无有效执行 | 是否非查询类 case 且未调用 IoTAgent（iotagent_calls 空、has_iot_tool=True） |
| MissingHighConf / RecallMissing | 是否有 IoTAgent 调用且期望设备遗漏（无 IoTAgent 归 NoEffectiveExec） |
| OverRecall / RecallBoundary | 是否查询或控制了范围外设备 |
| QueryCheck-ControlDeviceMismatch | 实际控制设备是否符合标注/用户意图 |
| QueryCheck-ControlIntentMismatch | refined_request 是否偏离用户控制意图 |
| ParallelSplit | 从 parallel_metrics 的 stage split 信号验证 |
| EnvFailure | 工具结果或 error_message 是否体现环境失败 |

没有 raw/annotation 的 CSV case，验证状态应降低为：

```text
未验证: 缺少独立业务标注
```

### 9. 统一报告输出

每个目录输出完整 Markdown 报告，至少包含：

```text
0. 数据源与分析边界
1. 评测基本信息
2. 业务规范覆盖情况
3. 评测结果总览
4. 分数分布
5. 并行执行指标
6. 工具入参/出参规模
7. IoT 效率指标
8. 一级归因分布
9. 流程中断分析
10. 二级问题分类分布
11. 各分类代表 Case
12. 未评分/失败 Case 分析
13. 评测器健康检查
14. 分歧复核队列
15. 数据质量与业务流程风险
16. 关键结论与改进建议
17. 产物清单
```

报告必须写明：

- 输入格式；
- 数据源文件；
- 缺失文件和字段；
- 是否存在 `review.xlsx`；
- 是否执行回写；
- token 计算口径；
- 指标脚本是否失败或回退；
- 问题命中分布是多标签统计；
- 流程中断 case 的占比与对整体指标的影响（过滤口径说明）；
- 分类来源分布（`analysis_categories.json` 的 `metadata.classification_source_counts`：hard_front/detector/detector_semi/llm/tag_fallback/conflict_review）；
- 「评测器健康检查」节须含漂移指标（`metadata.drift`：LLM 分类数、new_pattern 数与占比、new_pattern 清单）——new_pattern 占比异常升高说明 taxonomy 需要扩充；
- 「分歧复核队列」节须逐条列出 `metadata.review_queue` 中的 case（case_id、主分类、分类来源、冲突类型 `conflict.type`、入队原因）——信号↔评测器冲突（含 EvaluatorTooStrict 候选）与半确定信号提升的 case 100% 入队，不得静默。

### 10. review.xlsx 回写和 CSV 替代产物

> 传入 `--no-writeback` 时跳过本节 Excel 回写，直接走“没有 review.xlsx”分支的 CSV 替代产物，并在报告中标注“回写：已通过 --no-writeback 跳过”。`--full-score` / `--detail-sheet` 透传给回写脚本。

#### 有 review.xlsx 且未跳过回写

1. 报告和分类确认后再回写；
2. 首次写回前备份为 `<eval_dir>/review.xlsx.bak`；
3. 使用：

```bash
python3 "$SKILL_DIR/scripts/review_xlsx_utils.py" write-analysis \
  "<eval_dir>" "<eval_dir>/analysis_categories.json" <full_score_value>
```

#### 没有 review.xlsx

不得执行 review 写回，也不得创建伪造的 `review.xlsx`。应输出：

```text
<eval_dir>/评测分析报告.md
<eval_dir>/评测结果简表.csv
<eval_dir>/评测结果分类.csv
<eval_dir>/analysis_categories.json
<eval_dir>/analysis_manifest.json
```

分类 JSON 确认后可用：

```bash
python3 "$SKILL_DIR/scripts/export_analysis_categories.py" \
  --normalized "<eval_dir>/normalized_eval.json" \
  --analysis "<eval_dir>/analysis_categories.json" \
  --output "<eval_dir>/评测结果分类.csv"
```

### 11. 多目录对比

若输入多个目录：

1. 每个目录独立识别格式、适配和统计；
2. 每个目录独立输出报告；
3. 汇总分数、失败率、并行、效率、主分类和问题命中分布；
4. 报告中标注每个目录的证据完整性；
5. 同义分类统一合并；
6. 洞察覆盖：
   - 整体优劣；
   - 共性问题；
   - 个性问题；
   - 差异最大的分类；
   - 数据完整性差异；
   - 模型/配置选择建议。

### 12. 飞书输出

飞书输出受参数 flag 控制：

- `--no-feishu`：跳过本节，不询问、不输出。
- `--feishu` 或 `--feishu-doc`：跳过“是否写入飞书”确认，直接执行。
- 既未传 `--feishu` 也未传 `--no-feishu`：报告完成后询问用户是否写入飞书。

确认写入后：

1. `--feishu-doc <doc_token>` 追加到已有文档；否则新建文档。
2. 标题格式：`IoT评测分析报告 - {model_name} - {date}`；`--model-name` 覆盖 `{model_name}`。
3. 目标文件夹取 `--feishu-folder`（token 或可解析名称）；未提供时用默认“评测报告”文件夹（token `A6CNft186lGrQEdZbmzcrtwdnug`）。
4. CSV 格式目录也使用相同的完整报告模板。
5. 没有 `review.xlsx` 时，不尝试转换不存在的 review workbook。
6. 除非传 `--no-sheet`，否则同时生成飞书表格：优先将 `评测结果分类.csv` 或 `评测结果简表.csv` 导入飞书表格，并在文档中贴表格链接。

## 统一产物

### 原生 Case JSON + review.xlsx

```text
评测分析报告.md
analysis_manifest.json
normalized_eval.json
pre_extracted_cases.json
parallel_metrics.json
parallel_metrics_cases.csv
efficiency_metrics.json
tool_io_summary.json
评测结果简表.csv
analysis_categories.json
review.xlsx
review.xlsx.bak
```

### CSV 导出格式，无 review.xlsx

```text
评测分析报告.md
analysis_manifest.json
normalized_eval.json
pre_extracted_cases.json
parallel_metrics.json
parallel_metrics_cases.csv
efficiency_metrics.json
tool_io_summary.json
评测结果简表.csv
评测结果分类.csv
analysis_categories.json
```

## 注意事项

1. 大字段 CSV 必须设置 `csv.field_size_limit(sys.maxsize)`，不要把完整 trajectory 加载进对话上下文。
2. `.analysis_compat/` 是适配器生成的派生目录，禁止手工编辑和纳入原始评测结论。
3. 缓存文件必须记录输入格式和生成时间；原始输入变更后应重新运行适配器。
4. 并行指标只衡量调度效率，不替代完成度和正确性评分。
5. 平均分、满分率、问题分类占比必须明确分母。
6. 失败、未评分、零分和低于满分的已评分 case 必须分开统计。
7. taxonomy 以仓库 `rubric_evaluation/iot_eval_taxonomy.yaml` 为唯一来源。
8. 报告语言全部使用中文。
9. 评测简报必须包含评测器 reasoning：分类汇总表和典型案例中均需从 `normalized_eval.json` 的 `criteria.<评测器名>.reasoning`/`explain` 字段提取核心判断逻辑原文，不可仅用自己归纳的一句话替代。多评测器场景下按评测器名分别列出。详见 `references/report-output-and-feishu.md` §9.2 和 `references/analysis-procedure.md` §6.1。
10. 流程中断（模型调用非 RequestUserInfo 工具后无后续动作）属框架/编排层中断，不体现 Agent 能力：完成度/质量指标先过滤此类 case，以 `summary_metrics_excluding_interruption` 为主口径；占比与指标影响取自 `flow_interruption_summary`；资源/性能指标保持全量。检测规则见 `references/analysis-procedure.md` §0.6。
