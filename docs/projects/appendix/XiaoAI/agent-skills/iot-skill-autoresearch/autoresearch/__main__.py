"""bin/ar 的模块入口：正式命令 + 2 条只读辅助命令（run show / run events）。

精简方案 v0.12 最小闭环 CLI：
run create → snapshot → analyze prepare/collect → propose → compile →
（外部发布 / 评测）→ compare --split selection → gate →
compare --split holdout → holdout → stage → promote --apply。

统一 exit code（v0.12 §15.3）：
- 0 = 成功；
- 1 = 业务结论成立但不通过（如候选被门禁 / holdout 拒绝）；
- 2 = 契约 / 数据失败（缺文件、schema 不合法、哈希不一致、证据不完整）；
- 3 = 前置状态不满足或非法状态迁移。

Agent 遇非零即停止继续推进；不能把 exit 2 / 3 改写成低分。
"""

from __future__ import annotations

import argparse
import json
import sys

from .lib.artifacts import ArtifactConflictError
from .lib.events import EventLogError
from .lib.lock import LockUnavailable
from .lib.schema import SchemaError
from .runctl import ContractError, RunControl, TransitionError, create_run

EXIT_OK = 0
EXIT_BUSINESS_REJECT = 1
EXIT_CONTRACT_ERROR = 2
EXIT_PRECONDITION_FAILED = 3


def _cmd_run_show(args) -> int:
    rc = RunControl(args.run)
    state = rc.load_state()
    summary = {
        "run_id": state["run_id"],
        "state": state["state"],
        "event_seq": state["event_seq"],
        "target_skill": state["target_skill"],
        "current_skill": state["current_skill"],
        "best_skill": state["best_skill"],
        "live_skill": state["live_skill"],
        "blocking": state["blocking"],
        "updated_at": state["updated_at"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return EXIT_OK


def _cmd_run_events(args) -> int:
    rc = RunControl(args.run)
    for event in rc.load_events():
        print(json.dumps(event, ensure_ascii=False, sort_keys=True))
    return EXIT_OK


def _cmd_run_create(args) -> int:
    run_dir, result = create_run(args.config, run_id=args.run_id)
    if result == "skipped_identical":
        print(f"[run create] run 已存在且配置一致，幂等跳过: {run_dir}")
    else:
        print(f"[run create] 已创建 run: {run_dir}（状态 created）")
    return EXIT_OK


def _cmd_snapshot(args) -> int:
    from .snapshot import cmd_snapshot
    return cmd_snapshot(args.run, args.split_manifest)


def _cmd_analyze_prepare(args) -> int:
    from .analyze import cmd_analyze_prepare
    return cmd_analyze_prepare(args.run, args.eval_dir)


def _cmd_analyze_collect(args) -> int:
    from .analyze import cmd_analyze_collect
    return cmd_analyze_collect(args.run, args.draft)


def _cmd_propose(args) -> int:
    from .propose import cmd_propose
    return cmd_propose(args.run, args.draft)


def _cmd_compile(args) -> int:
    from .compile import cmd_compile
    return cmd_compile(args.run, args.candidate)


def _cmd_compare(args) -> int:
    from .compare import cmd_compare
    return cmd_compare(args.run, args.candidate, args.split,
                       args.baseline_eval, args.candidate_eval,
                       binding_proof=args.binding_proof)


def _cmd_gate(args) -> int:
    from .gate import cmd_gate
    return cmd_gate(args.run, facts_path=args.facts,
                    candidate_id=args.candidate)


def _cmd_holdout(args) -> int:
    from .gate import cmd_holdout
    return cmd_holdout(args.run, args.candidate)


def _cmd_stage(args) -> int:
    from .stage import cmd_stage
    return cmd_stage(args.run, args.candidate)


def _cmd_promote(args) -> int:
    from .stage import cmd_promote
    return cmd_promote(args.run, args.candidate, approval=args.approval,
                       expected_current_hash=args.expected_current_hash,
                       apply=args.apply)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ar", description="iot-skill-autoresearch 本地 CLI（精简方案 v0.12 运行时）")
    sub = parser.add_subparsers(dest="group", required=True)

    p_run = sub.add_parser("run", help="运行创建与只读查询")
    run_sub = p_run.add_subparsers(dest="command", required=True)
    p = run_sub.add_parser("create", help="创建运行（配置校验 → created）")
    p.add_argument("--config", required=True)
    p.add_argument("--run-id", default=None)
    p.set_defaults(func=_cmd_run_create)
    p = run_sub.add_parser("show", help="只读显示 run 状态与技能引用摘要")
    p.add_argument("--run", required=True)
    p.set_defaults(func=_cmd_run_show)
    p = run_sub.add_parser("events", help="只读转储事件日志")
    p.add_argument("--run", required=True)
    p.set_defaults(func=_cmd_run_events)

    p = sub.add_parser("snapshot", help="技能快照 + 切分冻结（→ baseline_frozen）")
    p.add_argument("--run", required=True)
    p.add_argument("--split-manifest", required=True)
    p.set_defaults(func=_cmd_snapshot)

    p_analyze = sub.add_parser(
        "analyze",
        help="只读分析：prepare 生成证据包 → Agent 起草 → collect 校验落盘")
    analyze_sub = p_analyze.add_subparsers(dest="command", required=True)
    p = analyze_sub.add_parser(
        "prepare", help="确定性证据包（analysis 切分归一化 + 轨迹事实 + 章节清单）")
    p.add_argument("--run", required=True)
    p.add_argument("--eval-dir", required=True,
                   help="基线最终评测目录（当前生效技能的 analysis 切分评测结果）")
    p.set_defaults(func=_cmd_analyze_prepare)
    p = analyze_sub.add_parser(
        "collect", help="校验分析草稿并落盘 EvidenceSet（→ evidence_ready）")
    p.add_argument("--run", required=True)
    p.add_argument("--draft", required=True,
                   help="Agent 基于 evidence_pack.json 起草的 analysis_draft.json")
    p.set_defaults(func=_cmd_analyze_collect)

    p = sub.add_parser("propose", help="校验 EditProposal 草稿并落盘（→ proposal_ready）")
    p.add_argument("--run", required=True)
    p.add_argument("--draft", required=True,
                   help="Agent 基于 EvidenceSet 起草的 EditProposal（多编辑）")
    p.set_defaults(func=_cmd_propose)

    p = sub.add_parser("compile", help="唯一锚点应用 + 候选编译 + lint（→ candidate_ready）")
    p.add_argument("--run", required=True)
    p.add_argument("--candidate", required=True)
    p.set_defaults(func=_cmd_compile)

    p = sub.add_parser(
        "compare",
        help="候选与当前版本的配对比较（selection / holdout；不推进状态机）")
    p.add_argument("--run", required=True)
    p.add_argument("--candidate", required=True)
    p.add_argument("--split", required=True, choices=["selection", "holdout"])
    p.add_argument("--baseline-eval", required=True,
                   help="当前版本（比较对象）在该切分上的最终评测目录")
    p.add_argument("--candidate-eval", required=True,
                   help="候选在该切分上的最终评测目录")
    p.add_argument("--binding-proof", default=None,
                   help="远程环境实际加载候选哈希的绑定证明 JSON"
                        "（缺失则 binding.verified=false，门禁只能 blocked）")
    p.set_defaults(func=_cmd_compare)

    p = sub.add_parser("gate", help="selection 门禁判定（唯一写 gate_decision.json / rejections.jsonl）")
    p.add_argument("--run", required=True)
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--facts", default=None,
                     help="门禁事实 JSON（人工 / 测试提供）")
    src.add_argument("--candidate", default=None,
                     help="派生模式：读取 candidates/<cid>/compare_selection.json 构建事实")
    p.set_defaults(func=_cmd_gate)

    p = sub.add_parser("holdout", help="holdout 判定（唯一写 holdout_decision.json；regressed 入拒绝记录）")
    p.add_argument("--run", required=True)
    p.add_argument("--candidate", required=True)
    p.set_defaults(func=_cmd_holdout)

    p = sub.add_parser("stage", help="暂存 accept + holdout confirmed 候选（更新 best_skill）")
    p.add_argument("--run", required=True)
    p.add_argument("--candidate", required=True)
    p.set_defaults(func=_cmd_stage)

    p = sub.add_parser("promote", help="受控发布（--apply + approval + expected hash + 环境锁 + 备份回滚）")
    p.add_argument("--run", required=True)
    p.add_argument("--candidate", required=True)
    p.add_argument("--apply", action="store_true",
                   help="显式确认真实写入当前生效技能文件（缺失则阻断）")
    p.add_argument("--approval", default=None)
    p.add_argument("--expected-current-hash", default=None)
    p.set_defaults(func=_cmd_promote)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except TransitionError as e:
        print(f"[ar] 前置状态不满足 / 非法状态迁移: {e}", file=sys.stderr)
        return EXIT_PRECONDITION_FAILED
    except (ContractError, SchemaError, ArtifactConflictError,
            EventLogError, LockUnavailable) as e:
        print(f"[ar] 契约 / 数据失败: {e}", file=sys.stderr)
        return EXIT_CONTRACT_ERROR
    except FileNotFoundError as e:
        print(f"[ar] 契约 / 数据失败: 缺少文件 {e}", file=sys.stderr)
        return EXIT_CONTRACT_ERROR


if __name__ == "__main__":
    sys.exit(main())
