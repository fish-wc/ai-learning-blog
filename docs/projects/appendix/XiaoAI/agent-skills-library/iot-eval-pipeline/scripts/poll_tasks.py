#!/usr/bin/env python3
"""Poll batch_server task status until all specified tasks complete.

Usage:
    python3 poll_tasks.py --host HOST --port PORT --task-ids 1,2,3 [--interval 30]

Exits with code 0 when all tasks reach terminal state (done/error/stopped).
Prints final task status JSON to stdout on completion.
Each poll prints a one-line status update to stderr for monitoring.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
import urllib.error


def poll_once(base_url: str, task_ids: set[int]) -> dict[int, dict]:
    url = f"{base_url}/api/batch/tasks"
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as e:
        print(f"  [WARN] poll failed: {e}", file=sys.stderr)
        return {}

    tasks = data.get("tasks", [])
    result = {}
    for t in tasks:
        tid = t.get("id")
        if tid in task_ids:
            result[tid] = t
    return result


def is_terminal(status: str) -> bool:
    return status in ("done", "error", "stopped")


def main():
    parser = argparse.ArgumentParser(description="Poll batch_server until tasks complete")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8009)
    parser.add_argument("--task-ids", required=True, help="Comma-separated task IDs")
    parser.add_argument("--interval", type=int, default=30, help="Poll interval in seconds")
    args = parser.parse_args()

    base_url = f"http://{args.host}:{args.port}"
    task_ids = {int(x.strip()) for x in args.task_ids.split(",") if x.strip()}

    if not task_ids:
        print("ERROR: no task IDs specified", file=sys.stderr)
        sys.exit(1)

    print(f"Polling {len(task_ids)} tasks at {base_url} every {args.interval}s", file=sys.stderr)

    while True:
        task_states = poll_once(base_url, task_ids)

        if task_states:
            all_terminal = True
            status_parts = []
            for tid in sorted(task_ids):
                t = task_states.get(tid)
                if t:
                    status = t.get("status", "unknown")
                    processed = t.get("processed", 0)
                    total = t.get("total", 0)
                    status_parts.append(f"task#{tid}={status}({processed}/{total})")
                    if not is_terminal(status):
                        all_terminal = False
                else:
                    status_parts.append(f"task#{tid}=NOT_FOUND")
                    all_terminal = False

            print(f"  {' | '.join(status_parts)}", file=sys.stderr)

            if all_terminal:
                output = {
                    "status": "all_complete",
                    "tasks": [
                        {
                            "id": tid,
                            "name": task_states[tid].get("name", ""),
                            "status": task_states[tid].get("status", ""),
                            "task_dir": task_states[tid].get("task_dir", ""),
                            "total": task_states[tid].get("total", 0),
                            "processed": task_states[tid].get("processed", 0),
                            "failed": task_states[tid].get("failed", 0),
                        }
                        for tid in sorted(task_ids)
                        if tid in task_states
                    ],
                }
                json.dump(output, sys.stdout, ensure_ascii=False, indent=2)
                print()
                sys.exit(0)

        time.sleep(args.interval)


if __name__ == "__main__":
    main()
