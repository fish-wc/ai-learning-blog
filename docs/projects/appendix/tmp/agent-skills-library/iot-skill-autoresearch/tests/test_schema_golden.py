"""golden 契约测试：六份核心 schema 的 valid / invalid 样例（阶段 0 交付物之一）。"""

import sys
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT))
sys.path.insert(0, str(SKILL_ROOT / "tests"))

from autoresearch.lib.schema import (SchemaError, check_schema_subset,  # noqa: E402
                                     load_json, validate)
from autoresearch.runctl import ContractError  # noqa: E402
from autoresearch.snapshot import validate_split_manifest  # noqa: E402

SCHEMAS_DIR = SKILL_ROOT / "schemas"
GOLDEN_DIR = SKILL_ROOT / "tests" / "golden"


class TestSchemaSubset(unittest.TestCase):
    """schema 作者不得越出标准库校验器的受控子集。"""

    def test_all_schemas_within_subset(self):
        for schema_path in sorted(SCHEMAS_DIR.glob("*.schema.json")):
            with self.subTest(schema=schema_path.name):
                check_schema_subset(load_json(schema_path))


class TestGoldenFiles(unittest.TestCase):
    """每个 schema 的 valid.json 必须通过；invalid-*.json 必须被拒绝。"""

    def test_golden(self):
        for golden in sorted(GOLDEN_DIR.iterdir()):
            schema = load_json(SCHEMAS_DIR / f"{golden.name}.schema.json")
            for sample in sorted(golden.glob("*.json")):
                instance = load_json(sample)
                with self.subTest(sample=f"{golden.name}/{sample.name}"):
                    if sample.name == "valid.json":
                        validate(instance, schema)  # 不抛异常即通过
                    elif sample.stem.startswith("invalid-semantic-"):
                        validate(instance, schema)  # 语义无效样例本身应通过 schema
                    else:
                        with self.assertRaises(SchemaError):
                            validate(instance, schema)


class TestSplitManifestSemantics(unittest.TestCase):
    """切分互斥等语义校验（traceability：切分冻结 → 重叠、漂移、重复运行）。"""

    def test_valid_manifest_passes_semantics(self):
        manifest = load_json(GOLDEN_DIR / "split_manifest" / "valid.json")
        validate_split_manifest(manifest)

    def test_overlap_rejected(self):
        manifest = load_json(GOLDEN_DIR / "split_manifest" / "invalid-semantic-overlap.json")
        with self.assertRaises(ContractError):
            validate_split_manifest(manifest)

    def test_bad_source_hash_rejected(self):
        manifest = load_json(GOLDEN_DIR / "split_manifest" / "valid.json")
        manifest["source_hash"] = "md5:deadbeef"
        with self.assertRaises(ContractError):
            validate_split_manifest(manifest)


if __name__ == "__main__":
    unittest.main()
