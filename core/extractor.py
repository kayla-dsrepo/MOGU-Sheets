"""Extract tables from statement PDFs locally using Docling and cache them as JSON."""

from __future__ import annotations

import argparse
import gc
import json
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable
import logging

import pandas as pd

if TYPE_CHECKING:
    from docling.document_converter import DocumentConverter

try:
    import torch
except ImportError:
    torch = None

LogCallback = Callable[[str], None]


def _emit(message: str, log_fn: LogCallback | None = None) -> None:
    """Send log lines to both stdout and an optional UI log callback."""
    print(message, flush=True)
    if log_fn is not None:
        log_fn(message)


def _release_memory() -> None:
    """Release Python objects and accelerator caches between PDF conversions."""
    gc.collect()
    if torch is not None:
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        if hasattr(torch, "mps") and torch.backends.mps.is_available():
            torch.mps.empty_cache()


def build_docling_converter(enable_ocr: bool = False) -> DocumentConverter:
    """Create a Docling DocumentConverter configured for statement table extraction."""
    logging.getLogger("docling").setLevel(logging.ERROR)
    logging.getLogger("docling_ibm_models").setLevel(logging.ERROR)

    if torch is not None:
        try:
            if torch.get_num_threads() > 8:
                torch.set_num_threads(8)
        except Exception:
            pass

    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    pipeline_options = PdfPipelineOptions()
    pipeline_options.do_table_structure = True
    pipeline_options.do_ocr = enable_ocr
    pipeline_options.generate_page_images = False
    pipeline_options.generate_picture_images = False

    return DocumentConverter(
        format_options={
            InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_options)
        }
    )


def _flatten_columns(columns: pd.Index | pd.MultiIndex) -> list[str]:
    """Convert DataFrame columns (including MultiIndex) into JSON-safe strings."""
    if isinstance(columns, pd.MultiIndex):
        return ["_".join(str(part) for part in col if str(part) != "") for col in columns]
    return [str(col) for col in columns]


def extract_tables_from_pdf(
    pdf_path: Path,
    converter: DocumentConverter,
) -> list[dict]:
    """Convert a single PDF with Docling and return serialized table dictionaries."""
    conv_result = None
    try:
        conv_result = converter.convert(Path(pdf_path))
        extracted_tables: list[dict] = []

        for table in conv_result.document.tables:
            df = table.export_to_dataframe(doc=conv_result.document)
            extracted_tables.append(
                {
                    "columns": _flatten_columns(df.columns),
                    "data": df.astype(str).values.tolist(),
                }
            )
        return extracted_tables
    finally:
        del conv_result
        _release_memory()


def parse_pdf_batch(
    items: list[tuple[str, Path]],
    cache_dir: Path,
    enable_ocr: bool = False,
    force_reparse: bool = False,
    log_fn: LogCallback | None = None,
) -> dict:
    """Extract an explicit batch of (account_name, pdf_path) pairs into cache_dir."""
    cache_path = Path(cache_dir)
    cache_path.mkdir(parents=True, exist_ok=True)
    summary: dict[str, list[str]] = {"parsed": [], "skipped": [], "empty": [], "failed": []}
    active_converter: DocumentConverter | None = None

    for account_name, pdf_file in items:
        acc_cache_dir = cache_path / account_name
        acc_cache_dir.mkdir(parents=True, exist_ok=True)
        out_json = acc_cache_dir / f"{pdf_file.stem}.json"

        if out_json.exists() and not force_reparse:
            _emit(f"  [SKIP] Cached: {account_name}/{pdf_file.name}", log_fn)
            summary["skipped"].append(f"{account_name}/{pdf_file.name}")
            continue

        if active_converter is None:
            _emit(f"[INIT] Loading Docling converter (ocr={enable_ocr})...", log_fn)
            active_converter = build_docling_converter(enable_ocr=enable_ocr)

        start_t = time.time()
        _emit(f"  [RUN ] Extracting: {account_name}/{pdf_file.name} ...", log_fn)

        try:
            tables = extract_tables_from_pdf(pdf_file, active_converter)
            with open(out_json, "w", encoding="utf-8") as f:
                json.dump(tables, f, ensure_ascii=False, indent=2)

            elapsed = time.time() - start_t
            rel_name = f"{account_name}/{pdf_file.name}"
            if not tables:
                _emit(
                    f"  [WARN] 0 tables found ({elapsed:.1f}s) — try OCR if scanned PDF",
                    log_fn,
                )
                summary["empty"].append(rel_name)
            else:
                _emit(f"  [OK  ] Extracted {len(tables)} tables ({elapsed:.1f}s)", log_fn)
                summary["parsed"].append(rel_name)
        except Exception as exc:
            _emit(f"  [ERROR] Failed {account_name}/{pdf_file.name}: {exc}", log_fn)
            summary["failed"].append(f"{account_name}/{pdf_file.name}")

    return summary


def parse_pdfs_to_cache(
    raw_dir: Path,
    cache_dir: Path,
    enable_ocr: bool = False,
    force_reparse: bool = False,
    converter: DocumentConverter | None = None,
    log_fn: LogCallback | None = None,
) -> dict:
    """Scan account folders in raw_dir, extract PDF tables to JSON in cache_dir, and summarize."""
    raw_path = Path(raw_dir)
    cache_path = Path(cache_dir)
    cache_path.mkdir(parents=True, exist_ok=True)

    summary: dict[str, list[str]] = {
        "parsed": [],
        "skipped": [],
        "empty": [],
        "failed": [],
    }

    if not raw_path.exists():
        _emit(f"[WARN] Raw directory not found: {raw_path}", log_fn)
        return summary

    account_dirs = sorted(p for p in raw_path.iterdir() if p.is_dir())
    if not account_dirs:
        _emit(f"[INFO] No account folders found in {raw_path}", log_fn)
        return summary

    all_items: list[tuple[str, Path]] = []
    for acc_dir in account_dirs:
        pdf_files = sorted(
            p for p in acc_dir.iterdir() if p.is_file() and p.suffix.lower() == ".pdf"
        )
        for pdf_file in pdf_files:
            all_items.append((acc_dir.name, pdf_file))

    if converter is not None:
        # Preserve caller-provided converter if supplied directly.
        for acc_name, pdf_file in all_items:
            acc_cache_dir = cache_path / acc_name
            acc_cache_dir.mkdir(parents=True, exist_ok=True)
            out_json = acc_cache_dir / f"{pdf_file.stem}.json"
            if out_json.exists() and not force_reparse:
                summary["skipped"].append(f"{acc_name}/{pdf_file.name}")
                continue
            try:
                tables = extract_tables_from_pdf(pdf_file, converter)
                with open(out_json, "w", encoding="utf-8") as f:
                    json.dump(tables, f, ensure_ascii=False, indent=2)
                key = "empty" if not tables else "parsed"
                summary[key].append(f"{acc_name}/{pdf_file.name}")
            except Exception:
                summary["failed"].append(f"{acc_name}/{pdf_file.name}")
    else:
        summary = parse_pdf_batch(
            items=all_items,
            cache_dir=cache_path,
            enable_ocr=enable_ocr,
            force_reparse=force_reparse,
            log_fn=log_fn,
        )

    _emit(
        f"\n[DONE] Parsed: {len(summary['parsed'])} | "
        f"Skipped: {len(summary['skipped'])} | "
        f"Empty: {len(summary['empty'])} | "
        f"Failed: {len(summary['failed'])}",
        log_fn,
    )
    return summary


def load_cached_tables(
    cache_dir: Path,
    account_name: str,
    file_index: int = 0,
) -> tuple[Path | None, list[dict], list[pd.DataFrame]]:
    """Load cached JSON tables for an account and return (json_path, raw_tables, dataframes)."""
    acc_cache_dir = Path(cache_dir) / account_name
    if not acc_cache_dir.exists():
        return None, [], []

    cache_files = sorted(acc_cache_dir.glob("*.json"))
    if not cache_files or file_index < 0 or file_index >= len(cache_files):
        return None, [], []

    target_file = cache_files[file_index]
    with open(target_file, "r", encoding="utf-8") as f:
        raw_tables: list[dict] = json.load(f)

    dataframes = [
        pd.DataFrame(tbl.get("data", []), columns=tbl.get("columns", []))
        for tbl in raw_tables
    ]
    return target_file, raw_tables, dataframes


def run_cli(argv: list[str] | None = None) -> None:
    """CLI entry point used by both module execution and frozen worker subprocesses."""
    parser = argparse.ArgumentParser(description="Extract statement PDFs into JSON cache.")
    parser.add_argument("--raw-dir")
    parser.add_argument("--batch-file")
    parser.add_argument("--cache-dir", required=True)
    parser.add_argument("--ocr", action="store_true")
    parser.add_argument("--force", action="store_true")
    cli_args = parser.parse_args(argv)

    if cli_args.batch_file:
        batch_data = json.loads(Path(cli_args.batch_file).read_text(encoding="utf-8"))
        batch_items = [(str(acc), Path(p)) for acc, p in batch_data]
        parse_pdf_batch(
            items=batch_items,
            cache_dir=Path(cli_args.cache_dir),
            enable_ocr=cli_args.ocr,
            force_reparse=cli_args.force,
        )
    elif cli_args.raw_dir:
        parse_pdfs_to_cache(
            raw_dir=Path(cli_args.raw_dir),
            cache_dir=Path(cli_args.cache_dir),
            enable_ocr=cli_args.ocr,
            force_reparse=cli_args.force,
        )
    else:
        raise SystemExit("Provide either --batch-file or --raw-dir.")


if __name__ == "__main__":
    run_cli()