#!/usr/bin/env python3
"""badcase 归因聚合：逐 case 子智能体归因 JSON + 初筛结果 → 汇总产物。

输入：
- <cases_dir>：逐 case 归因 JSON 目录（每文件一个 case，契约见 agents/case-analyst.md
  的输出 JSON；LLM 分析产物）；
- <prefilter_result.json>：scripts/prefilter_env.py 的初筛结果。

输出 <out_dir>/badcase_attribution.json：
- recs：case_id → 归因记录（LLM 结果原样保留 + source=llm；
  初筛剔除的环境 case 合成 source=prefilter 记录）；
- category_ids：五分类 → case_id 列表；
- summary：总数 / 来源分布 / 五分类分布 / 置信度分布 / escape 标记。

用法：python3 -I aggregate_case_analysis.py <cases_dir> <prefilter_result.json> <out_dir>

本脚本是 badcase 逐 case 归因分析（SKILL.md「badcase 逐 case 归因分析」一节）
的确定性辅助，不属于 bin/ar 状态机，不写 run 产物。
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

CATEGORIES = ["误路由问题", "业务问题", "评测器问题", "环境问题"]
# 2026-11-30 口径合并：规则冲突/规则有写但没执行 → 业务问题（旧产物兼容映射）
LEGACY_CATEGORY_MAP = {"规则冲突": "业务问题", "规则有写但没执行": "业务问题"}
REQUIRED_FIELDS = ["case_id", "primary_category", "root_cause", "confidence"]
ESCAPE_VALUES = {"reasoning_insufficient", "new_pattern"}


def main() -> None:
    if len(sys.argv) != 4:
        print(__doc__)
        sys.exit(2)
    cases_dir = Path(sys.argv[1])
    prefilter_path = Path(sys.argv[2])
    out_dir = Path(sys.argv[3])

    prefilter = json.loads(prefilter_path.read_text(encoding="utf-8"))
    pre_by_id = {p["case_id"]: p for p in prefilter}

    recs: dict[str, dict] = {}
    errors: list[str] = []

    # 初筛 env 记录（合成，不依赖 LLM 输出）
    for cid, p in pre_by_id.items():
        if p["verdict"] == "env":
            recs[cid] = {
                "case_id": cid,
                "primary_category": "环境问题",
                "skill_scope": "环境",
                "root_cause": f"初筛确定性命中环境硬信号：{p['signal']}",
                "rule_coverage": "",
                "evidence_quote": "",
                "evidence_sources": ["prefilter"],
                "confidence": "high",
                "escape": None,
                "source": "prefilter",
                "prefilter_signal": p["signal"],
            }

    # 逐 case LLM 归因
    for f in sorted(cases_dir.glob("*.json")):
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            errors.append(f"{f.name}: JSON 解析失败: {e}")
            continue
        for field in REQUIRED_FIELDS:
            if field not in rec or rec[field] in (None, ""):
                errors.append(f"{f.name}: 缺少必填字段 {field!r}")
        cat = rec.get("primary_category")
        if cat in LEGACY_CATEGORY_MAP:
            rec["primary_category"] = LEGACY_CATEGORY_MAP[cat]
            cat = rec["primary_category"]
        if cat not in CATEGORIES:
            errors.append(f"{f.name}: primary_category 非法: {cat!r}")
        esc = rec.get("escape")
        if esc is not None and esc not in ESCAPE_VALUES:
            errors.append(f"{f.name}: escape 非法: {esc!r}")
        cid = rec.get("case_id") or f.stem
        if cid in recs and recs[cid].get("source") == "prefilter":
            errors.append(f"{f.name}: case {cid} 已被初筛判环境，不应再有 LLM 归因")
            continue
        rec.setdefault("case_id", cid)
        rec["source"] = "llm"
        recs[cid] = rec

    # 初筛 pass 但缺 LLM 归因的 case 显式标记
    missing = [cid for cid, p in pre_by_id.items()
               if p["verdict"] == "pass" and cid not in recs]
    for cid in missing:
        errors.append(f"case {cid}: 初筛通过但缺 LLM 归因 JSON")

    category_ids = {c: sorted(cid for cid, r in recs.items()
                              if r.get("primary_category") == c)
                    for c in CATEGORIES}
    out = {
        "schema_version": "1.0.0",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "summary": {
            "total": len(recs),
            "source": dict(Counter(r["source"] for r in recs.values())),
            "by_category": {c: len(v) for c, v in category_ids.items()},
            "by_confidence": dict(Counter(r.get("confidence") for r in recs.values())),
            "escape_flagged": sorted(
                cid for cid, r in recs.items() if r.get("escape")),
        },
        "category_ids": category_ids,
        "recs": recs,
    }
    if errors:
        out["errors"] = errors
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "badcase_attribution.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=1),
                        encoding="utf-8")
    print(f"聚合完成：{len(recs)} 例 → {out_path}")
    for c in CATEGORIES:
        print(f"  {c}: {len(category_ids[c])}")
    if missing or errors:
        print(f"\n警告 {len(errors)} 条（已记入产物 errors 字段）:")
        for e in errors[:20]:
            print(f"  - {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
