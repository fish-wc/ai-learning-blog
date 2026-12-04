"""manifests.py 上游哈希链加载器定点测试（精简方案 v0.12 单目标技能）：

- split manifest：schema / run_id / 冻结内容哈希三重校验，篡改即拒绝；
- skill manifest：run_id、skill_name / skill_root 与配置 target_skill 一致、
  逐文件内容哈希重算、聚合 skill_hash 重算、run_state 冻结引用比对
  （upstream 以及 current_skill / live_skill 的基线引用）。
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT))
sys.path.insert(0, str(SKILL_ROOT / "tests"))

import _helpers as H  # noqa: E402
from autoresearch.manifests import (load_and_verify_skill_manifest,  # noqa: E402
                                    load_and_verify_split_manifest)
from autoresearch.runctl import ContractError, RunControl  # noqa: E402

AR = SKILL_ROOT / "bin" / "ar"
RUN_ID = "run-20261019-0001"


class ManifestCliCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ar-manifests-"))
        self.config_path = H.write_config(self.tmp, H.base_config(self.tmp))
        self.split_path = H.write_split_manifest(self.tmp, H.split_manifest())
        self.run_dir = self.tmp / "runs" / RUN_ID
        for cmd in (["run", "create", "--config", str(self.config_path),
                     "--run-id", RUN_ID],
                    ["snapshot", "--run", str(self.run_dir),
                     "--split-manifest", str(self.split_path)]):
            proc = subprocess.run([str(AR), *cmd], capture_output=True, text=True,
                                  cwd=self.tmp)
            self.assertEqual(proc.returncode, 0,
                             msg=f"{cmd}\nstderr: {proc.stderr}")
        self.rc = RunControl(self.run_dir)

    def _rewrite(self, rel, mutate):
        path = self.run_dir / rel
        payload = json.loads(path.read_text(encoding="utf-8"))
        mutate(payload)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        return payload


class TestLoadAndVerifySplitManifest(ManifestCliCase):
    def test_valid_manifest_loads(self):
        manifest = load_and_verify_split_manifest(self.rc)
        self.assertEqual(manifest["run_id"], RUN_ID)
        self.assertEqual(len(manifest["splits"]["analysis"]["case_ids"]), 3)

    def test_missing_manifest_fails_closed(self):
        (self.run_dir / "split_manifest.json").unlink()
        with self.assertRaisesRegex(ContractError, "缺少冻结切分清单"):
            load_and_verify_split_manifest(self.rc)

    def test_run_id_mismatch_rejected(self):
        self._rewrite("split_manifest.json",
                      lambda m: m.update(run_id="run-20261019-9999"))
        with self.assertRaisesRegex(ContractError, "run_id"):
            load_and_verify_split_manifest(self.rc)

    def test_tampered_content_rejected_by_frozen_hash(self):
        self._rewrite("split_manifest.json",
                      lambda m: m.update(dataset_version="2099-01-01"))
        with self.assertRaisesRegex(ContractError, "篡改"):
            load_and_verify_split_manifest(self.rc)

    def test_schema_invalid_rejected(self):
        self._rewrite("split_manifest.json", lambda m: m.pop("splits"))
        with self.assertRaisesRegex(ContractError, "契约校验失败"):
            load_and_verify_split_manifest(self.rc)

    def test_split_overlap_rejected(self):
        def mutate(m):
            m["splits"]["holdout"]["case_ids"].append("case-001")
        self._rewrite("split_manifest.json", mutate)
        with self.assertRaisesRegex(ContractError, "重叠"):
            load_and_verify_split_manifest(self.rc)


class TestLoadAndVerifySkillManifest(ManifestCliCase):
    def test_valid_manifest_loads(self):
        manifest = load_and_verify_skill_manifest(self.rc)
        self.assertEqual(manifest["skill_name"], "iot-demo")
        self.assertEqual(manifest["run_id"], RUN_ID)

    def test_missing_manifest_fails_closed(self):
        (self.run_dir / "skill_manifest.json").unlink()
        with self.assertRaisesRegex(ContractError, "缺少技能冻结清单"):
            load_and_verify_skill_manifest(self.rc)

    def test_tampered_skill_hash_rejected(self):
        self._rewrite("skill_manifest.json",
                      lambda m: m.update(skill_hash="sha256:" + "0" * 64))
        with self.assertRaisesRegex(ContractError, "清单被篡改"):
            load_and_verify_skill_manifest(self.rc)

    def test_tampered_path_hash_rejected(self):
        def mutate(m):
            m["paths"][0]["sha256"] = "sha256:" + "0" * 64
        self._rewrite("skill_manifest.json", mutate)
        with self.assertRaisesRegex(ContractError, "基线漂移"):
            load_and_verify_skill_manifest(self.rc)

    def test_skill_file_drift_rejected(self):
        skill_md = self.tmp / "iot-demo" / "SKILL.md"
        skill_md.write_text("# demo skill v2\n", encoding="utf-8")
        with self.assertRaisesRegex(ContractError, "基线漂移"):
            load_and_verify_skill_manifest(self.rc)

    def test_skill_file_deleted_rejected(self):
        (self.tmp / "iot-demo" / "references" / "routing.md").unlink()
        with self.assertRaisesRegex(ContractError, "声明的文件缺失"):
            load_and_verify_skill_manifest(self.rc)

    def test_run_id_mismatch_rejected(self):
        self._rewrite("skill_manifest.json",
                      lambda m: m.update(run_id="run-20261019-9999"))
        with self.assertRaisesRegex(ContractError, "run_id"):
            load_and_verify_skill_manifest(self.rc)

    def test_skill_name_mismatch_rejected(self):
        self._rewrite("skill_manifest.json",
                      lambda m: m.update(skill_name="iot-other"))
        with self.assertRaisesRegex(ContractError, "技能名"):
            load_and_verify_skill_manifest(self.rc)

    def test_skill_root_mismatch_rejected(self):
        self._rewrite("skill_manifest.json",
                      lambda m: m.update(skill_root=str(self.tmp / "elsewhere")))
        with self.assertRaisesRegex(ContractError, "skill_root"):
            load_and_verify_skill_manifest(self.rc)

    def test_current_skill_ref_drift_rejected(self):
        def mutate(s):
            s["current_skill"]["skill_hash"] = "sha256:" + "1" * 64
        self._rewrite("run_state.json", mutate)
        with self.assertRaisesRegex(ContractError, "current_skill"):
            load_and_verify_skill_manifest(self.rc)

    def test_live_skill_ref_drift_rejected(self):
        def mutate(s):
            s["live_skill"]["skill_hash"] = "sha256:" + "2" * 64
        self._rewrite("run_state.json", mutate)
        with self.assertRaisesRegex(ContractError, "live_skill"):
            load_and_verify_skill_manifest(self.rc)


if __name__ == "__main__":
    unittest.main()
