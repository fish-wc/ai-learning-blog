#!/usr/bin/env python3
"""[兼容包装器] 技能清单创建已并入正式快照命令，本脚本不再包含业务实现。

正式入口（方案 v0.10 阶段 0）：

    bin/ar snapshot --run <run_dir> --split-manifest <file>

技能清单（skill_manifest）由 snapshot 命令基于 run 配置的 target_skills
冻结生成，技能标识来自配置而非命令行 choices；旧脚本中
choices=['iot-control', 'iot-automation'] 的硬编码已随业务实现一并移除。

本包装器只打印迁移提示并 exit 2；不复制哈希 / 清单 / 写入逻辑。
"""
from __future__ import annotations

import argparse
import sys


def main() -> int:
    ap = argparse.ArgumentParser(
        description="兼容包装器：正式入口为 bin/ar snapshot --run <run_dir> "
                    "--split-manifest <file>")
    ap.add_argument("--skill-root", help="[已废弃] 技能根目录由 run 配置提供")
    ap.add_argument("--skill", action="append",
                    help="[已废弃] 技能标识由 run 配置 target_skills 提供")
    ap.add_argument("--output", help="[已废弃] 清单落在 run 目录内")
    args = ap.parse_args()  # noqa: F841 —— 仅为识别旧参数并给出迁移提示

    print("[迁移提示] scripts/create_manifest.py 已无独立实现：技能清单由 "
          "bin/ar snapshot 基于 run 配置（target_skills）冻结生成；"
          "请使用 bin/ar snapshot --run <run_dir> --split-manifest <file>。",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
