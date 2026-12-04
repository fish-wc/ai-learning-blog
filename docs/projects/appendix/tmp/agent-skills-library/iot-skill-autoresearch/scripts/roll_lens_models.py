#!/usr/bin/env python3
"""propose 多视角子智能体的模型指派：随机一个视角用强模型，其余用便宜模型。

背景（references/propose-design.md）：多视角并行提策略候选时，若固定让某个视角
用强模型，会把"视角差异"与"模型能力"耦合；随机指派使每个视角在长期里都获得
强模型覆盖，同时单批成本只多一次强模型调用。

用法：python3 -I scripts/roll_lens_models.py [--lenses A B ...] [--seed N]
      [--strong-name NAME] [--out FILE]
输出：JSON（stdout 与可选 --out）：
  {"seed": N, "seed_source": "rolled|provided", "strong_lens": "...",
   "assignments": {"rule-text": {"model": "strong", "backend": NAME},
                   "failure-chain": {"model": "haiku", "backend": "haiku"}, ...}}

--seed 给定时结果确定（同 seed 同指派）；未给定时现场摇一个并记录（可审计）。
本脚本是 propose 多视角流程（SKILL.md「propose 多视角子智能体」一节）的确定性
辅助，不属于 bin/ar 状态机，不写 run 产物。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import secrets
from datetime import datetime, timezone

DEFAULT_LENSES = ["rule-text", "failure-chain", "consistency", "adversarial",
                  "history"]


def assign(lenses: list[str], seed: int) -> dict[str, str]:
    """同 seed 同结果：以 sha256(seed, lens) 排序后取首位为强模型视角。"""
    ranked = sorted(
        lenses,
        key=lambda name: hashlib.sha256(
            f"{seed}:{name}".encode("utf-8")).hexdigest())
    return {"strong": ranked[0]}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--lenses", nargs="+", default=DEFAULT_LENSES)
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--strong-name", default="inherit-main-session",
                    help="强模型后端标注（如 opus/主会话模型；仅记录，不改调用）")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    lenses = list(dict.fromkeys(args.lenses))
    if not lenses:
        ap.error("--lenses 至少一个")
    if args.seed is None:
        seed = secrets.randbelow(2 ** 31 - 1) + 1
        source = "rolled"
    else:
        seed = args.seed
        source = "provided"

    strong = assign(lenses, seed)["strong"]
    assignments = {
        name: ({"model": "strong", "backend": args.strong_name}
               if name == strong
               else {"model": "haiku", "backend": "haiku"})
        for name in lenses
    }
    out = {
        "schema_version": "1.0.0",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "seed": seed,
        "seed_source": source,
        "strong_lens": strong,
        "assignments": assignments,
    }
    text = json.dumps(out, ensure_ascii=False, indent=2)
    print(text)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
