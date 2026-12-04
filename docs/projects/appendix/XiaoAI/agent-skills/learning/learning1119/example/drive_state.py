#!/usr/bin/env python3
"""教学捷径：直接驱动状态机事件（请勿在真实流程中使用）。

propose / compile 已经是正式命令（走 bin/ar），本脚本只剩两个正当用途：

1. 演示 `resume`——blocked → 回到进入前状态，目前没有对应 CLI 命令，
   只能像 tests/test_cli.py 那样用 RunControl.transition 驱动；
2. 速览门禁分支（blocked / reject）时快速把状态推到 candidate_ready，
   省掉完整的 propose → compile 链路（仅限教学演示）。

用法：
    python3 drive_state.py <run_dir> <event> [<event> ...]
例如（blocked → staged 后重试 promote）：
    python3 drive_state.py runs/run-20261119-0001 resume
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, "/home/zzy/code/agent-skills-library/iot-skill-autoresearch")
from autoresearch.runctl import RunControl  # noqa: E402


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    run_dir = Path(sys.argv[1])
    rc = RunControl(run_dir)
    for event in sys.argv[2:]:
        rc.transition(event, actor="learning-demo@test")
        state = json.loads(
            (run_dir / "run_state.json").read_text(encoding="utf-8"))["state"]
        print(f"[drive] event={event} → state={state}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
