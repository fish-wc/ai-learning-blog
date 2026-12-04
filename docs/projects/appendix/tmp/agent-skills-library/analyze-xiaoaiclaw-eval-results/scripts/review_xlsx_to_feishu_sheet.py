#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Convert <eval_dir>/review.xlsx into a Feishu spreadsheet, return its URL.

Reads every worksheet from review.xlsx, creates a Feishu spreadsheet in the
given cloud-drive folder, writes each worksheet's data into a Feishu worksheet
(chunked to stay under per-request cell limits), deletes the default empty
"Sheet1", and prints the spreadsheet URL.

Usage:
    python3 review_xlsx_to_feishu_sheet.py <eval_dir> \
        --folder-token <folder_token> [--title <spreadsheet_title>] \
        [--summary-table <path-to-json>]

If --title is omitted, defaults to "review_<task_name>" (task_name read from
config.yaml via the same logic as review_xlsx_utils.eval-info).

--summary-table (optional): path to a JSON file containing the Step 0 汇总统计表
as a 2D array (first row = header, subsequent rows = data). When provided, it is
written as the first worksheet (named "汇总统计") of the Feishu spreadsheet,
ahead of the review.xlsx sheets, so the横向汇总表 is visible alongside the
per-case detail. Pass the exact table the skill already rendered in Step 0 to
guarantee fidelity (model-name inference and manual adjustments included).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import openpyxl
from openpyxl.utils import get_column_letter

# Feishu sheet write cell-count safety cap per request (empirical ~5k).
ROWS_PER_CHUNK = 100


def _normalize(v) -> object:
    """Make a cell value JSON-serializable for the feishu CLI.

    Feishu sheet write rejects bool cells ("invalid cell type, type is bool"),
    so bools are stringified to "True"/"False".
    """
    if v is None:
        return ""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (int, float)):
        return v
    return str(v)


def read_xlsx(xlsx_path: Path) -> dict[str, list[list[object]]]:
    """Return {sheet_name: [[row values], ...]} with normalized cells."""
    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    out: dict[str, list[list[object]]] = {}
    for sn in wb.sheetnames:
        ws = wb[sn]
        rows: list[list[object]] = []
        for row in ws.iter_rows(values_only=True):
            rows.append([_normalize(v) for v in row])
        out[sn] = rows
    wb.close()
    return out


def _run_feishu(args: list[str]) -> dict:
    """Run a `feishu` CLI command, return parsed JSON stdout."""
    proc = subprocess.run(
        ["feishu", *args],
        capture_output=True, text=True, encoding="utf-8",
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"feishu {' '.join(args[:2])} failed (exit {proc.returncode}): "
            f"stderr={proc.stderr.strip()[:500]} "
            f"stdout={proc.stdout.strip()[:500]}"
        )
    out = proc.stdout.strip()
    if not out:
        return {}
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return {"raw": out}


def _derive_title(eval_dir: Path) -> str:
    """Default title: review_<task_name> from config.yaml."""
    cfg = eval_dir / "config.yaml"
    task = eval_dir.name
    if cfg.exists():
        try:
            import yaml
            with open(cfg, "r", encoding="utf-8") as f:
                c = yaml.safe_load(f) or {}
            task = (c.get("batch") or {}).get("task_name") or task
        except Exception:
            pass
    # Feishu worksheet title limit is 31 chars; spreadsheet title is generous.
    return f"review_{task}"


def _write_worksheet(token: str, sheet_ref: str, rows: list[list[object]]) -> None:
    """Write all rows to a worksheet via chunked `feishu sheet write -f`."""
    if not rows:
        return
    n_cols = max(len(r) for r in rows)
    n_rows = len(rows)
    # Pad ragged rows so the 2D array is rectangular (CLI expects regular shape).
    padded = [r + [""] * (n_cols - len(r)) for r in rows]

    start = 0
    while start < n_rows:
        chunk = padded[start:start + ROWS_PER_CHUNK]
        chunk_rows = len(chunk)
        end_cell = f"{get_column_letter(n_cols)}{start + chunk_rows}"
        rng = f"{sheet_ref}!A1:{end_cell}" if start == 0 else \
              f"{sheet_ref}!A{start + 1}:{end_cell}"
        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8"
        ) as tf:
            json.dump(chunk, tf, ensure_ascii=False)
            tmp_path = tf.name
        try:
            _run_feishu(["sheet", "write", token, rng, "-f", tmp_path])
        finally:
            os.unlink(tmp_path)
        start += chunk_rows


def convert(
    eval_dir: str | Path,
    folder_token: str,
    title: str | None = None,
    summary_table: list[list[object]] | None = None,
) -> dict:
    """Create a Feishu spreadsheet from <eval_dir>/review.xlsx.

    If ``summary_table`` is given (a 2D array, header + rows), it is written as
    the first worksheet ("汇总统计"), ahead of the review.xlsx sheets.
    """
    eval_dir = Path(eval_dir)
    xlsx_path = eval_dir / "review.xlsx"
    if not xlsx_path.exists():
        raise FileNotFoundError(f"review.xlsx not found: {xlsx_path}")

    sheets = read_xlsx(xlsx_path)
    if not sheets:
        raise ValueError(f"review.xlsx has no worksheets: {xlsx_path}")

    title = title or _derive_title(eval_dir)

    # 1. Create spreadsheet in the target folder.
    created = _run_feishu(["sheet", "create", "--folder", folder_token, title])
    token = created.get("spreadsheetToken")
    url = created.get("url")
    if not token:
        raise RuntimeError(f"sheet create returned no token: {created}")

    # 2. Get the default worksheet (to delete it after real sheets are added).
    default_sheet_id = None
    sheets_meta = _run_feishu(["sheet", "sheets", token])
    for s in sheets_meta.get("sheets", []):
        if s.get("index") == 0:
            default_sheet_id = s.get("sheetId")
            break

    written_sheet_names: list[str] = []

    # 3a. Write the Step 0 汇总统计表 as the first worksheet (if provided).
    if summary_table:
        ws_title = "汇总统计"
        _run_feishu(["sheet", "add-sheet", token, "--title", ws_title])
        _write_worksheet(token, ws_title, summary_table)
        written_sheet_names.append(ws_title)

    # 3b. Add a worksheet per xlsx sheet and write data.
    for sn, rows in sheets.items():
        # Feishu worksheet title limit ~31 chars.
        ws_title = sn[:31]
        _run_feishu(["sheet", "add-sheet", token, "--title", ws_title])
        _write_worksheet(token, ws_title, rows)
        written_sheet_names.append(ws_title)

    # 4. Delete the default empty "Sheet1".
    if default_sheet_id:
        try:
            _run_feishu(["sheet", "delete-sheet", token, default_sheet_id])
        except Exception:
            pass  # non-fatal

    return {
        "spreadsheet_token": token,
        "url": url,
        "title": title,
        "sheets": written_sheet_names,
    }


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Convert review.xlsx to a Feishu spreadsheet and print its URL."
    )
    ap.add_argument("eval_dir", help="评测结果目录（含 review.xlsx）")
    ap.add_argument("--folder-token", required=True, help="飞书云盘文件夹 token")
    ap.add_argument("--title", default=None, help="飞书表格标题（默认 review_<task_name>）")
    ap.add_argument(
        "--summary-table", default=None,
        help="Step 0 汇总统计表 JSON 文件路径（2D 数组：首行表头+数据行），"
             "写入为飞书表格首个 sheet「汇总统计」",
    )
    args = ap.parse_args()

    summary_table = None
    if args.summary_table:
        with open(args.summary_table, "r", encoding="utf-8") as f:
            summary_table = json.load(f)
        if not isinstance(summary_table, list) or not summary_table or \
                not isinstance(summary_table[0], list):
            raise ValueError(
                "--summary-table JSON 必须为非空 2D 数组（首行表头+数据行）"
            )

    try:
        result = convert(args.eval_dir, args.folder_token, args.title, summary_table)
    except Exception as e:
        print(json.dumps({"success": False, "error": str(e)}, ensure_ascii=False),
              file=sys.stderr)
        sys.exit(1)
    print(json.dumps({"success": True, **result}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
