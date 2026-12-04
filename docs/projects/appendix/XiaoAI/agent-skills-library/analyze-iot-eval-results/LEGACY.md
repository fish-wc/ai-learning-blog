# 旧版脚本说明

本目录下的旧版脚本仍保留，用于历史结果复现、字段排查和迁移期间的结果对照：

- `scripts/extract_data.py`
- `scripts/extract_simplified_csv.py`
- `scripts/classify_violations.py`
- `scripts/discover_taxonomy_drift.py`
- `scripts/analyze_parallel_metrics.py`
- `scripts/taxonomy_registry.py`

它们不再构成 `/analyze-iot-eval-results` 的正式分析主流程，也不得继续维护第二套 taxonomy 或独立的“评测简报”输出逻辑。

正式分析统一使用：

```text
/home/cl/data/agent-skills-library/analyze-xiaoaiclaw-eval-results
```

历史脚本如需复现旧结果，应在命令、产物和结论中明确标注“legacy”，避免与统一主干生成的报告混用。
