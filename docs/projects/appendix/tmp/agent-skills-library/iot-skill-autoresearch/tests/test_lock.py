"""文件锁测试：锁不可用 fail-closed、释放后可重入、异常时上下文管理器释放。"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT))

from autoresearch.lib.lock import FileLock, LockUnavailable  # noqa: E402


class TestFileLock(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ar-lock-"))
        self.lock_path = self.tmp / "locks" / "iot-preview.lock"

    def test_double_acquire_fails_closed(self):
        first = FileLock(self.lock_path, holder="run-a").acquire()
        with self.assertRaises(LockUnavailable):
            FileLock(self.lock_path, holder="run-b").acquire()
        first.release()
        # 释放后可重入
        FileLock(self.lock_path, holder="run-b").acquire().release()

    def test_lock_file_records_holder(self):
        with FileLock(self.lock_path, holder="promote:run-20261019-0001:cand-1"):
            meta = json.loads(self.lock_path.read_text(encoding="utf-8"))
            self.assertEqual(meta["holder"], "promote:run-20261019-0001:cand-1")
            self.assertIn("pid", meta)
        self.assertFalse(self.lock_path.exists())

    def test_context_manager_releases_on_exception(self):
        with self.assertRaises(RuntimeError):
            with FileLock(self.lock_path, holder="x"):
                raise RuntimeError("boom")
        self.assertFalse(self.lock_path.exists())

    def test_no_stale_breaking(self):
        # 锁文件即使内容陈旧也一律视为被持有（刻意不自动清理）
        self.lock_path.parent.mkdir(parents=True)
        self.lock_path.write_text('{"holder": "ghost", "pid": 1}', encoding="utf-8")
        with self.assertRaises(LockUnavailable):
            FileLock(self.lock_path, holder="run-b").acquire()


if __name__ == "__main__":
    unittest.main()
