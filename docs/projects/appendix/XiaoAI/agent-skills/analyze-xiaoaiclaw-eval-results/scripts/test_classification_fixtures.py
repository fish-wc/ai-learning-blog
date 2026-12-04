#!/usr/bin/env python3
"""golden fixtures 回归测试：classify_pipeline --no-llm 在 15 个合成 case 上的分类断言。

用法：
    python3 test_classification_fixtures.py

流程：
1. 以 fixtures/classification_fixtures.json 为输入跑 classify_pipeline（--no-llm）；
2. 逐 case 对比 fixture_expectations 的 primary_category / classification_source /
   needs_human_review；
3. 任一不符打印差异并以非零码退出（供 CI/手动回归）。

fixtures 设计见分类优化方案 v1.0 §L4：每个 detector/路径至少 1 个正例，
含 L0 硬前置（SRE/FlowInterruption）、确定性 detector、semi 提升、tag 回退、
信号↔评测器冲突（EvaluatorTooStrict）。
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

# 不 resolve()：需经仓库 symlink 路径调用 pipeline，才能覆盖真实调用方式下的
# taxonomy 加载（resolve 后走库真实路径，taxonomy 会回退 fallback，门禁失效）
SCRIPT_DIR = Path(__file__).parent
FIXTURES = SCRIPT_DIR / "fixtures" / "classification_fixtures.json"
PIPELINE = SCRIPT_DIR / "classify_pipeline.py"


def main() -> int:
    with open(FIXTURES, "r", encoding="utf-8") as f:
        fixture = json.load(f)
    expectations = fixture["fixture_expectations"]

    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".json", delete=False, encoding="utf-8"
    ) as tmp:
        out_path = tmp.name

    proc = subprocess.run(
        [sys.executable, str(PIPELINE), str(FIXTURES), out_path, "--no-llm"],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        print("pipeline 运行失败：")
        print(proc.stdout)
        print(proc.stderr)
        return 2

    with open(out_path, "r", encoding="utf-8") as f:
        result = json.load(f)
    by_id = {c["case_id"]: c for c in result["cases"]}

    failures: list[str] = []
    for case_id, exp in expectations.items():
        got = by_id.get(case_id)
        if got is None:
            failures.append(f"{case_id}: 未出现在分类结果中")
            continue
        for field in ("primary_category", "classification_source", "needs_human_review"):
            if got.get(field) != exp[field]:
                failures.append(
                    f"{case_id}: {field} 期望 {exp[field]!r} 实际 {got.get(field)!r}"
                    f"（evidence: {str(got.get('evidence_summary'))[:120]}）"
                )

    # metadata 完整性抽查
    meta = result.get("metadata", {})
    if meta.get("problem_case_count") != len(expectations):
        failures.append(
            f"metadata.problem_case_count={meta.get('problem_case_count')} != {len(expectations)}"
        )
    if not isinstance(meta.get("review_queue"), list):
        failures.append("metadata.review_queue 缺失或非列表")
    # taxonomy 门禁：必须命中仓库 yaml（70 ids），回退内置清单说明 symlink 路径解析又坏了
    if meta.get("taxonomy_source") != "yaml":
        failures.append(
            f"metadata.taxonomy_source={meta.get('taxonomy_source')!r} != 'yaml'"
            "（taxonomy 回退内置清单；检查 classify_pipeline sys.path 是否保留 symlink 未解析路径）"
        )

    if failures:
        print(f"FAIL: {len(failures)} 处不符")
        for line in failures:
            print(f"  - {line}")
        return 1
    print(f"OK: {len(expectations)} 个 fixture 全部符合预期（--no-llm）")
    print(f"review_queue: {meta.get('review_queue')}")
    print(f"source_counts: {meta.get('classification_source_counts')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
