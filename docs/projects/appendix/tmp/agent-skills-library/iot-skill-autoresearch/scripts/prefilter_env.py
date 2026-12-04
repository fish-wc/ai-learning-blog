#!/usr/bin/env python3
"""badcase 初筛：确定性剔除明显环境类 case，只有业务嫌疑 case 才进子智能体逐 case 分析。

环境硬信号（命中任一即判 环境问题，不进 LLM）：
1. 故障话术："小爱出现了点问题" / "小爱刚出了点问题" / "小爱出现问题" /
   "请稍后再试" 等同模板话术出现在 agent_output 或评测回复中
   （人工复核确认：该话术本质是环境/通路问题；口径与
   scripts/prefilter_patch_effect.py 同一正则）；
2. 评测缺失：无 eval_result.json 或 final_score 为 null（评测未计分）；
3. 平台崩溃签名：轨迹 session_id 为空且零工具调用（同构簇经验签名）。

用法：python3 -I prefilter_env.py <case_root> <case_id> [<case_id> ...] [--out <file>]
输出：每行 "case_id | env|pass | 命中信号"，并写 <out>（默认 prefilter_result.json）。

本脚本是 badcase 逐 case 归因分析（SKILL.md「badcase 逐 case 归因分析」一节）
的确定性辅助，不属于 bin/ar 状态机，不写 run 产物。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

PHRASE_PAT = re.compile(
    r"小爱出现了?点问题|小爱刚出了?点问题|小爱出现问题|小爱出问题|请稍后再试")


def inspect(case_root: Path, cid: str) -> tuple[str, str]:
    d = case_root / cid
    texts: list[str] = []
    # 1) 故障话术
    tj = d / "trajectory.json"
    agent_output = ""
    if tj.exists():
        try:
            t = json.loads(tj.read_text(encoding="utf-8"))
            agent_output = str(t.get("agent_output") or "")
        except Exception:
            agent_output = ""
    er = d / "eval_result.json"
    er_text = er.read_text(encoding="utf-8") if er.exists() else ""
    texts.append(agent_output)
    # 故障话术出现于 agent_output 或评测记录全文（评测器描述的用户可见回复）
    # → 环境（含"轨迹有业务收尾但用户所见是故障话术"的通路落差情形）
    for t in texts:
        if PHRASE_PAT.search(t or ""):
            return "env", "fault_phrase:agent_output"
    if er.exists() and PHRASE_PAT.search(er_text):
        return "env", "fault_phrase:eval_record"
    # 2) 评测缺失/未计分
    if not er.exists():
        return "env", "missing_eval_result"
    try:
        score = json.loads(er_text).get("result", {}).get("final_score")
    except Exception:
        score = None
    if score is None:
        return "env", "unscored"
    # 3) 平台崩溃签名
    if tj.exists():
        try:
            t = json.loads(tj.read_text(encoding="utf-8"))
            traj = t.get("trajectory") or []
            sid = str(t.get("session_id") or "")
            n_tool = sum(
                1 for e in traj
                if isinstance(e, dict) and e.get("role") == "assistant"
                and isinstance(e.get("content"), list)
                and any(isinstance(b, dict) and b.get("type") == "toolCall"
                        for b in e["content"]))
            if not sid and n_tool == 0 and len(traj) <= 4:
                return "env", "platform_crash_signature"
        except Exception:
            pass
    return "pass", "-"


def main() -> None:
    args = sys.argv[1:]
    out_path = Path("prefilter_result.json")
    if "--out" in args:
        i = args.index("--out")
        out_path = Path(args[i + 1])
        del args[i:i + 2]
    if not args:
        print(__doc__)
        sys.exit(2)
    root = Path(args[0])
    cids = args[1:]
    out = []
    for cid in cids:
        verdict, signal = inspect(root, cid)
        out.append({"case_id": cid, "verdict": verdict, "signal": signal})
        print(f"{cid[:12]} | {verdict} | {signal}")
    n_env = sum(1 for o in out if o["verdict"] == "env")
    print(f"\n初筛结果：环境剔除 {n_env} / 进子智能体 {len(out) - n_env}")
    out_path.write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"已写入 {out_path}")


if __name__ == "__main__":
    main()
