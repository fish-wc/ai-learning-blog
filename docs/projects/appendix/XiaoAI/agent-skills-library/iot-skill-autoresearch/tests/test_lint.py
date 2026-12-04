"""lint.py 测试（阶段 1 静态检查 + 复审 P1-7 矩阵）：

A. frontmatter：块缺失 / YAML 损坏 / name 缺失、为空、类型错误、改名 / SKILL.md 缺失；
B. 目录差异：added / modified / deleted / changed 稳定清单，删除未引用文件可见，
   ignore 规则固定；
C. 引用完整性与路径安全：缺失引用、根目录逃逸、符号链接逃逸、非 UTF-8 引用、
   普通文本不误判；
D. lint_report 正式 schema：写入前校验、ok 由 errors 推导、hash 绑定输入、
   确定性（无时间戳，同输入同报告）；
E. 已知错误表现回归：删 name 不再 ok、新增 reference 计入 changed、
   删除未引用基线文件计入 deleted/changed。

标记与允许清单全部由调用方传入，验证"不硬编码技能名称"的配置化契约。
"""

import sys
import tempfile
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT))

from autoresearch.lib.schema import SchemaError, validate  # noqa: E402
from autoresearch.lint import default_ignore, lint_candidate  # noqa: E402
from autoresearch.runctl import load_schema  # noqa: E402

BASE_SKILL = """---
name: iot-demo
description: 演示技能
---
# 技能
保留 <explanation> 与 RequestUserInfo 标记。
详见 [路由](references/routing.md)。
"""

PROTECTED = ("<explanation>", "RequestUserInfo")
AUTOMATION = ("CreateAutomationScene",)


class LintTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ar-lint-"))
        self.base = self.tmp / "base"
        self.cand = self.tmp / "cand"
        for root in (self.base, self.cand):
            (root / "references").mkdir(parents=True)
            (root / "SKILL.md").write_text(BASE_SKILL, encoding="utf-8")
            (root / "references" / "routing.md").write_text(
                "# routing\n", encoding="utf-8")

    def lint(self, **kwargs):
        defaults = {"protected_markers": PROTECTED}
        defaults.update(kwargs)
        return lint_candidate(self.base, self.cand, **defaults)

    def write_cand(self, rel: str, text: str):
        path = self.cand / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def write_base(self, rel: str, text: str):
        path = self.base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


class TestCleanAndDiff(LintTestCase):
    def test_clean_candidate_passes(self):
        self.write_cand("SKILL.md", BASE_SKILL + "\n补充一句路由说明。\n")
        report = self.lint()
        self.assertTrue(report["ok"], msg=str(report["errors"]))
        self.assertEqual(report["modified_files"], ["SKILL.md"])
        self.assertEqual(report["added_files"], [])
        self.assertEqual(report["deleted_files"], [])
        self.assertEqual(report["changed_files"], ["SKILL.md"])
        self.assertEqual(report["warnings"], [])

    def test_ok_always_derived_from_errors(self):
        self.write_cand("SKILL.md", BASE_SKILL + "\n变更。\n")
        ok_report = self.lint()
        self.assertEqual(ok_report["ok"], not ok_report["errors"])
        self.write_cand("scripts/evil.py", "print('hi')\n")
        bad_report = self.lint()
        self.assertEqual(bad_report["ok"], not bad_report["errors"])
        self.assertFalse(bad_report["ok"])

    def test_added_file_in_added_and_changed(self):
        self.write_cand("references/new.md", "# new\n")
        report = self.lint()
        self.assertEqual(report["added_files"], ["references/new.md"])
        self.assertIn("references/new.md", report["changed_files"])
        # E：新增 reference 后 changed_files 不得为 0
        self.assertNotEqual(report["changed_files"], [])

    def test_modified_file_in_modified_and_changed(self):
        self.write_cand("references/routing.md", "# routing v2\n")
        report = self.lint()
        self.assertEqual(report["modified_files"], ["references/routing.md"])
        self.assertIn("references/routing.md", report["changed_files"])
        self.assertEqual(report["added_files"], [])

    def test_deleted_unreferenced_file_visible(self):
        # E：删除未被引用的基线文件必须计入 deleted / changed
        self.write_base("references/obsolete.md", "# obsolete\n")
        self.write_cand("SKILL.md", BASE_SKILL + "\n变更。\n")
        report = self.lint()
        self.assertEqual(report["deleted_files"], ["references/obsolete.md"])
        self.assertIn("references/obsolete.md", report["changed_files"])

    def test_deleted_referenced_file_also_flags_missing_reference(self):
        (self.cand / "references" / "routing.md").unlink()
        report = self.lint()
        self.assertIn("references/routing.md", report["deleted_files"])
        self.assertIn("missing_reference:SKILL.md:references/routing.md",
                      report["errors"])
        self.assertFalse(report["ok"])

    def test_file_lists_stable_order(self):
        for rel in ("references/b.md", "references/a.md", "references/c.md"):
            self.write_cand(rel, f"# {rel}\n")
        report = self.lint()
        self.assertEqual(report["added_files"],
                         ["references/a.md", "references/b.md", "references/c.md"])
        self.assertEqual(report["changed_files"], sorted(report["changed_files"]))

    def test_ignore_rules_fixed(self):
        # 固定 ignore：版本控制 / 运行时临时文件不参与 diff
        self.write_cand(".git/config", "x\n")
        self.write_cand("__pycache__/mod.pyc", "x\n")
        self.write_cand("references/__pycache__/mod.pyc", "x\n")
        self.write_cand(".DS_Store", "x\n")
        self.write_cand("references/draft.swp", "x\n")
        report = self.lint()
        self.assertEqual(report["added_files"], [])
        self.assertEqual(report["changed_files"], [])
        self.assertEqual(report["candidate_files"],
                         ["SKILL.md", "references/routing.md"])
        for rel in (".git/config", "__pycache__/mod.pyc", ".DS_Store",
                    "references/draft.swp"):
            self.assertTrue(default_ignore(rel), msg=rel)
        self.assertFalse(default_ignore("references/routing.md"))


class TestFrontmatter(LintTestCase):
    def test_missing_skill_md(self):
        (self.cand / "SKILL.md").unlink()
        report = self.lint()
        self.assertFalse(report["ok"])
        self.assertIn("missing_skill_md", report["errors"])
        self.assertIn("missing_frontmatter", report["errors"])

    def test_missing_frontmatter_block(self):
        self.write_cand("SKILL.md", "# 没有 frontmatter 的技能\n")
        report = self.lint()
        self.assertIn("missing_frontmatter", report["errors"])
        self.assertFalse(report["ok"])

    def test_invalid_frontmatter_yaml(self):
        self.write_cand("SKILL.md", "---\nname: [broken\n---\n# x\n")
        report = self.lint()
        self.assertIn("invalid_frontmatter_yaml", report["errors"])

    def test_frontmatter_name_missing(self):
        # E：删除 frontmatter name 后不得再 ok=true
        self.write_cand("SKILL.md", "---\ndescription: 没有名字\n---\n# x\n")
        report = self.lint()
        self.assertIn("frontmatter_name_missing", report["errors"])
        self.assertFalse(report["ok"])

    def test_frontmatter_name_empty(self):
        self.write_cand("SKILL.md", "---\nname:\ndescription: x\n---\n# x\n")
        report = self.lint()
        self.assertIn("frontmatter_name_empty", report["errors"])
        self.assertFalse(report["ok"])

    def test_frontmatter_name_type_error(self):
        self.write_cand("SKILL.md", "---\nname: [iot-demo]\n---\n# x\n")
        report = self.lint()
        self.assertIn("frontmatter_name_type_error", report["errors"])
        self.assertFalse(report["ok"])

    def test_frontmatter_name_changed(self):
        self.write_cand("SKILL.md", BASE_SKILL.replace("iot-demo", "iot-other"))
        report = self.lint()
        self.assertIn("frontmatter_name_changed", report["errors"])

    def test_baseline_invalid_frontmatter_fails_closed(self):
        self.write_base("SKILL.md", "---\nname: [broken\n---\n# x\n")
        self.write_cand("SKILL.md", BASE_SKILL + "\n变更。\n")
        report = self.lint()
        self.assertIn("baseline_invalid_frontmatter_yaml", report["errors"])

    def test_frontmatter_subset_covers_real_shapes(self):
        # 受控子集必须接受真实技能形态：块标量、行内流式集合、引号标量
        real = ("---\nname: iot-demo\ndescription: >-\n  多行折叠描述\n"
                "  第二行\nmetadata: {\"app\":{\"emoji\":\"x\"}}\n"
                "compatibility: \"需要 Python 3.10+\"\n---\n# x\n")
        self.write_cand("SKILL.md", real)
        report = self.lint()
        self.assertNotIn("invalid_frontmatter_yaml", report["errors"])
        self.assertNotIn("missing_frontmatter", report["errors"])


class TestMarkersAndSensitive(LintTestCase):
    def test_protected_marker_removed(self):
        self.write_cand("SKILL.md", BASE_SKILL.replace("<explanation>", ""))
        report = self.lint()
        self.assertIn("protected_marker_removed:<explanation>", report["errors"])

    def test_extra_marker_removed_with_label(self):
        base_auto = BASE_SKILL + "\n调用 CreateAutomationScene。\n"
        self.write_cand("SKILL.md", base_auto)
        (self.base / "SKILL.md").write_text(base_auto, encoding="utf-8")
        self.write_cand("SKILL.md", base_auto.replace("CreateAutomationScene", ""))
        report = self.lint(extra_markers=AUTOMATION, extra_marker_label="automation")
        self.assertIn("automation_marker_removed:CreateAutomationScene",
                      report["errors"])

    def test_unexpected_file_rejected(self):
        self.write_cand("scripts/evil.py", "print('hi')\n")
        report = self.lint()
        self.assertIn("unexpected_candidate_file:scripts/evil.py",
                      report["errors"])

    def test_sensitive_pattern_rejected(self):
        self.write_cand("references/secret.md", "api_key: abcdefg\n")
        report = self.lint()
        self.assertTrue(any(e.startswith("sensitive_pattern:references/secret.md")
                            for e in report["errors"]), msg=str(report["errors"]))


class TestReferenceSafety(LintTestCase):
    def test_missing_reference_link(self):
        self.write_cand("references/other.md", "见 [缺失](references/nope.md)\n")
        report = self.lint()
        self.assertIn("missing_reference:references/other.md:references/nope.md",
                      report["errors"])

    def test_reference_root_escape(self):
        self.write_cand("references/evil.md", "见 [逃逸](../../outside.md)\n")
        report = self.lint()
        self.assertIn("reference_escapes_root:references/evil.md:../../outside.md",
                      report["errors"])

    def test_symlink_escape_rejected(self):
        outside = self.tmp / "outside.md"
        outside.write_text("# outside\n", encoding="utf-8")
        (self.cand / "references" / "linked.md").symlink_to(outside)
        report = self.lint()
        self.assertTrue(any(e.startswith("symlink_escapes_root:")
                            for e in report["errors"]),
                        msg=str(report["errors"]))
        self.assertFalse(report["ok"])

    def test_broken_symlink_warns(self):
        (self.cand / "references" / "dangling.md").symlink_to(
            self.cand / "references" / "no-such.md")
        report = self.lint()
        self.assertTrue(any(w.startswith("broken_symlink:")
                            for w in report["warnings"]),
                        msg=str(report["warnings"]))

    def test_non_utf8_reference_warns(self):
        (self.cand / "references" / "binary.md").write_bytes(b"\xff\xfe\x00bad")
        self.write_cand("references/other.md", "见 [二进制](binary.md)\n")
        report = self.lint()
        self.assertIn("reference_not_utf8:references/other.md:binary.md",
                      report["warnings"])
        self.assertIn("file_not_utf8:references/binary.md", report["warnings"])

    def test_plain_text_not_misjudged_as_reference(self):
        # 锚点、外链、无路径特征的文本都不是文件引用
        self.write_cand("references/other.md",
                        "见 [锚点](#section) 与 [站点](https://example.com/x) "
                        "以及 [邮箱](mailto:a@b.c) 和 [词语](performance)。\n")
        report = self.lint()
        ref_errors = [e for e in report["errors"]
                      if e.startswith(("missing_reference", "reference_escapes"))]
        self.assertEqual(ref_errors, [])

    def test_reference_with_fragment_resolved(self):
        self.write_cand("references/other.md", "见 [章节](routing.md#第二节)\n")
        report = self.lint()
        self.assertNotIn("missing_reference:references/other.md:routing.md",
                         report["errors"])


class TestReportContract(LintTestCase):
    def test_report_passes_formal_schema(self):
        self.write_cand("SKILL.md", BASE_SKILL + "\n变更。\n")
        report = self.lint(run_id="run-20261019-0001")
        validate(report, load_schema("lint_report.schema.json"))

    def test_report_schema_negative(self):
        self.write_cand("SKILL.md", BASE_SKILL + "\n变更。\n")
        report = self.lint()
        tampered = dict(report, base_hash="md5:deadbeef")
        with self.assertRaises(SchemaError):
            validate(tampered, load_schema("lint_report.schema.json"))
        tampered2 = dict(report)
        del tampered2["candidate_hash"]
        with self.assertRaises(SchemaError):
            validate(tampered2, load_schema("lint_report.schema.json"))

    def test_hashes_bind_report_to_inputs(self):
        self.write_cand("SKILL.md", BASE_SKILL + "\n变更一。\n")
        r1 = self.lint()
        self.assertTrue(r1["base_hash"].startswith("sha256:"))
        self.assertTrue(r1["candidate_hash"].startswith("sha256:"))
        # 输入变化 → 哈希变化：旧报告不能为新候选背书
        self.write_cand("SKILL.md", BASE_SKILL + "\n变更二。\n")
        r2 = self.lint()
        self.assertNotEqual(r1["candidate_hash"], r2["candidate_hash"])
        self.assertEqual(r1["base_hash"], r2["base_hash"])

    def test_deterministic_report(self):
        # 同输入同报告（无时间戳等非确定字段）
        self.write_cand("SKILL.md", BASE_SKILL + "\n变更。\n")
        self.assertEqual(self.lint(), self.lint())

    def test_no_changes_warns_not_fails(self):
        report = self.lint()
        self.assertTrue(report["ok"])
        self.assertIn("candidate_has_no_changed_files", report["warnings"])

    def test_missing_base_skill_md_does_not_crash(self):
        (self.base / "SKILL.md").unlink()
        self.write_cand("SKILL.md", BASE_SKILL + "\n变更。\n")
        report = self.lint()
        # 基线缺失时跳过标记对比；只报告可判定项；diff 视角候选 SKILL.md 为新增
        self.assertFalse(any(e.startswith("protected_marker_removed")
                             for e in report["errors"]))
        self.assertIn("SKILL.md", report["added_files"])


if __name__ == "__main__":
    unittest.main()
