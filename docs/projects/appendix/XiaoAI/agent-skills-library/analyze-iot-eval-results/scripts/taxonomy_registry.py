#!/usr/bin/env python3
"""Compatibility wrapper for the shared IoT eval taxonomy registry.

The canonical implementation lives in rubric_evaluation/iot_taxonomy_registry.py.
This wrapper keeps existing skill scripts imports stable.
"""
from __future__ import annotations

import sys
from pathlib import Path


def _ensure_project_root_on_path() -> None:
    # The skill may be symlinked outside the repo (e.g. into agent-skills-library),
    # so resolving __file__ can land outside AgentLoopEval. Search both the resolved
    # script location and the current working directory (and their parents) for the
    # repo root that contains rubric_evaluation/iot_taxonomy_registry.py.
    candidates: list[Path] = []
    try:
        candidates.append(Path(__file__).resolve().parent)
    except Exception:
        pass
    candidates.append(Path.cwd())

    seen: set[Path] = set()
    for start in candidates:
        for parent in [start] + list(start.parents):
            if parent in seen:
                continue
            seen.add(parent)
            if (parent / "rubric_evaluation" / "iot_taxonomy_registry.py").exists():
                root = str(parent)
                if root not in sys.path:
                    sys.path.insert(0, root)
                return


_ensure_project_root_on_path()

try:
    from rubric_evaluation.iot_taxonomy_registry import (  # noqa: F401
        Category,
        TaxonomyRegistry,
        build_violation_prompt_block,
        get_default_registry,
        load_taxonomy,
    )
except Exception as exc:  # pragma: no cover
    raise ImportError(
        "Failed to import shared taxonomy registry from "
        "rubric_evaluation/iot_taxonomy_registry.py"
    ) from exc


if __name__ == "__main__":
    import json

    registry = get_default_registry()
    print(json.dumps({
        **registry.metadata(),
        "category_count": len(registry.categories),
        "violation_mapping_count": len(registry._violation_to_id),
        "problem_tag_mapping_count": len(registry._problem_tag_to_id),
        "evaluators": sorted(registry.evaluator_categories.keys()),
    }, ensure_ascii=False, indent=2))
