"""文件锁：O_EXCL 原子创建；锁不可用即失败（fail-closed）。

用于两级互斥：
1. run 目录内的 `.run.lock`：串行化对 run_state / 事件日志的写操作；
2. 共享预览环境锁（`locks/<lock_key>.lock`）：promote / 远程发布期间的
   环境互斥（方案 v0.10 §17 P1：锁不可用立即 blocked，不进入评测结论）。

刻意不做陈旧锁自动清理：锁文件存在一律视为被持有，由人工确认后删除，
避免把他人未完成的受控操作误判为可占用。
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path


class LockUnavailable(Exception):
    """锁不可用（exit 2）。"""


class FileLock:
    def __init__(self, path: str | Path, holder: str):
        self.path = Path(path)
        self.holder = holder
        self.acquired = False

    def acquire(self) -> "FileLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError as e:
            raise LockUnavailable(f"锁不可用: {self.path}（已存在持有者，需人工确认后移除）") from e
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "holder": self.holder,
                    "pid": os.getpid(),
                    "acquired_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                },
                f,
                ensure_ascii=False,
            )
        self.acquired = True
        return self

    def release(self) -> None:
        if self.acquired:
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
            self.acquired = False

    def __enter__(self) -> "FileLock":
        return self.acquire()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()
