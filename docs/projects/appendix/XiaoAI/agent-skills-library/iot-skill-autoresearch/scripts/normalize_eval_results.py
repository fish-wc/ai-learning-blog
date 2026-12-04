#!/usr/bin/env python3
"""[兼容包装器] 归一化正式入口已迁移，本脚本不再包含任何业务实现。

正式入口（精简方案 v0.12：归一化不再独立成命令，并入只读分析第一步）：

    bin/ar analyze prepare --run <run_dir> --eval-dir <eval_dir>

变化要点：
- evaluator、usable_rule 全部从 run 配置快照读取（不再取第一个 criterion、
  不再硬编码 score >= 3）；
- 归一化产物经唯一写入通道落在
  <run_dir>/normalized/baseline_normalized_eval.json，并同时生成
  analysis/evidence_pack.json（v0.12 只处理 analysis 反思切分，
  严格切分门禁：评测目录用例集必须与冻结 analysis 切分精确一致）；
- 空评测目录 fail-closed（exit 2），状态机不推进。

本包装器只解析旧参数、打印迁移提示并调用正式运行时；
--output/--summary 不再支持（产物路径由 run 目录约定决定）。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT))

from autoresearch.runctl import ContractError  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(
        description="兼容包装器：正式入口为 bin/ar analyze prepare "
                    "--run <run_dir> --eval-dir <eval_dir>")
    ap.add_argument("--input", required=True, help="最终评测导出目录（旧参数）")
    ap.add_argument("--run", required=True,
                    help="run 目录（新契约必需：evaluator / usable_rule / "
                         "冻结 analysis 切分来自其配置快照）")
    ap.add_argument("--output", help="[已废弃] 产物由 run 目录约定决定")
    ap.add_argument("--summary", help="[已废弃] 汇总已并入正式产物 summary 字段")
    args = ap.parse_args()

    print("[迁移提示] scripts/normalize_eval_results.py 已改为兼容包装器；"
          "v0.12 起归一化并入 analyze prepare，正式入口："
          "bin/ar analyze prepare --run <run_dir> --eval-dir <eval_dir>",
          file=sys.stderr)
    if args.output or args.summary:
        print("[迁移提示] --output/--summary 已废弃：产物经唯一写入通道落在 "
              "<run_dir>/normalized/baseline_normalized_eval.json", file=sys.stderr)

    from autoresearch.analyze import cmd_analyze_prepare
    try:
        return cmd_analyze_prepare(args.run, args.input)
    except ContractError as e:
        print(f"[analyze prepare] 契约失败: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
