# 报告、对比分析与飞书输出

## 1. 目录级 Markdown 报告结构

每个评测目录输出一份完整报告。推荐结构：

```markdown
# xiaoaiclaw 评测分析报告 - <目录简称>

## 0. 数据源与分析边界
## 1. 评测基本信息
## 2. 业务规范覆盖情况
## 3. 评测结果总览
## 4. 分数分布
## 5. 并行执行指标
## 6. 工具入参/出参规模
## 7. 效率指标
## 8. 一级归因分布
## 9. 二级问题分类分布
## 10. 各分类代表 Case
## 11. 未评分/失败 Case 分析
## 12. 评测器健康检查
## 13. 业务流程定义风险
## 14. 关键结论与建议
## 15. 产物清单
```

报告必须包含数据来源目录、`source_format`、是否存在缺失字段、脚本失败或回退情况、是否执行 review.xlsx 回写，以及无 review.xlsx 时的替代产物路径。

### 1.1 review.xlsx 缺失时

没有 `review.xlsx` 不得把最终产物降级为“评测简报”。仍需输出本文件定义的完整 Markdown 报告，并在“数据源与分析边界”中写明：

```markdown
- review.xlsx：不存在
- 分类回写：未执行
- 分类替代产物：评测结果分类.csv、analysis_categories.json
- raw/annotation：缺失或部分缺失
```

不得自动创建或伪造 `review.xlsx`。

## 2. 评测基本信息

使用：

```bash
python3 <skill-dir>/scripts/review_xlsx_utils.py eval-info <eval_dir1> [eval_dir2] ...
```

输出表：

| 项目 | 值 |
|------|-----|
| 评测结果目录 | `{output_dir 或 task_name}` |
| 数据集 | `{input_jsonl}` |
| 主模型 base_model | `{base_model}` |
| 评测环境 xc_env | `{xc_env}` |
| 评测设备 device | `{device}` |
| 评测指标 | `{eval_metrics[].name}`（model=`{eval_metrics[].model}`） |

缺失字段显示 `-`。

## 3. 业务规范覆盖情况

写明：

- 是否提供 `business_doc_dir`。
- 读取了哪些主文档和 references。
- 哪些业务规则参与了 case 分析。
- 未提供业务目录时，说明业务流程相关结论受限。

## 4. 评测结果总览

至少两张表，并在本节显式输出 token 计算方式。

### 4.1 分数分布

| 分数值 | 数量 | 占比 |
|--------|------|------|
| 1.0（满分） | 152 | 52.8% |
| 0.6 | 84 | 29.2% |

注明总 case 数、满分分数、平均分、零分数，并区分满分、非满分-已评分、未评分、Pipeline 失败和流程中断。

平均分分母为已评分 case，不是总 case；Pipeline 失败不得强制转换为 0 分。

**双口径输出**：分数分布与平均分/满分率/零分率同时输出「全量」与「过滤流程中断后」两个口径，过滤口径为主（流程中断 case 不体现 Agent 能力），全量口径仅作参照。数据取自 `analysis_manifest.json` 的 `summary_metrics`（全量）与 `summary_metrics_excluding_interruption`（过滤）；被过滤 case 的占比与影响见 §4.4。

### 4.2 问题分类分布

| 二级分类 | 一级归因 | case数 | 占比 | 分数范围 | 典型表现 | 评测器推理摘要 |
|----------|----------|--------|------|----------|----------|----------------|
| Hallucination-Status | Agent执行问题 | 12 | 8.2% | 0.0 | 回传状态与工具返回不一致 | judge 指出 final_reply 中灯状态为"开"但 SearchIoTDeviceStatus 返回 power=false |

问题分类必须同时提供两种口径：

1. **主问题分类分布**：每个问题 case 只计入一个 `primary_category`，适合计算不重复占比；
2. **问题命中分布**：保留所有 `secondary_categories`，允许一 case 多标签。

问题命中分布必须注明：

```text
该表为多标签统计，同一个 case 可能同时命中多个分类，因此各分类数量之和可能超过问题 case 总数。
```

### 4.3 Token 计算方式（必填）

最终评测报告必须单独列出 token 口径，推荐格式：

| Token 指标 | 计算方式/来源 | 备注 |
|------------|---------------|------|
| 平均输入 token / 平均输出 token | 来自 `review.xlsx` summary 的 `发送query前总token数` / `最终回复后总token数` | 沿用评测框架原始统计；如结果未暴露 tokenizer，明确写“tokenizer 未在结果中暴露” |
| 工具 I/O token | `{tool_io_summary.token_method}` | 例如 `tokenizer:XiaomiMiMo/MiMo-V2.5` 或 `char_ratio:2`；未运行则写“未统计” |

注意：不要把工具 I/O token 估算方式混同为评测框架 summary token 的计算方式。两者数据源和口径不同，必须分开说明。

### 4.4 流程中断占比与指标影响

数据取自 `analysis_manifest.json.flow_interruption_summary`（字段：`count`、`pct_of_total`、`pct_of_scored`、`subtype_distribution`、`last_tool_distribution`、`impact`、`cases`）。流程中断定义见 `analysis-procedure.md` §0.6。

#### 占比

| 指标 | 值 |
|------|-----|
| 流程中断 case 数 | `{count}` |
| 占总 case 比例 | `{pct_of_total}%` |
| 占已评分 case 比例 | `{pct_of_scored}%` |

补充说明：

- 子类型分布（`subtype_distribution`）：`no_final_answer`（真中断，无最终回复）/ `has_final_answer_in_agent_output`（轨迹截断，最终回复存在）。
- 末次工具分布（`last_tool_distribution`）：中断前最后调用的工具名与次数。

#### 对整体指标的影响

| 指标 | 全量 | 过滤后 | 差值 |
|------|------|--------|------|
| 平均分 | `{avg_score_unfiltered}` | `{avg_score_filtered}` | `{avg_score_delta}` |
| 满分率 | `{full_rate_unfiltered}` | `{full_rate_filtered}` | `{full_rate_delta}` |
| 零分率 | `{zero_rate_unfiltered}` | `{zero_rate_filtered}` | `{zero_rate_delta}` |
| 问题 case 比例（bad_pct） | `{bad_pct_unfiltered}` | `{bad_pct_filtered}` | `{bad_pct_delta}` |
| 已评分 case 数 | `{scored_unfiltered}` | `{scored_filtered}` | — |

口径声明（必须写明）：任务完成度等**质量指标以过滤后口径为主**；步数/轮次/token/时延/并行/效率等**资源指标仍为全量口径**，不受过滤影响。

## 5. 并行执行指标

从 `<eval_dir>/parallel_metrics.json.summary` 读取：

| 指标 | 值 |
|------|-----|
| IoT case 数 | `{iot_cases}` |
| 整案并行合规率 | `{case_parallel_compliance_rate}% ({parallel_compliant_cases}/{iot_cases})` |
| 非合规 case 数 | `{parallel_noncompliant_cases}` |
| 冗余串行轮次总数 | `{redundant_serial_rounds_total}` |
| 平均冗余轮次 / IoT case | `{redundant_serial_rounds_avg_per_iot_case}` |
| 平均冗余轮次 / 非合规 case | `{redundant_serial_rounds_avg_per_noncompliant_case}` |
| S1/S2/S3 冗余轮次 | `{S1}/{S2}/{S3}` |
| S1/S2/S3 拆分 case 数 | `{S1}/{S2}/{S3}` |

Top 5 冗余 case：

| case_id | Query | 冗余轮次 | S1/S2/S3 | 分数 | 主要模式 |
|---------|-------|----------|----------|------|----------|

说明：并行不合规与低分无强相关，仅反映调度效率。

## 6. 工具入参/出参规模

从 `<eval_dir>/tool_io_summary.json` 读取。

### 表 A：全量统计

| 工具 | 调用数 | 入参字符(min/中位/max/均值/p90) | 出参字符(min/中位/max/均值/p90) | 入参token(min/中位/max/均值/p90) | 出参token(min/中位/max/均值/p90) | 无结果 |
|------|--------|----------------------------------|----------------------------------|-----------------------------------|-----------------------------------|--------|

### 表 B：均值汇总

| 工具 | 调用数 | 入参字符均值 | 出参字符均值 | 入参token均值 | 出参token均值 |
|------|--------|--------------|--------------|---------------|---------------|

注明 token 口径：必须读取并展示 `tool_io_summary.json.token_method`；默认通常为 `tokenizer:XiaomiMiMo/MiMo-V2.5`，离线时可能为 `char_ratio:2`。

## 7. 效率指标

从 `<eval_dir>/efficiency_metrics.json` 读取：

| 指标 | 值 | 说明 |
|------|-----|------|
| 工具调用有效率 | `{tool_call_efficiency.overall}` | 最优调用数/实际调用数（漏调用 case 排除） |
| 工具调用并行率 | `{parallel_rate.overall}` | 合规机会阶段/机会阶段 |
| 规划步数效率 | `{step_efficiency.overall}` | 最优步数/实际步数（漏步 case 排除） |
| 每次规划平均工具数 | `{avg_tools_per_step.overall}` | Σ工具调用/Σ规划轮次（p50/p90） |

注明 `source`：

- `evaluator`：取自评测器 `metrics.iot_efficiency`，口径同 `batch_summary.json`。
- `skill_recompute`：评测器未输出时由 trajectory 复算。

本表不含整案并行合规率/冗余串行轮次。

## 8. 责任归因分布

按固定一级归因统计：

| 一级归因 | case数 | 占比 | 主要二级分类 | 建议 Owner |
|----------|--------|------|--------------|------------|

## 9. 未满分案例问题分类

### 9.1 分类汇总表

按 case 数降序输出，每行一个二级分类。

主问题分类分布分母为**过滤流程中断后的**已评分问题 case 数；`flow_interruption=True` 的 case 不进入常规问题分类，单独在 §4.4 流程中断分析中统计（占比与指标影响），避免重复计数。

| 二级分类 | 一级归因 | case数 | 占比 | 分数范围 | 典型表现 | 评测器推理摘要 |
|----------|----------|--------|------|----------|----------|----------------|

### 9.2 典型案例

每个分类给 1-2 个案例，格式：

```markdown
#### <二级分类> / <一级归因>

- case_id: `...`
- 用户 query: ...
- 关键业务规则: ...（未提供业务目录时写 `-`）
- trajectory 证据: ...
- 评测器扣分描述: ...（使用 judge_reasoning 摘要）
- 评测器完整推理: ...（对应评测器的 reasoning/explain 原文关键段落，至少 2-3 句，直接引用 evaluator 输出的核心判断逻辑；多评测器时分别列出评测器名和推理内容）
- 验证状态: [已验证]/[未验证]/[待人工复核]
- 置信度: 高/中/低
```

> **推理输出要求**：每个典型案例必须包含「评测器完整推理」字段，从 `normalized_eval.json` 中对应评测器的 `reasoning` / `explain` 字段提取核心判断逻辑原文（非摘要），至少 2-3 句。多评测器场景下分别标注评测器名。该字段与「评测器扣分描述」（短摘要）互补，供审阅者直接评判评测器判断是否合理。

### 9.3 评测器推理总览

在所有典型案例之后，输出一个评测器推理汇总小节，便于审阅者快速了解评测器的核心判断逻辑：

```markdown
### 评测器推理总览

对每个评测器中扣分 ≥ 3 个 case 的二级分类，抽取 1 条代表性推理原文（从 `reasoning`/`explain` 中直接引用）。格式：

| 评测器 | 二级分类 | 代表 case | 代表性推理原文（摘录） |
|--------|----------|-----------|------------------------|
| ClawIoTStatusCheck | Hallucination-Status | case_001 | "final_reply 声称客厅灯已打开，但 SearchIoTDeviceStatus 返回 power: false，存在事实性幻觉" |
```

> 此表供快速审阅评测器判断质量；推理原文直接从 `normalized_eval.json` 中提取，不做改写。

## 10. 评测器健康检查

汇总：

- explain 与 trajectory/raw/业务规则不一致的 case。
- 自动验证 `verified=False` 的 violations。
- 评测维度过严、漏判、误判、疑似幻觉。
- explain 未按 `打分依据:` 分段的比例（如有）。

## 11. 业务流程定义风险

仅当提供 `business_doc_dir` 且证据明确时输出。可包括：流程规则矛盾、边界不清、规则遗漏、与评测器口径不一致。未提供业务目录时不要强行输出业务流程定义问题。

## 12. 关键结论与建议

输出 3-5 条，按优先级排序。每条包含：

- 发现：带数据。
- 影响：影响完成度、正确性、效率还是评测可信度。
- 建议：具体动作。
- Owner：Model/Prompt、Workflow、Evaluator、Data、Infra、Framework。

若并行指标显示冗余轮次高或合规率低，增列并行调度优化建议，owner 通常为 Model/Prompt。

## 13. 多目录对比报告

仅在输入多个评测目录时输出。

### 13.1 分数分布对比

| 分数值 | <目录A简称> | <目录B简称> | ... |
|--------|-------------|-------------|-----|
| 1.0（满分） | 152（52.8%） | 197（67.0%） | ... |
| 0.6 | 84（29.2%） | 72（24.5%） | ... |

同时横向对齐：总 case 数、满分率、零分率、平均分、IoT case 数、整案并行合规率、冗余串行轮次总数、S1/S2/S3 拆分 case 数。

### 13.2 问题分类对比

合并语义相同的分类，优先保留语义最清晰名称：

| 问题分类 | <目录A简称> | <目录B简称> | ... |
|----------|-------------|-------------|-----|

### 13.3 差异洞察

输出 3-5 条，每条包含：

- 发现：具体差异 + 数据支撑。
- 可能原因：模型能力、prompt、评测集、工具调度或环境。
- 建议：针对性改进。

必须覆盖：共性问题、个性问题、模型/配置选型建议。

## 14. 飞书输出

飞书输出受参数 flag 控制（完整说明见 `SKILL.md`「参数」）：

- `--no-feishu`：跳过本节，不询问、不输出。
- `--feishu` 或 `--feishu-doc`：跳过“是否写入飞书”确认，直接执行。
- 既未传 `--feishu` 也未传 `--no-feishu`：报告输出后询问用户是否写入飞书。

确认写入后：

1. 文档模式：`--feishu-doc <doc_token>` 追加到已有文档；否则新建文档（不再单独询问新建/追加）。
2. 创建新文档标题：
   - 单目录：`评测分析报告 - <评测目录名> - <当前日期>`
   - 多目录：`评测对比分析报告 - <目录A简称> vs <目录B简称> [vs ...] - <当前日期>`
   - `--model-name` 覆盖标题中的模型名。
3. 文档正文以 H1 标题开头，紧接“评测基本信息”表格。
4. 使用 `mcp__feishu-mcp-pro__doc_create` 或 `doc_append` 写入。
5. 创建后必须调用 `doc_rename` 显式设置文档名，并用 `drive_info` 复核。
6. `doc_create.folder_token` 对 docx 不生效；创建后必须用 `drive_move` 移到目标文件夹。
   - 目标文件夹取 `--feishu-folder`（token 或可解析名称）；未提供时用默认“评测报告”文件夹 token `A6CNft186lGrQEdZbmzcrtwdnug`。
   - 传入名称时，先用 `drive_info(type=folder)` / `drive_list` 解析为 folder_token。
7. 除非传 `--no-sheet`，否则在回写 `review.xlsx`（或生成 `评测结果分类.csv` / `评测结果简表.csv`）后再转换为飞书表格并贴链接；不能转换回写前版本。`--no-writeback` 跳过 Excel 回写时，表格源改用 `评测结果分类.csv`。

转换命令：

```bash
python3 <skill-dir>/scripts/review_xlsx_to_feishu_sheet.py <eval_dir> \
  --folder-token <评测报告 folder_token> \
  --summary-table <summary_json>
```

转换后把表格链接写入报告文档，并将 Step 0 汇总统计表作为首个 sheet“汇总统计”。该 sheet / summary_table 必须包含“Token 计算方式”说明行或说明区，至少区分 review.xlsx summary token 口径与工具 I/O token 口径。
