# xiaoaiclaw 评测分析执行细则

本文承接 `SKILL.md` 的主流程，放置可机械执行的细节、脚本命令和数据口径。

## 0. 统一输入适配

统一主技能支持两类评测目录：

### 0.1 原生 Case JSON

目录至少满足：

```text
cases/<case_id>/record.json
```

通常还包含：

```text
cases/<case_id>/trajectory.json
cases/<case_id>/raw.json
config.yaml
review.xlsx
```

### 0.2 CSV 导出

目录至少包含：

```text
所有数据.csv
```

可选包含：

```text
汇总指标.csv
cases/<case_id>/eval_result.json
cases/<case_id>/trajectory.json
```

输入适配器：

```bash
python3 <skill-dir>/scripts/input_adapter.py <eval_dir>
```

适配器输出：

```text
<eval_dir>/analysis_manifest.json
<eval_dir>/normalized_eval.json
<eval_dir>/.analysis_compat/       # CSV 导出格式默认生成
```

`analysis_manifest.json` 是后续报告的输入格式和数据完整性单一入口，至少包含：

- `source_format`：`case-json` 或 `csv-export`
- `analysis_root`
- `compat_eval_dir`
- `data_quality`
- `summary_metrics`

CSV 导出格式不创建假的 `review.xlsx`。`.analysis_compat/` 只用于复用第一技能已有的 trajectory、并行、效率和工具 I/O 脚本，不修改原始 CSV 或原始 `cases/`。
CSV 适配成功后，manifest 的 `analysis_root` 与 `compat_eval_dir` 均指向
`.analysis_compat/`；确定性统计脚本必须读取 `analysis_root`，不能直接读取只含
`所有数据.csv` 的原始目录。

### 0.3 review.xlsx 的职责边界

`review.xlsx` 分为两个独立职责：

1. `summary`：可作为聚合统计来源；
2. `detail_*`：分类确认后的回写目标。

没有 `review.xlsx` 时：

- 统计优先使用 `汇总指标.csv`；
- `汇总指标.csv` 缺失时从 `所有数据.csv` 逐 case 字段重算；
- 仍然执行完整问题分类、轨迹验证和 Markdown 报告；
- 不执行 Excel 回写；
- 输出 `评测结果分类.csv` 和 `analysis_categories.json`。

### 0.4 失败、未评分和零分口径

以下三类必须分开：

| 类型 | 口径 |
|---|---|
| 非满分-已评分 | evaluator 正常运行且给出分数，但未达满分 |
| 未评分 | 运行记录存在，但 score 为空 |
| Pipeline 失败 | 运行中断、轨迹以 toolResult 结尾、服务异常或数据无效 |
| 流程中断（过滤类） | 模型调用非 RequestUserInfo 工具后无后续动作；计算完成度/质量指标前先过滤，单独报告占比与影响 |

失败 case 不得被强制转换为 0 分。平均分分母是已评分 case，不是总 case。

流程中断 case 与 Pipeline 失败不同：状态通常 `completed`、有评分（多为 0 分），但中断发生在编排/框架层，不应计入 Agent 质量指标。两者通过 `flow_interruption` flag 区分（见 §0.6）。

### 0.5 主分类和多标签分类

报告必须同时保留：

- `primary_category`：每个问题 case 一个主分类，用于不重复计数；
- `secondary_categories`：允许多个问题标签，用于保留共因。

“问题命中分布”属于多标签统计，同一 case 可能在多个分类中出现，各分类数量之和可能超过问题 case 总数。

### 0.6 流程中断检测与过滤口径

**检测规则（确定性，适配器自动执行）**：轨迹最后一条 assistant 消息含 ≥1 个 toolCall（`xiaoai_web_call` 解包 `arguments.name` 取有效工具名），且有效工具名均非 `RequestUserInfo`，其后没有任何 assistant 消息（无最终回复）→ 标记 `flow_interruption=True`，详情写入 `flow_interruption_detail`。

- `RequestUserInfo` 反问用户是正常终止状态，不标记。
- 子类型（`has_final_answer_in_agent_output`）：agent_output 去掉 `<explanation>` 片段后仍有实质文本，说明轨迹在 toolResult 处截断、最终回复实际存在，属轨迹记录缺陷；否则为 `no_final_answer`（真中断）。

**指标过滤口径**：

- **完成度/质量指标**（平均分、满分率、零分率、bad 率、问题分类占比）：以过滤流程中断后的 case 集为**主口径**；数据直接取 `analysis_manifest.json` 的 `summary_metrics_excluding_interruption` 与 `flow_interruption_summary`。
- **资源/性能指标**（步数、轮次、token、时延、并行、效率）：保持**全量** case 集，不过滤。
- CSV 格式的 `汇总指标.csv` 是聚合值无法过滤，过滤口径必须从 `所有数据.csv` 逐 case 重算（适配器已处理，token_method 相应改写为“逐 case 字段聚合（已排除流程中断 case）”）。
- **影响计算**：`flow_interruption_summary.impact` 给出过滤前后 `avg_score` / `full_rate` / `zero_rate` / `bad_pct` / `scored` 的差值，报告直接引用。

## 1. 参数解析

完整参数表、行为 flag 与调用示例见 `SKILL.md` 的「参数」一节（本节为执行口径，不重复全文）。参数可任意顺序出现，支持 `--flag value` 与 `--flag=value`。

核心参数：

| 参数 | 必需 | 默认 | 说明 |
|------|:----:|------|------|
| `<eval-dir>...` | 是 | — | 一个或多个评测结果目录 |
| `--business-doc-dir <dir>` | 否 | 无 | 业务流程定义目录 |

行为 flag（影响后续步骤）：

| flag | 影响步骤 | 作用 |
|------|----------|------|
| `--feishu` / `--no-feishu` | §14 | 直出飞书 / 跳过飞书，均不询问；都不传则在 §14 询问 |
| `--feishu-folder <token\|名称>` | §14 | 覆盖目标飞书文件夹（默认 `A6CNft186lGrQEdZbmzcrtwdnug`） |
| `--feishu-doc <doc_token>` | §14 | 追加到已有文档；隐含 `--feishu` |
| `--no-sheet` | §14 | 只写文档，不生成飞书表格 |
| `--no-writeback` | §10 | 跳过 review.xlsx 回写，走 CSV 替代产物 |
| `--full-score <value>` | §10 | 覆盖满分分数值 |
| `--detail-sheet <name>` | §10 | 指定 review.xlsx detail sheet |
| `--model-name <name>` | §14/报告标题 | 覆盖模型名 |
| `--report-name <name>` | 报告输出 | 覆盖本地报告文件名前缀 |

解析规则：

1. `--business-doc-dir <dir>` 之后的下一个 token 是业务目录；其余非 flag token 为 `eval_dirs`。
2. `eval_dirs` 为空时停止，提示用户提供至少一个评测目录。
3. 位置参数中的占位哨兵 `无` / `none` / `-` 忽略，不计入 `eval_dirs`，但报告须记录未提供业务目录。
4. 提供 `--business-doc-dir` 但目录不存在时停止，提示修正路径。
5. `--feishu` 与 `--no-feishu` 互斥；同时出现以 `--no-feishu` 为准；`--feishu-doc` 隐含 `--feishu`。
6. 未提供 `--business-doc-dir` 时继续分析，但报告“业务规范覆盖情况”写明未提供。
7. 把解析结果（`business_doc_dir`、`eval_dirs`、各 flag 原值）记入报告“数据源与分析边界”，供审计追溯。注意 `analysis_manifest.json` 由适配器每次重写覆盖，不要把审计信息只存放在 manifest 里。

## 2. 加载业务流程定义目录

业务规则必须作为本次输入加载，不得硬编码在技能中。

提供 `business_doc_dir` 时：

1. 主文档优先级：`SKILL.md` → `README.md` → 目录下其他 Markdown。
2. 如存在 `references/`，按需读取工具规格、准入判定、核心流程、评分/验收标准等文件；仅当 case 涉及多轮、场景推理、特殊路由等问题时再读取对应 reference。
3. 整理“业务规范包”：
   - `business_doc_dir`
   - 主文档路径、标题/版本（如有）
   - 已读取 reference 列表
   - 核心流程步骤
   - hard rules / 禁止项
   - 工具调用时机与参数约束
   - 最终回复/标签/交互规则
4. 后续 case 分析把业务规范包作为事实依据之一；评测器 explain 只是证据之一。

## 3. 先输出横向汇总统计表

在任何 case 分析之前，对所有输入目录读取 `review.xlsx` 的 `summary` sheet 中 `domain == "__all__"` 的行。

脚本入口：

```bash
python3 <skill-dir>/scripts/review_xlsx_utils.py summary <eval_dir1> [eval_dir2] ...
```

字段映射：

| summary 字段 | 报告列 | 格式 |
|--------------|--------|------|
| `总分` | 任务完成度 | 百分比，如 `88.0%` |
| `步数` | 平均调用工具步数 | 2 位小数 |
| `发送query前总token数` | 平均输入 token 量 | 取整 |
| `最终回复后总token数` | 平均输出 token 量 | 取整 |
| `首步时长` | 平均首步时延 | ms 转秒，2 位小数 |
| `总时长` | 平均端到端运行时延 | ms 转秒，2 位小数 |

评测集规模取所有输入目录中 `cases` 字段最大值。模型名从目录名推断；无法识别时使用目录名简称。任务类型暂填 `-`，留给用户补充。

输出示例：

| 任务类型 | 评测集规模 | 模型名 | 任务完成度 | 平均调用工具步数 | 平均输入token量 | 平均输出token量 | 平均首步时延 | 平均端到端运行时延 |
|----------|------------|--------|------------|------------------|-----------------|-----------------|--------------|-------------------|
| - | 300 | mimo-v2-pro | 88.0% | 3.45 | 56920 | 62652 | 7.84s | 27.33s |
|  |  | mimo-v2-omni | 82.0% | 4.21 | 56571 | 66711 | 6.54s | 27.22s |

### 3.1 Token 口径说明（必须输出）

横向汇总表中“平均输入token量 / 平均输出token量”来自 `review.xlsx` summary 的 `发送query前总token数`、`最终回复后总token数`。输出中必须同时给出 token 计算方式：

1. 若评测结果或配置中明确暴露 tokenizer / token 统计方法，写明具体方式。
2. 若只能读取到 `review.xlsx` 已聚合 token 值，写明：`平均输入/输出 token 沿用 review.xlsx / 评测框架原始统计；当前结果未暴露具体 tokenizer 或计数器`。
3. 不得把工具 I/O 脚本的 `XiaomiMiMo/MiMo-V2.5` tokenizer 口径误写成 review.xlsx summary token 的口径，除非评测配置明确如此。
4. 如果后续运行了 `tool_io_char_stats.py`，还需单独输出工具 I/O token 口径：读取 `tool_io_summary.json.token_method`，例如 `tokenizer:XiaomiMiMo/MiMo-V2.5` 或 `char_ratio:2`。

建议在中间总结文档/汇总统计表后追加：

```markdown
**Token 计算方式**：
- 平均输入/输出 token：来自 `review.xlsx` summary（评测框架原始统计；具体 tokenizer 若未暴露则标注未知）。
- 工具 I/O token：`<tool_io_summary.json.token_method>`；若未运行工具 I/O 统计则写“未统计”。
```

若需要把 Step 0 汇总表写入飞书表格，`summary_json` 除表头和数据行外，应在表格下方追加一行或一个说明区写入同样的 token 口径，确保中间总结文档中可见。

## 4. 目录扫描和结果提取

遍历 `<eval_dir>/cases/` 子目录，每个 case 通常包含：

- `record.json`：评测结果，关键字段 `result`
- `trajectory.json`：Agent 交互轨迹
- `raw.json`：原始输入数据、环境状态、标注等

`record.json.result` 典型结构：

```json
[score, {"criteria": {"<CriterionName>": {"score": 0.0, "explain": "...", "weight": 1.0}}, "final_score": 0.0}]
```

关注字段：

- `result[0]`：最终分数
- `result[1].criteria.<CriterionName>.score`：维度分数
- `result[1].criteria.<CriterionName>.explain`：评测解释
- `result[1].criteria.<CriterionName>.metrics.iot_efficiency`：评测器原算效率指标（如果存在）

### explain 规范化

保留完整原文和结构化片段：

- `explain_full`：完整 explain 原文。
- `judge_reasoning`：若存在字符串 `打分依据:`，取最后一个 `打分依据:` 之后的全部内容；否则使用完整 explain。
- `judge_reasoning_segmented`：是否成功按 `打分依据:` 分段。

问题分类、二级分类命名、典型案例”关键扣分描述”优先引用 `judge_reasoning`，不要直接用完整长 explain 做分类依据。

**评测简报推理输出要求**：报告中每个问题分类的「评测器推理摘要」和每个典型案例的「评测器完整推理」必须从 `normalized_eval.json` 中各 case 对应评测器的 `reasoning` 或 `explain` 字段直接提取，保留评测器原始判断逻辑，不得仅用自己归纳的一句话替代。多评测器场景下按评测器名分别列出。

`pre-extract` 脚本会自动完成上述解析。

## 5. 分数分布

脚本入口：

```bash
python3 <skill-dir>/scripts/review_xlsx_utils.py score-dist <eval_dir1> [eval_dir2] ... [--detail-sheet <sheet名>]
```

数据源优先级：

1. `review.xlsx` detail sheet 的 `final_score` 列。
2. 若 xlsx 缺失，则扫描 `cases/<case_id>/record.json` 的 `result[0]`。

输出 JSON 含 `total_cases`、`full_score`、`distribution`、`avg_score`、`full_count`、`zero_count`。报告按实际出现的分数值统计，不预设固定分数档，并标注满分分数值。

分数分布与平均分/满分率/零分率需同时输出**过滤流程中断前后**两个口径：过滤口径为主（数据取 `summary_metrics_excluding_interruption`），全量口径仅作参照（`summary_metrics`），并标注被过滤的流程中断 case 数与去向（§0.6）。

## 6. 非满分 case 预提取

脚本入口：

```bash
python3 <skill-dir>/scripts/review_xlsx_utils.py pre-extract <eval_dir>
```

输出：`<eval_dir>/pre_extracted_cases.json`。

统一辅助明细简表：

```bash
python3 <skill-dir>/scripts/export_eval_summary_csv.py \
  --normalized <eval_dir>/normalized_eval.json \
  --output <eval_dir>/评测结果简表.csv
```

该 CSV 只用于快速浏览和导入飞书表格，不替代完整 Markdown 报告，也不替代
没有 `review.xlsx` 时的 `评测结果分类.csv`。

简表 CSV 字段（每行一个 case）：

- `request_id` / `query` / `status` / `total_score`
- `final_reply`：最终回复话术（含 `<concise_summary>`/`<ui>` 等标签原文，完整输出）
- `tool_chain`：工具调用链，**每个工具调用一行**，格式 `工具名(参数=值, ...)`，单元格内 `\n` 换行；参数含 `device_id_list`/`refined_request`/`question_text`/`file_path` 等；`is_error` 的工具追加 `❌`；`tool_calls_summary` 缺失时回退为 `tool_names` 的 ` -> ` 单行
- `tool_count` / `round_count` / `error_message`
- `<评测器名>_score` / `<评测器名>_reasoning`（评测器输出 reasoning，**完整保留原文**，不得截断或摘要化；多评测器时每评测器独立一列）/ `<评测器名>_violations`
- `evaluator_reasoning`（所有评测器 reasoning 合并）/ `raw_violation_categories` / `evidence_sources`

`pre_extracted_cases.json` 主要字段：`full_score`、`total_cases`/`non_full_score_cases`、`cases[]`（`case_id`、`user_query`、`score`、`criteria`、`stopReason`、`errorMessage`、`final_reply`、`tool_calls_summary`、`annotation`、`expected_result_summary`）。后续分类优先读取此文件；只有信息不足时才回退完整 `trajectory.json`。

### 6.1 评测器推理汇总（供报告简报使用）

在完成分类后、输出 Markdown 报告前，必须从 `normalized_eval.json` 中汇总评测器推理信息：

1. **逐分类推理摘要**：对每个二级分类，从命中该分类的所有 case 中抽取评测器 `reasoning`/`explain` 的核心判断句（1-2 句），作为「评测器推理摘要」列填入分类汇总表。
2. **典型案例完整推理**：每个典型案例必须输出评测器 `reasoning`/`explain` 的原文关键段落（≥2-3 句），作为「评测器完整推理」字段。
3. **推理总览表**：对扣分 ≥ 3 个 case 的（评测器 × 二级分类）组合，各抽 1 条代表性推理原文，生成推理总览表。
4. **推理质量标注**：若某评测器的 reasoning 异常简短（<20 字）、空洞（仅"不符合要求"等泛化表述）、或与 trajectory 证据明显矛盾，在「评测器健康检查」中标注。

> 上述推理内容均直接来自 `normalized_eval.json` 的 `criteria.<评测器名>.reasoning` 或 `criteria.<评测器名>.explain` 字段，不做二次归纳或改写。

## 7. 并行指标

脚本入口：

```bash
python3 <skill-dir>/scripts/analyze_parallel_metrics.py "<eval_dir>"
```

输出：

- `<eval_dir>/parallel_metrics.json`
- `<eval_dir>/parallel_metrics_cases.csv`

核心口径：

- IoT case：trajectory 中出现过 `read:SKILL` / `SearchIoTDevice` / `SearchIoTDeviceTopology` / `SearchIoTDeviceMetaData` / `SearchIoTDeviceStatus` / `OperateIoTDevice` / `IoTAgent` / `RequestUserInfo` 任一工具。
- 工具代际：新版执行工具为 `OperateIoTDevice`（仅 `interaction_mode=operate` 计真实执行，`confirm_*/list_device` 为交互卡），合并查询为 `SearchIoTDevice`；`IoTAgent`/`SearchIoTDevice*` 为旧版等价工具，脚本统一经 `scripts/iot_tools.py` 识别。
- 整案并行合规率：IoT case 的 S1/S2/S3 三阶段均无拆分。
- 冗余串行轮次：本应同轮并行但被拆分时累计 `实际工具调用组数 - 1`。
  - S1：`read:tool-spec` + `SearchIoTDeviceTopology`（+ `read:scene`）应同轮。
  - S2：首个执行/确认组之前的 metadata/status 查询应同轮。
  - S3：首次尝试的 `IoTAgent` 控制调用应同轮（排除 `prev_execution_id` 续接）。

一个“组”指同一条 assistant 消息内的所有 toolCall。该指标只衡量工具调度效率，不替代评分。

## 8. 工具 I/O 规模

脚本入口：

```bash
python3 <skill-dir>/scripts/tool_io_char_stats.py "<eval_dir>" --json <eval_dir>/tool_io_summary.json [--csv <eval_dir>/tool_io_cases.csv]
```

统计目标工具：`IoTAgent`、`SearchIoTDeviceTopology`、`SearchIoTDeviceMetaData`、`SearchIoTDeviceStatus`。

口径：

- 入参字符数：`arguments.params` JSON 序列化长度。
- 出参字符数：按 `toolCallId` 配对后的 `toolResult.content[].text` 原始文本长度。
- token：默认使用 `XiaomiMiMo/MiMo-V2.5` tokenizer；不可用时回退 `字符数 / 2` 粗估。可用 `--tokenizer ""` 强制粗估。脚本会在终端和 `tool_io_summary.json.token_method` 输出实际使用方式，报告必须引用该字段。
- 有 toolCall 无 toolResult 时出参按 0 计入，并计入“无结果”。

输出汇总包含每工具 count，以及入参/出参字符与 token 的 min/中位/max/均值/p90。

## 9. IoT 效率指标

脚本入口：

```bash
python3 <skill-dir>/scripts/iot_efficiency_metrics.py "<eval_dir>" --json <eval_dir>/efficiency_metrics.json [--csv <eval_dir>/efficiency_metrics.csv]
```

数据来源优先级：

1. `source="evaluator"`：聚合 `record.json` 中 `criteria.*.metrics.iot_efficiency`，口径同 `batch_summary.json -> summary.iot_efficiency_metrics`。path 分类由评测器/LLM judge 给出。
2. `source="skill_recompute"`：旧结果无评测器效率指标时，基于 trajectory 复算；复用 parallel metrics 的阶段解析，按 7 路径规则关键词分类 user query。

输出 4 项：

1. 工具调用有效率 = 最优调用数 / 实际调用数（漏调用 case 排除聚合并单独统计）。
2. 工具调用并行率 = 合规机会阶段数 / 机会阶段数。
3. 规划步数效率 = 最优步数 / 实际步数（漏步 case 排除）。
4. 每次规划平均工具生成个数 = Σ工具调用 / Σ规划轮次（全局均值 + p50/p90）。

本节不含“整案并行合规率 / 冗余串行轮次”；那两项由 parallel metrics 统计。

## 10. 回写 review.xlsx

回写必须在报告输出和分类确认后执行一次。

### detail sheet 定位

1. 优先用 `--detail-sheet <名字>` 显式指定。
2. 未指定时，选择行数最多的 `detail_*` sheet，避免选到残留的小 sheet。

### 备份

```bash
cp <eval_dir>/review.xlsx <eval_dir>/review.xlsx.bak
```

若 `.bak` 已存在，跳过备份，避免覆盖首次备份。

### 推荐回写命令

```bash
python3 <skill-dir>/scripts/review_xlsx_utils.py write-analysis <eval_dir> <analysis_json> <full_score_value> [--detail-sheet <sheet名>]
```

`analysis_json` 格式：

```json
{
  "cases": [
    {
      "case_id": "...",
      "primary_category": "Agent执行问题",
      "secondary_category": "Hallucination-Status",
      "evidence_summary": "[已验证] ...",
      "confidence": "高",
      "needs_human_review": false
    }
  ]
}
```

备选命令：

```bash
python3 <skill-dir>/scripts/review_xlsx_utils.py write-categories <eval_dir> <case_categories.json> <full_score_value> [--detail-sheet <sheet名>]
```

写入规则：

- 非满分 case 写入 `问题分类`、`一级归因`、`二级分类`、`证据摘要`、`置信度`、`建议Owner`、`是否需人工复核`。
- 满分 case 的 `问题分类` 和 `一级归因` 写“满分”，其余新增分析列留空。
- 已有列则更新；不存在则新增到最后。
