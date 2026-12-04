#!/usr/bin/env python3
"""[兼容包装器] 候选静态检查正式实现为 autoresearch.lint.lint_candidate。

正式用法（阶段 3 compile 内部调用同一实现）：

    python3 scripts/validate_candidate.py --base <dir> --candidate <dir> \
        --report <file> [--protected-marker M]... [--extra-marker M]... \
        [--extra-marker-label L] [--run-id run-YYYYMMDD-NNNN]

变化要点：
- 受保护标记 / 技能特定标记不再硬编码（旧脚本内置 IoT 专属标记与
  choices=['iot-control', 'iot-automation']，均已移除）；标记由调用方
  按配置经 --protected-marker / --extra-marker 传入；
- 报告契约升级为 schemas/lint_report.schema.json：绑定 base/candidate
  内容哈希、added/modified/deleted/changed 文件清单、frontmatter 校验、
  引用与符号链接安全检查；ok 严格由 errors 推导；
- 旧版 report 字段（schema_version 'iot-skill-autoresearch/candidate-lint.v1'、
  changed_files 计数）不再兼容。

本包装器只解析旧参数并调用正式实现；不包含任何检查 / 哈希 / 校验逻辑。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT))

from autoresearch.runctl import ContractError  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(
        description="兼容包装器：候选静态检查（正式实现 autoresearch.lint）")
    ap.add_argument("--base", required=True)
    ap.add_argument("--candidate", required=True)
    ap.add_argument("--report", required=True)
    ap.add_argument("--skill",
                    help="[已废弃] 技能标识不再参与 lint；标记请用显式参数")
    ap.add_argument("--protected-marker", action="append", default=[],
                    dest="protected_markers")
    ap.add_argument("--extra-marker", action="append", default=[],
                    dest="extra_markers")
    ap.add_argument("--extra-marker-label", default="extra",
                    dest="extra_marker_label")
    ap.add_argument("--run-id", default=None, dest="run_id")
    args = ap.parse_args()

    if args.skill:
        print("[迁移提示] --skill 已废弃：lint 不区分技能；"
              "技能特定标记请经 --extra-marker 传入", file=sys.stderr)

    from autoresearch.lint import lint_candidate
    try:
        report = lint_candidate(
            args.base, args.candidate,
            protected_markers=tuple(args.protected_markers),
            extra_markers=tuple(args.extra_markers),
            extra_marker_label=args.extra_marker_label,
            run_id=args.run_id)
    except ContractError as e:
        print(f"[lint] 契约失败: {e}", file=sys.stderr)
        return 2

    out = Path(args.report).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
