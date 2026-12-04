---
name: analyze-iot-eval-results
description: |-
  IoT 评测结果分析兼容入口。该技能已并入统一分析主干
  analyze-xiaoaiclaw-eval-results，仍兼容用户通过 /analyze-iot-eval-results
  调用 CSV 导出格式（所有数据.csv，可选汇总指标.csv）。执行时必须使用统一
  输入适配、taxonomy、报告结构、主分类/多标签口径和 review.xlsx 缺失处理，
  输出完整中文 Markdown 报告，而不是只输出评测简报。
allowed-tools: Bash(python3 *) Bash(ls *) Bash(wc *) Bash(cp *) Bash(find *) Bash(feishu *) Read Glob Grep mcp__feishu-mcp-pro__doc_create mcp__feishu-mcp-pro__doc_append mcp__feishu-mcp-pro__doc_write
---

## 兼容说明

本技能不再维护独立的分析流程。正式分析主干为：

```text
/home/cl/data/agent-skills-library/analyze-xiaoaiclaw-eval-results
```

保留本入口是为了兼容历史调用：

```text
/analyze-iot-eval-results <eval_dir>
```

执行时必须遵循统一主干的 `SKILL.md`、`references/` 和 `scripts/` 约定。不要继续使用本目录下旧版独立报告流程，不要因为没有 `review.xlsx` 而降级为只有 `评测结果简表.csv` 的评测简报。

## 支持的输入

### CSV 导出格式

```text
<eval_dir>/
├── 所有数据.csv
├── 汇总指标.csv                 # 可选
└── cases/<case_id>/
    ├── eval_result.json         # 可选
    └── trajectory.json          # 可选
```

### 原生 Case JSON 格式

统一主干也支持：

```text
<eval_dir>/
├── config.yaml
├── review.xlsx                  # 可选
└── cases/<case_id>/
    ├── record.json
    ├── raw.json
    └── trajectory.json
```

## 执行要求

1. 先读取统一主干：

```bash
cat /home/cl/data/agent-skills-library/analyze-xiaoaiclaw-eval-results/SKILL.md
```

2. 对输入目录执行统一适配：

```bash
python3 /home/cl/data/agent-skills-library/analyze-xiaoaiclaw-eval-results/scripts/input_adapter.py "<eval_dir>"
```

3. 使用统一主干中的报告结构、分类标准和验证规则。
4. 统一主干会从 `normalized_eval.json` 导出 `评测结果简表.csv` 作为辅助明细；
   它不是最终报告，也不是问题分类的替代品。
5. `review.xlsx` 存在时，报告和分类确认后才允许回写。
6. `review.xlsx` 不存在时：
   - 仍输出完整 Markdown 报告；
   - 不创建假的 `review.xlsx`；
   - 输出 `评测结果分类.csv`、`analysis_categories.json`；
   - 保留 `评测结果简表.csv` 作为辅助浏览文件；
   - 报告标注 raw/annotation 缺失造成的证据边界。
6. taxonomy 以仓库根目录的 `rubric_evaluation/iot_eval_taxonomy.yaml` 为唯一来源。

## 统一输出

CSV 导出目录的最低输出集合：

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

正式报告必须包含：

```text
数据源与分析边界
评测基本信息
业务规范覆盖情况
评测结果总览
分数分布
并行执行指标
工具入参/出参规模
IoT 效率指标
一级归因分布
二级问题分类分布
代表 Case
未评分/失败 Case
评测器健康检查
关键结论与建议
```

## 旧脚本说明

本目录下的旧版 `extract_data.py`、`classify_violations.py`、
`extract_simplified_csv.py` 等脚本仅保留用于历史结果复现和兼容排查。
新分析不得将它们作为独立报告主流程，也不得使用它们维护第二套 taxonomy。
