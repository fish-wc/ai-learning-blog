"""lint.py：候选静态检查 + 正式 lint_report（方案 v0.10 模块 4，阶段 1 交付库）。

纯函数：不读 run 状态、不写产物；受保护标记、允许清单和敏感模式全部由
调用方按配置传入——技能名称与标记不硬编码（v0.10 外部配置原则）。
阶段 3 的 compile 在应用锚点后调用本模块并把报告落盘为 lint_report.json。

检查项（全部确定性、stdlib-only）：
A. SKILL.md frontmatter：存在性 / 块缺失 / 结构非法 / name 缺失、为空、类型错误、
   相对基线被改名——任一不满足都不得 ok=true。frontmatter 使用本模块定义的
   受控子集解析器（扁平 key: value、块标量 >-|、行内流式集合），不引入 YAML 依赖。
B. 目录级文件差异：added / modified / deleted / changed 四个稳定排序清单；
   删除未被引用的基线文件同样可见；ignore 规则（.git、__pycache__、临时文件）
   固定并测试。
C. 引用完整性与路径安全：引用存在性、根目录逃逸、符号链接逃逸、非 UTF-8 引用；
   普通文本不误判为路径引用。
D. 报告绑定 schema_version / run_id / base_hash / candidate_hash / 工具版本，
   ok 严格由 errors 推导，返回前经 schemas/lint_report.schema.json 校验——
   防止旧报告为新候选背书。

哈希与 schema 校验复用 lib.hashing / lib.schema 的唯一实现，无平行逻辑。
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from . import __version__
from .lib.hashing import directory_hash, sha256_file
from .lib.schema import validate
from .runctl import ContractError, load_schema

CREATED_BY = f"lint.py@{__version__}"

DEFAULT_SENSITIVE_PATTERNS = (
    r"(?i)api[_-]?key\s*[:=]",
    r"(?i)bearer\s+[A-Za-z0-9._-]{12,}",
    r"(?i)mask_uid\s*[:=]",
)
DEFAULT_ALLOWED_FILES = ("SKILL.md",)
DEFAULT_ALLOWED_PREFIXES = ("references/",)

# 固定 ignore 规则（B）：运行时 / 版本控制临时文件不参与 diff、哈希与扫描。
# 规则必须稳定——它同时决定 directory_hash 的输入，改动即破坏哈希可比性。
IGNORE_DIR_NAMES = (".git", "__pycache__")
IGNORE_FILE_NAMES = (".DS_Store",)
IGNORE_SUFFIXES = (".pyc", ".pyo", ".swp", ".tmp")


def default_ignore(rel: str) -> bool:
    """对相对 POSIX 路径返回 True 表示排除在 diff / 哈希 / 扫描之外。"""
    parts = rel.split("/")
    if any(seg in IGNORE_DIR_NAMES for seg in parts[:-1]):
        return True
    name = parts[-1]
    if name in IGNORE_FILE_NAMES:
        return True
    return any(name.endswith(suffix) for suffix in IGNORE_SUFFIXES)


# ------------------------------------------------------------- frontmatter 子集

_FM_KEY_RE = re.compile(r"^([A-Za-z0-9_-]+):(?:\s+(.*))?$")
_BLOCK_SCALAR_MARKERS = (">", ">-", ">+", "|", "|-", "|+")


class _FrontmatterError(Exception):
    """frontmatter 子集解析失败（结构非法，fail-closed）。"""


def _parse_scalar(key: str, first: str | None, following: list[str]) -> tuple[object, int]:
    """解析一个键的值；返回 (值, 额外消耗的行数)。

    支持：空值（None）、块标量（>-| 家族，消耗后续缩进行）、行内流式
    集合（[...] / {...}，必须同行闭合）、同行引号标量、普通标量。
    """
    if first is None or first == "":
        return None, 0
    if first in _BLOCK_SCALAR_MARKERS:
        consumed = 0
        for line in following:
            if line.strip() == "" or line.startswith((" ", "\t")):
                consumed += 1
            else:
                break
        return f"{key}:block", consumed  # 内容不参与 lint，只保留类型
    if first[0] in "[{":
        closer = "]" if first[0] == "[" else "}"
        if first.count(first[0]) > first.count(closer) or not first.rstrip().endswith(closer):
            raise _FrontmatterError(f"{key}: 行内集合未闭合")
        return ([] if first[0] == "[" else {}), 0
    if first[0] in "\"'":
        quote = first[0]
        if len(first) < 2 or not first.endswith(quote):
            raise _FrontmatterError(f"{key}: 引号未闭合")
        return first[1:-1], 0
    return first, 0


def parse_frontmatter(text: str) -> tuple[dict | None, str | None]:
    """解析 SKILL.md 顶部 frontmatter 受控子集。

    返回 (mapping, error)；error ∈ None / "missing_frontmatter" /
    "invalid_frontmatter_yaml"。子集之外的结构按 invalid 处理——
    lint 宁可 fail-closed 也不猜测字段含义。
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, "missing_frontmatter"
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end is None:
        return None, "invalid_frontmatter_yaml"
    body = lines[1:end]
    data: dict[str, object] = {}
    i = 0
    while i < len(body):
        raw = body[i]
        line = raw.strip()
        i += 1
        if not line or line.startswith("#"):
            continue
        m = _FM_KEY_RE.match(line)
        if not m or raw.startswith((" ", "\t")):
            return None, "invalid_frontmatter_yaml"
        try:
            value, consumed = _parse_scalar(m.group(1), m.group(2), body[i:])
        except _FrontmatterError:
            return None, "invalid_frontmatter_yaml"
        data[m.group(1)] = value
        i += consumed
    return data, None


def _frontmatter_name_errors(frontmatter: dict | None, fm_error: str | None,
                             *, side: str) -> list[str]:
    """frontmatter 与 name 字段的完整检查链（A）；side ∈ candidate/baseline。"""
    prefix = "" if side == "candidate" else "baseline_"
    if fm_error == "missing_frontmatter":
        return [f"{prefix}missing_frontmatter"]
    if fm_error is not None:
        return [f"{prefix}invalid_frontmatter_yaml"]
    assert frontmatter is not None
    if "name" not in frontmatter:
        return [f"{prefix}frontmatter_name_missing"]
    name = frontmatter["name"]
    if name is None or (isinstance(name, str) and not name.strip()):
        return [f"{prefix}frontmatter_name_empty"]
    if not isinstance(name, str):
        return [f"{prefix}frontmatter_name_type_error"]
    return []


# ------------------------------------------------------------- 引用与路径安全

_LINK_RE = re.compile(r"\]\(([^)\s]+)\)")
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_REFERENCE_SUFFIXES = (".md", ".markdown", ".json", ".yaml", ".yml",
                       ".txt", ".csv")


def _extract_references(text: str) -> list[str]:
    """提取 Markdown 链接中的相对路径引用；普通文本 / 锚点 / 外链不算引用。"""
    targets: list[str] = []
    for raw in _LINK_RE.findall(text):
        target = raw.split("#", 1)[0]
        if not target or target.startswith("/"):
            continue
        if _SCHEME_RE.match(target):  # http: https: mailto: tel: 等
            continue
        # 只把“像路径”的目标当引用：含 / 或以文档后缀结尾，避免误判普通文本
        if "/" not in target and not target.endswith(_REFERENCE_SUFFIXES):
            continue
        targets.append(target)
    return targets


def _iter_entries(root: Path):
    """稳定顺序遍历（相对 POSIX 路径, 路径）；不跟随符号链接目录。"""
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        for fn in sorted(filenames):
            p = Path(dirpath) / fn
            yield p.relative_to(root).as_posix(), p


def _scan_symlinks(candidate: Path, errors: list[str], warnings: list[str]) -> None:
    """符号链接安全：逃逸技能根目录 → error；悬空链接 → warning。"""
    root = candidate.resolve()
    for dirpath, dirnames, filenames in os.walk(candidate, followlinks=False):
        dirnames.sort()
        for name in sorted(dirnames + filenames):
            p = Path(dirpath) / name
            if not p.is_symlink():
                continue
            rel = p.relative_to(candidate).as_posix()
            try:
                resolved = p.resolve(strict=True)
            except (OSError, RuntimeError):
                warnings.append(f"broken_symlink:{rel}")
                continue
            if not (resolved == root or root in resolved.parents):
                errors.append(f"symlink_escapes_root:{rel}")


def lint_candidate(base: str | Path, candidate: str | Path, *,
                   protected_markers: tuple[str, ...] = (),
                   extra_markers: tuple[str, ...] = (),
                   extra_marker_label: str = "extra",
                   allowed_files: tuple[str, ...] = DEFAULT_ALLOWED_FILES,
                   allowed_prefixes: tuple[str, ...] = DEFAULT_ALLOWED_PREFIXES,
                   sensitive_patterns: tuple[str, ...] = DEFAULT_SENSITIVE_PATTERNS,
                   ignore=default_ignore,
                   run_id: str | None = None,
                   ) -> dict:
    """对候选目录执行静态检查并返回经 schema 校验的 lint report。

    ok 严格等于 not errors；base_hash / candidate_hash 把报告绑定到输入
    目录内容（含 ignore 规则），目录任何增删改都会使哈希失配。
    """
    base = Path(base).expanduser().resolve()
    candidate = Path(candidate).expanduser().resolve()
    if not base.is_dir():
        raise ContractError(f"lint 基线目录不存在: {base}")
    if not candidate.is_dir():
        raise ContractError(f"lint 候选目录不存在: {candidate}")

    errors: list[str] = []
    warnings: list[str] = []

    # C. 符号链接安全（先于内容扫描）
    _scan_symlinks(candidate, errors, warnings)

    # 候选文件清单（应用 ignore；符号链接不作为普通文件参与）
    cand_files: dict[str, Path] = {}
    base_files: dict[str, Path] = {}
    for rel, p in _iter_entries(candidate):
        if p.is_symlink() or ignore(rel):
            continue
        cand_files[rel] = p
    for rel, p in _iter_entries(base):
        if p.is_symlink() or ignore(rel):
            continue
        base_files[rel] = p

    def _read(rel_path: Path) -> str | None:
        try:
            return rel_path.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            return None

    # A. frontmatter（候选必须合法；基线存在时同样 fail-closed 以支撑改名检查）
    cand_skill = candidate / "SKILL.md"
    base_skill = base / "SKILL.md"
    if not cand_skill.is_file():
        errors.append("missing_skill_md")
        cand_fm, cand_fm_err = None, "missing_frontmatter"
    else:
        text = _read(cand_skill)
        if text is None:
            errors.append("unreadable_file:SKILL.md")
        cand_fm, cand_fm_err = parse_frontmatter(text or "")
    cand_fm_errors = _frontmatter_name_errors(cand_fm, cand_fm_err, side="candidate")
    errors.extend(cand_fm_errors)

    base_fm: dict | None = None
    if base_skill.is_file():
        base_text = _read(base_skill)
        if base_text is None:
            errors.append("unreadable_file:SKILL.md(baseline)")
            base_fm, base_fm_err = None, "missing_frontmatter"
        else:
            base_fm, base_fm_err = parse_frontmatter(base_text)
        fm_errors = _frontmatter_name_errors(base_fm, base_fm_err, side="baseline")
        errors.extend(fm_errors)
        if (not fm_errors and not cand_fm_errors
                and cand_fm is not None and base_fm is not None
                and cand_fm["name"] != base_fm["name"]):
            errors.append("frontmatter_name_changed")

        # 受保护 / 技能特定标记不得消失（仅在两侧文本可读时比较）
        cand_text = _read(cand_skill) if cand_skill.is_file() else None
        if base_text is not None and cand_text is not None:
            for marker in protected_markers:
                if marker in base_text and marker not in cand_text:
                    errors.append(f"protected_marker_removed:{marker}")
            for marker in extra_markers:
                if marker in base_text and marker not in cand_text:
                    errors.append(f"{extra_marker_label}_marker_removed:{marker}")

    # 允许清单 + 敏感模式 + 可读性（稳定文件序）
    for rel, p in cand_files.items():
        if not (rel in allowed_files
                or any(rel.startswith(prefix) for prefix in allowed_prefixes)):
            errors.append(f"unexpected_candidate_file:{rel}")
        raw: bytes | None
        try:
            raw = p.read_bytes()
        except OSError:
            errors.append(f"unreadable_file:{rel}")
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            warnings.append(f"file_not_utf8:{rel}")
            text = raw.decode("utf-8", errors="replace")
        for pattern in sensitive_patterns:
            if re.search(pattern, text):
                errors.append(f"sensitive_pattern:{rel}:{pattern}")

    # C. 引用完整性（仅 Markdown 文件，稳定序）
    cand_root = candidate.resolve()
    for rel, p in cand_files.items():
        if not rel.endswith((".md", ".markdown")):
            continue
        try:
            text = p.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            continue  # 已记 unreadable_file
        for target in _extract_references(text):
            resolved = (p.parent / target).resolve()
            if not (resolved == cand_root or cand_root in resolved.parents):
                errors.append(f"reference_escapes_root:{rel}:{target}")
                continue
            if not resolved.is_file():
                errors.append(f"missing_reference:{rel}:{target}")
                continue
            try:
                resolved.read_bytes().decode("utf-8")
            except UnicodeDecodeError:
                warnings.append(f"reference_not_utf8:{rel}:{target}")
            except OSError:
                errors.append(f"unreadable_reference:{rel}:{target}")

    # B. 目录级差异（含 ignore；稳定排序；added/modified/deleted 都计入 changed）
    added = sorted(set(cand_files) - set(base_files))
    deleted = sorted(set(base_files) - set(cand_files))
    modified = sorted(
        rel for rel in set(base_files) & set(cand_files)
        if sha256_file(base_files[rel]) != sha256_file(cand_files[rel]))
    changed = sorted(set(added) | set(modified) | set(deleted))
    if not changed:
        warnings.append("candidate_has_no_changed_files")

    report = {
        "schema_version": "1.0.0",
        "report_type": "candidate_lint",
        "created_by": CREATED_BY,
        "deterministic": True,
        "run_id": run_id,
        "base": str(base),
        "candidate": str(candidate),
        "base_hash": directory_hash(base, ignore=ignore),
        "candidate_hash": directory_hash(candidate, ignore=ignore),
        "added_files": added,
        "modified_files": modified,
        "deleted_files": deleted,
        "changed_files": changed,
        "candidate_files": sorted(cand_files),
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
    }
    # D. 写入（返回）前必须过正式 schema；ok 由 errors 单一推导，无法自相矛盾
    validate(report, load_schema("lint_report.schema.json"))
    return report
