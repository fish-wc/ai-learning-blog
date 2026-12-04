"""追加式事件日志（events.jsonl）。

约定（方案 v0.10 §15 读写方矩阵）：
- 每次状态迁移追加一条事件，`seq` 从 1 开始连续递增；
- run_state.json 中的 `event_seq` 等于最后一条事件的 seq；
- 加载时校验序号连续性，断号即契约错误（exit 2），
  因为断号意味着日志被手工编辑或写盘不完整，状态不再可信。
"""

from __future__ import annotations

import json
from pathlib import Path


class EventLogError(Exception):
    """事件日志契约错误（exit 2）。"""


def load_events(log_path: str | Path) -> list[dict]:
    p = Path(log_path)
    if not p.exists():
        return []
    events: list[dict] = []
    with p.open("r", encoding="utf-8") as f:
        for lineno, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError as e:
                raise EventLogError(f"事件日志第 {lineno} 行不是合法 JSON: {p}") from e
    for expected, event in enumerate(events, start=1):
        if event.get("seq") != expected:
            raise EventLogError(
                f"事件序号不连续: 期望 seq={expected}，实际 {event.get('seq')!r}（{p}）"
            )
    return events


def append_event(log_path: str | Path, record: dict, seq: int) -> None:
    """追加一条事件；调用方负责提供连续 seq（先 load_events 再 +1）。"""
    record = dict(record, seq=seq)
    p = Path(log_path)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
