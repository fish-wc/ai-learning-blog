# scripts 目录说明

本目录放置 xiaoaiclaw 评测分析中可复用、确定性的脚本。`SKILL.md` 只保留主流程和判断逻辑；具体命令、字段口径见 `references/analysis-procedure.md`。

## 脚本清单

| 脚本 | 用途 | 常用命令 |
|------|------|----------|
| `input_adapter.py` | 自动识别原生 Case JSON / CSV 导出格式，生成统一 manifest、normalized_eval 和 CSV 兼容目录；含流程中断确定性检测（`flow_interruption` flag）与过滤后指标 `summary_metrics_excluding_interruption`、`flow_interruption_summary` | `python3 input_adapter.py <eval_dir>` |
| `review_xlsx_utils.py` | 读取 summary、分数分布、预提取非满分 case、评测基本信息、回写 review.xlsx | `python3 review_xlsx_utils.py summary <eval_dir...>`；`score-dist`；`pre-extract`；`eval-info`；`write-analysis`；`write-categories` |
| `analyze_parallel_metrics.py` | 从 trajectory 统计 S1/S2/S3 并行合规率和冗余串行轮次 | `python3 analyze_parallel_metrics.py <eval_dir>` |
| `tool_io_char_stats.py` | 统计 IoT 工具入参/出参字符数与 token 规模 | `python3 tool_io_char_stats.py <eval_dir> --json <eval_dir>/tool_io_summary.json [--csv ...]` |
| `iot_efficiency_metrics.py` | 聚合评测器原算 IoT 效率指标，旧数据回退 trajectory 复算 | `python3 iot_efficiency_metrics.py <eval_dir> --json <eval_dir>/efficiency_metrics.json [--csv ...]` |
| `export_eval_summary_csv.py` | 从统一 normalized_eval 导出不依赖 review.xlsx 的辅助明细简表（含 reasoning、换行 tool_chain+参数、final_reply 话术、流程中断标记 `flow_interruption`/`flow_interruption_detail` 两列） | `python3 export_eval_summary_csv.py --normalized <eval_dir>/normalized_eval.json --output <eval_dir>/评测结果简表.csv` |
| `export_analysis_categories.py` | review.xlsx 不存在时，将统一分类 JSON 导出为 `评测结果分类.csv`（含 `evaluator_reasoning` 列：评测器原始 reasoning，取自 normalized_eval 的 criteria，多评测器按名分块） | `python3 export_analysis_categories.py --normalized ... --analysis ... --output ...` |
| `verify_cases.py` | 对 violations 标签做 trajectory 交叉验证 | 在分析脚本/交互代码中 `from verify_cases import verify_violations` |
| `classify_cases.py` | 旧 tag 匹配分类（保留为 pipeline 的 tag 观点来源与单测基线） | `python3 classify_cases.py <normalized_eval.json> <output.json> [--full-score v]` |
| `signal_detectors.py` | L1 信号检测层：`extract_signals` 预提取 + 12 个 detector（NoToolCall/NoEffectiveExec/TopologyOrdering/EnvFailure/Hallucination-Status 比对器/HighRiskDirectControl/RequestUserInfoParamMissing/DuplicateCallNotMerged/CrossCategoryMerged/FunctionPointOverLimit/TrueDisambiguationNotAsked/ParallelSplit），区分 deterministic/semi 证据等级 | `python3 signal_detectors.py <case.json>`（单 case 调试） |
| `classify_cases_llm.py` | L2 LLM 结构化分类：taxonomy 约束（iot_eval_taxonomy.yaml 单一来源）、evidence_quote 逐字校验、逃生门（reasoning_insufficient/new_pattern）、temp=0、prompt 版本化；复用同目录内嵌的 `mify_llm_client.py` | 由 `classify_pipeline.py` 调用，不单独运行 |
| `mify_llm_client.py` | mify LLM 网关客户端（vendor 自 evalhub，与源文件保持一致；读 `API_KEY`/`API_BASE_URL` env，classify_cases_llm 侧已做 `MIFY_API_*`→`API_*` 映射） | 被 `classify_cases_llm.py` importlib 加载，不单独运行 |
| `classify_pipeline.py` | 无 violations 场景分类主入口（L0 硬前置→L1 detector→L2 LLM/tag→L3 置信度+分歧队列）；输出 `{"metadata", "cases"}`，cases 契约与 classify_cases.py 兼容 | `python3 classify_pipeline.py <normalized_eval.json> <output.json> [--parallel-metrics p.json] [--llm\|--no-llm] [--model mimo-v2.5-pro] [--workers 4] [--full-score v]` |
| `test_classification_fixtures.py` | golden fixtures 回归：15 个合成 case 断言 pipeline --no-llm 的主分类/分类来源/复核标记；改动 detector/prompt 前必须全绿 | `python3 test_classification_fixtures.py` |
| `review_xlsx_to_feishu_sheet.py` | 将回写后的 `review.xlsx` 转为飞书表格，并插入汇总统计 sheet | `python3 review_xlsx_to_feishu_sheet.py <eval_dir> --folder-token <token> --summary-table <summary_json>` |
| `analyze_metadata_status_coverage.py` | 辅助分析 metadata/status 覆盖情况 | 按需运行 |
| `convert_csv_to_cases.py` | 辅助把 CSV 转成 cases 结构 | 按需运行 |

## 使用约定

- 脚本失败不应中断整个报告；主报告中标注不可用指标和失败原因。
- 需要写入 `review.xlsx` 前先备份为 `review.xlsx.bak`。
- 多 detail sheet 时优先显式传 `--detail-sheet`；否则 `review_xlsx_utils.py` 选择行数最多的 `detail_*` sheet。
- `parallel_metrics` 必须读取原始 `trajectory.json`，不能从 `pre_extracted_cases.json.tool_calls_summary` 推导并行分组。
- `tool_io_char_stats.py` 默认 tokenizer 可能需要本地缓存；不可用时可以传 `--tokenizer ""` 走字符数/2 粗估。
- CSV 导出格式先运行 `input_adapter.py`；后续第一技能脚本使用 manifest 中的 `compat_eval_dir`。
- `.analysis_compat/` 是适配器生成的派生目录，不修改原始 CSV 或原始 cases。
- 没有 `review.xlsx` 时不生成伪造 Excel；分类确认后使用 `export_analysis_categories.py` 输出 `评测结果分类.csv`。
- `评测结果简表.csv` 只作为辅助浏览/导入飞书表格的明细，不替代完整 Markdown 报告或 `评测结果分类.csv`。
- 流程中断（`flow_interruption=True`）为适配器确定性标记：完成度/质量指标先过滤此类 case（`summary_metrics_excluding_interruption` 为主口径），占比与影响见 `flow_interruption_summary.impact`；资源/性能指标保持全量。

## 汇总表 token 口径约定

传给 `review_xlsx_to_feishu_sheet.py --summary-table` 的 Step 0 汇总统计表 JSON，除模型/完成度/token/时延数据行外，应追加“Token 计算方式”说明行或说明区：平均输入/输出 token 来自 `review.xlsx` summary 的评测框架原始统计；工具 I/O token 来自 `tool_io_summary.json.token_method`（如 `tokenizer:XiaomiMiMo/MiMo-V2.5` 或 `char_ratio:2`）。

CSV 导出格式如果没有 `review.xlsx`：

- 平均输入/输出 token 优先来自 `汇总指标.csv` 的效率指标汇总；
- `汇总指标.csv` 缺失时从 `所有数据.csv` 逐 case 字段重算；
- tokenizer 未暴露时必须明确写“沿用评测框架原始统计，tokenizer 未在结果中暴露”；
- 工具 I/O token 仍然单独使用 `tool_io_summary.json.token_method`。
