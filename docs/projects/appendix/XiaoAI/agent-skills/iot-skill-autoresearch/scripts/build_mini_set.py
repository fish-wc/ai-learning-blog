#!/usr/bin/env python3
"""小迭代 mini 集装配（大迭代-小迭代节奏的确定性采样器；设计正本 references/iteration-cadence.md）。

mini 集 = 业务类待修 badcase（全量） + 环境类 badcase（少量抽样，环境对照面）
        + goodcase（少量抽样，回归护栏）。采样排序后按固定 seed，manifest 留痕可复现。

用法：
  python3 -I build_mini_set.py \
      --business <ids文件或id> [--business ...] \
      [--env <ids文件或id> ...] [--good <ids文件或id> ...] \
      --raw-pool <记录jsonl> [--raw-pool ...] \
      --out <目录> [--env-n 4] [--good-n 6] [--seed 20261203]

输出：
  <out>/mini_set.jsonl         —— 逐行一个 [rec] 原始记录（request_id 匹配 raw-pool，先到先得）
  <out>/mini_set_manifest.json —— 桶归属、seed、缺失清单（missing_records 须人工兜底，禁止静默丢弃）

本脚本是大迭代-小迭代节奏的确定性辅助，不属于 bin/ar 状态机、不写 run 产物。
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_SEED = 20261203


def load_ids(values: list[str]) -> list[str]:
    ids: list[str] = []
    for v in values:
        p = Path(v)
        if p.is_file():
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    ids.append(line)
        else:
            ids.append(v)
    return ids


def sample(ids: list[str], n: int, rng: random.Random) -> list[str]:
    uniq = sorted(set(ids))
    if len(uniq) <= n:
        return uniq
    return sorted(rng.sample(uniq, n))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--business", nargs="+", required=True,
                    help="业务类待修 badcase（ids 文件或逐个 id；全量选入）")
    ap.add_argument("--env", nargs="*", default=[],
                    help="环境类 badcase 候选池（抽样 env-n 条作环境对照面）")
    ap.add_argument("--good", nargs="*", default=[],
                    help="goodcase 候选池（抽样 good-n 条作回归护栏，优先同场景稳定通过例）")
    ap.add_argument("--raw-pool", nargs="+", required=True,
                    help="原始记录 jsonl（每行 [rec] 数组；按 request_id 匹配）")
    ap.add_argument("--out", required=True)
    ap.add_argument("--env-n", type=int, default=4)
    ap.add_argument("--good-n", type=int, default=6)
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    args = ap.parse_args()

    business = sorted(set(load_ids(args.business)))
    if not business:
        print("[build_mini_set] 业务类待修 badcase 为空——mini 集失去奖励信号主体", file=sys.stderr)
        return 2

    rng = random.Random(args.seed)
    env_ids = sample(load_ids(args.env), args.env_n, rng) if args.env else []
    good_ids = sample(load_ids(args.good), args.good_n, rng) if args.good else []
    want = business + env_ids + good_ids

    # 装配原始记录（先到先得；missing 留痕）
    records: dict[str, str] = {}
    for pool in args.raw_pool:
        for line in Path(pool).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rid = json.loads(line)[0].get("request_id")
            except Exception:
                continue
            if rid in want and rid not in records:
                records[rid] = line
    missing = [c for c in want if c not in records]
    if not records:
        print("[build_mini_set] raw-pool 中没有任何命中记录（request_id 匹配失败）", file=sys.stderr)
        return 2

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "mini_set.jsonl").write_text(
        "\n".join(records[c] for c in want if c in records) + "\n", encoding="utf-8")
    manifest = {
        "schema_version": "1.0.0",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "created_by": "build_mini_set.py",
        "policy": "iteration-cadence@references/iteration-cadence.md",
        "seed": args.seed,
        "counts": {"business": len(business), "env_sample": len(env_ids),
                   "good_sample": len(good_ids), "records_written": len(records)},
        "buckets": {"business": business, "env_sample": env_ids, "good_sample": good_ids},
        "missing_records": missing,
        "raw_pool": args.raw_pool,
    }
    (out / "mini_set_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"[build_mini_set] records={len(records)} "
          f"(business={len(business)} env={len(env_ids)} good={len(good_ids)}) → {out}/mini_set.jsonl")
    if missing:
        print(f"[build_mini_set] ⚠️ missing_records={len(missing)}：{missing}", file=sys.stderr)
        print("[build_mini_set] ⚠️ 缺失 case 不得静默丢弃：补记录池或对缺失面改用全量兜底", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
