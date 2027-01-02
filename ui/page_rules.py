"""Page 2: Make MOGU Sheet — clean cached tables, edit category rules, and preview ledger."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Callable

import pandas as pd
from nicegui import app, ui

from core.categorizer import (
    categorize_transactions,
    load_category_rules,
    match_rule,
    save_category_rules,
)

from core.cleaner import clean_all_accounts_with_report

from core.settings import (
    BASE_DIR,
    CACHE_DIR,
    CATEGORY_RULES_FILE,
    CLEANED_CSV,
    CLEANERS_DIR,
    OUTPUT_DIR,
    RAW_DIR,
    USER_OVERRIDES_CSV,
    clear_cache_dir,
    ensure_project_dirs,
    get_downloads_dir,
    short_path,
    unique_target_path,
)


PREVIEW_ROW_LIMIT = 10
EXTRACTOR_BATCH_SIZE = 3

DEFAULT_COLUMN_ORDER = [
    "month",
    "date",
    "description",
    "amount",
    "currency",
    "category",
    "subcategory",
    "account",
    "source_file",
]

DEMO_FIXED_TRANSACTIONS = [
    {
        "month": "2026-06",
        "date": "2026-06-05",
        "description": "Magical Mushroom Mixer",
        "amount": -84.50,
        "currency": "USD",
        "category": "Household",
        "subcategory": "Kitchenware",
        "account": "BankA_USD_CreditCard",
        "source_file": "statement_2026_06.pdf",
    },
    {
        "month": "2026-06",
        "date": "2026-06-08",
        "description": "Spotted Cort Salon",
        "amount": -32.00,
        "currency": "EUR",
        "category": "Personal Care",
        "subcategory": "Haircut",
        "account": "BankB_EUR_Checking",
        "source_file": "eur_statement_2026_06.pdf",
    },
    {
        "month": "2026-06",
        "date": "2026-06-10",
        "description": "爆炒干巴菌",
        "amount": -46.80,
        "currency": "CNY",
        "category": "Food",
        "subcategory": "Dining Out",
        "account": "BankC_CNY_Debit",
        "source_file": "cny_statement_2026_06.pdf",
    },
    {
        "month": "2026-06",
        "date": "2026-06-12",
        "description": "Puffball Detector",
        "amount": -58.00,
        "currency": "USD",
        "category": "Leisure & Sports",
        "subcategory": "Mushroom Foraging",
        "account": "BankA_USD_CreditCard",
        "source_file": "statement_2026_06.pdf",
    },
    {
        "month": "2026-06",
        "date": "2026-06-15",
        "description": "竹荪公司工资",
        "amount": 3200.00,
        "currency": "CNY",
        "category": "Income",
        "subcategory": "Payroll",
        "account": "BankC_CNY_Debit",
        "source_file": "cny_statement_2026_06.pdf",
    },
]


class _TidyingCancelled(Exception):
    """Raised when the user requests to stop the active tidying run."""


def _next_id(items: list[dict]) -> int:
    return max((int(item.get("id", 0)) for item in items), default=0) + 1


def _soft_notify(message: str, kind: str = "info") -> None:
    color_map = {"positive": "accent", "info": "accent", "warning": "accent", "negative": "negative"}
    ui.notify(
        message,
        type="negative" if kind == "negative" else None,
        color=None if kind == "negative" else color_map.get(kind, "accent"),
        text_color="white",
        position="bottom-left",
        timeout=2800,
        group=False,
    )


def _ordered_columns(available: list[str]) -> list[str]:
    ordered = [c for c in DEFAULT_COLUMN_ORDER if c in available]
    extras = [c for c in available if c not in ordered]
    return ordered + extras


def _run_batch_subprocess(
    batch_items: list[tuple[str, Path]],
    cache_dir: Path,
    enable_ocr: bool,
    force_reparse: bool,
    log_fn: Callable[[str], None],
    cancel_state: dict,
) -> int:
    """Execute one small extraction batch in a fresh subprocess with cancellation support."""
    if cancel_state.get("requested"):
        raise _TidyingCancelled()

    batch_file = cache_dir / "_batch_job.json"
    payload = [[acc, str(pdf_path)] for acc, pdf_path in batch_items]
    batch_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    if getattr(sys, "frozen", False):
        cmd = [
            sys.executable,
            "--extract-worker",
            "--batch-file",
            str(batch_file),
            "--cache-dir",
            str(cache_dir),
        ]
    else:
        cmd = [
            sys.executable,
            "-u",
            "-m",
            "core.extractor",
            "--batch-file",
            str(batch_file),
            "--cache-dir",
            str(cache_dir),
        ]
    if enable_ocr:
        cmd.append("--ocr")
    if force_reparse:
        cmd.append("--force")

    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
    env["TQDM_DISABLE"] = "1"

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(BASE_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            bufsize=1,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        cancel_state["proc"] = proc
        assert proc.stdout is not None
        for line in proc.stdout:
            if cancel_state.get("requested"):
                break
            stripped = line.rstrip("\r\n")
            if stripped:
                log_fn(stripped)
        if cancel_state.get("requested"):
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
            raise _TidyingCancelled()
        return proc.wait()
    finally:
        cancel_state["proc"] = None
        if batch_file.exists():
            batch_file.unlink()


def _run_batched_extraction(
    raw_dir: Path,
    cache_dir: Path,
    enable_ocr: bool,
    force_reparse: bool,
    log_fn: Callable[[str], None],
    progress_fn: Callable[[float], None],
    cancel_state: dict,
) -> None:
    """Extract PDFs in small isolated batches, falling back to 1-by-1 isolation on crashes."""
    raw_path = Path(raw_dir)
    cache_path = Path(cache_dir)
    cache_path.mkdir(parents=True, exist_ok=True)
    if not raw_path.exists():
        log_fn(f"[WARN] Raw directory not found: {raw_path}")
        return
    if force_reparse and cache_path.exists():
        for acc_cache in sorted(p for p in cache_path.iterdir() if p.is_dir()):
            for jf in sorted(acc_cache.glob("*.json")):
                if not (raw_path / acc_cache.name / f"{jf.stem}.pdf").exists():
                    jf.unlink()
                    log_fn(f"  [CLEANUP] Removed stale cache: {acc_cache.name}/{jf.name}")

    pending: list[tuple[str, Path]] = []
    skipped_count = 0

    for acc_dir in sorted(p for p in raw_path.iterdir() if p.is_dir()):
        acc_cache = cache_path / acc_dir.name
        acc_cache.mkdir(parents=True, exist_ok=True)
        for pdf in sorted(p for p in acc_dir.iterdir() if p.is_file() and p.suffix.lower() == ".pdf"):
            if cancel_state.get("requested"):
                raise _TidyingCancelled()
            cached_json = acc_cache / f"{pdf.stem}.json"
            if cached_json.exists() and not force_reparse:
                log_fn(f"  [SKIP] Cached: {acc_dir.name}/{pdf.name}")
                skipped_count += 1
            else:
                pending.append((acc_dir.name, pdf))

    if not pending:
        log_fn(f"[DONE] All {skipped_count} PDF(s) already cached.")
        progress_fn(0.55)
        return

    total = len(pending)
    log_fn(f"[INFO] {total} PDF(s) queued for extraction in isolated batches of {EXTRACTOR_BATCH_SIZE}.")

    for start in range(0, total, EXTRACTOR_BATCH_SIZE):
        if cancel_state.get("requested"):
            raise _TidyingCancelled()
        chunk = pending[start : start + EXTRACTOR_BATCH_SIZE]
        ret = _run_batch_subprocess(chunk, cache_path, enable_ocr, force_reparse, log_fn, cancel_state)

        if ret != 0:
            log_fn(
                f"[WARN] Batch exited with code {ret}; retrying remaining file(s) individually..."
            )
            for acc_name, pdf in chunk:
                if cancel_state.get("requested"):
                    raise _TidyingCancelled()
                cached_json = cache_path / acc_name / f"{pdf.stem}.json"
                if cached_json.exists() and not force_reparse:
                    continue
                single_ret = _run_batch_subprocess(
                    [(acc_name, pdf)],
                    cache_path,
                    enable_ocr,
                    force_reparse,
                    log_fn,
                    cancel_state,
                )
                if single_ret != 0:
                    log_fn(
                        f"  [ERROR] Could not extract {acc_name}/{pdf.name} (native code {single_ret}); skipping."
                    )

        done = min(start + len(chunk), total)
        progress_fn(0.08 + 0.47 * (done / total))


def load_cleaned_csv_data() -> pd.DataFrame | None:
    """Load cleaned CSV if present; return None only when file does not exist or cannot be read."""
    if not CLEANED_CSV.exists():
        return None
    try:
        return pd.read_csv(CLEANED_CSV, encoding="utf-8-sig").fillna("")
    except Exception:
        return None


def build_rules_page(
    on_navigate_masker: Callable[[], None] | None = None,
) -> Callable[[], None]:
    """Render Page 2 (Make MOGU Sheet) with left rules/run controls and right log/preview."""
    ensure_project_dirs()
    category_rules = load_category_rules(CATEGORY_RULES_FILE)
    preview_mode = "Demo Sample"
    syncing_toggle = False
    has_tidied = False
    is_tidying = False
    cancel_state: dict = {"requested": False, "proc": None}

    ledger_df = pd.DataFrame(DEMO_FIXED_TRANSACTIONS)
    column_order = _ordered_columns(list(ledger_df.columns))
    dragged_col: dict[str, str | None] = {"name": None}
    sort_state: dict[str, object] = {"by": "date", "descending": True}

    with ui.element("div").classes("w-full grid grid-cols-1 lg:grid-cols-12 gap-5 items-start"):
        # --- LEFT COLUMN: Wash & Run Controls + Category Rules + Live Tester ---
        with ui.column().classes("lg:col-span-4 w-full min-w-0 gap-4"):
            with ui.expansion(
                "How Make MOGU Sheet Works",
                value=True,
                icon="help_outline",
            ).classes("w-full bg-purple-50/90 border border-purple-200/80 rounded-2xl shadow-xs"):
                ui.markdown(
                    "1. Click **Start Tidying** to extract, clean, and tag sorted PDFs  — expect roughly **10–40 seconds per PDF** on the first run depending on file size and layout (already-cached PDFs skip in seconds).\n"
                    "2. **Good-Fit** (but not always 100%) Statements: **Amex**, **Capital One**, **Chase**, **Revolut**, **Wise**, and **支付宝/Alipay**; works best on general tables that have clear `Date`, `Description`, and `Amount` columns.\n"
                    "3. **Quick Check:** Always glance at **Do the Numbers Add Up?** on the right after tidying to spot any missing or extra rows."
                ).classes("text-xs text-purple-950 leading-relaxed")

            with ui.card().classes("w-full rounded-2xl bg-white/90 border border-purple-100 shadow-sm"):

                ui.label("Wash, Slice & Tag").classes("text-base font-semibold text-purple-950")

                with ui.column().classes("gap-1"):
                    enable_ocr_cb = ui.checkbox(
                        "Enable OCR (scanned PDFs only)",
                        value=False,
                    ).props("color=primary")
                    force_reparse_cb = ui.checkbox("Re-extract cached PDFs", value=False).props("color=primary")

                    def confirm_clear_cache() -> None:
                        with ui.dialog() as dlg, ui.card().classes("w-96 rounded-2xl"):
                            ui.label("Clear Cached PDF Tables?").classes("text-lg font-bold text-purple-950")
                            ui.label(
                                "This removes extracted JSON cache files in data/cache/. "
                                "Your PDF statements in data/raw/ will not be touched."
                            ).classes("text-xs text-purple-900/80")

                            def do_clear() -> None:
                                removed = clear_cache_dir(CACHE_DIR)
                                dlg.close()
                                log.push(f"[CACHE] Cleared {removed} cached JSON file(s).")
                                _soft_notify(f"Cleared {removed} cached table file(s).", "positive")

                            with ui.row().classes("w-full justify-end gap-2 mt-3"):
                                ui.button("Cancel", on_click=dlg.close).props("flat")
                                ui.button(
                                    "Clear Cache",
                                    color="negative",
                                    on_click=do_clear,
                                ).props("text-color=white")
                        dlg.open()

                    clear_cache_btn = (
                   ui.button(
                       "Clear Cache",
                       icon="delete_sweep",
                       color="negative",
                       on_click=confirm_clear_cache,
                    )
                   .props("outline dense")
                   .classes("rounded-lg self-start ml-2")
                )

                enable_ocr_cb.on_value_change(
                    lambda e: _soft_notify(
                        "Best for scanned PDFs — OCR takes extra time locally, please be patient!",
                        "info",
                    )
                    if e.value
                    else None
                )

                progress = ui.linear_progress(value=0.0, show_value=False, color="primary").classes(
                    "w-full mt-2 rounded"
                )
                run_status_label = ui.label("").classes("text-xs font-medium text-purple-800 mt-1 hidden")

                with ui.row().classes("gap-2 mt-3 flex-wrap"):
                    run_btn = (
                        ui.button("Start Tidying", icon="auto_fix_high", color="primary")
                        .props("text-color=white")
                        .classes("rounded-lg")
                    )
                    stop_btn = (
                        ui.button("Stop Tidying", icon="stop", color="warning")
                        .props("text-color=white")
                        .classes("rounded-lg hidden")
                    )                        
                with ui.expansion(
                    "How Cached PDFs & Cache Clearing Work",
                    value=False,
                    icon="help_outline",
                ).classes("w-full mt-3 bg-purple-50/80 border border-purple-100 rounded-xl"):
                    ui.markdown(
                        "- **What are cached PDFs?** The first time MOGU reads a PDF, it saves the extracted tables locally in `data/cache/`. Future runs reuse those saved tables so **Start Tidying** finishes in seconds.\n"
                        "- **When to check *Re-extract cached PDFs*:** Check it if you replaced a PDF with the same filename, turned on **Enable OCR** for scanned pages, or want to re-read every PDF from `data/raw/`.\n"
                        "- **When to click *Clear Cache*:** Use it to delete old saved table files when you want to free disk space or start with a completely clean extraction state (your original PDFs in `data/raw/` stay untouched)."
                    ).classes("text-xs text-purple-950")

            # Category Rules Editor
            with ui.card().classes("w-full rounded-2xl bg-white/90 border border-purple-100 shadow-sm"):
                with ui.row().classes("w-full justify-between items-center"):
                    ui.label("Category Tag Rules").classes("text-base font-semibold text-purple-950")
                    with ui.row().classes("gap-1"):
                        ui.button(
                            "Add Rule",
                            icon="add",
                            color="primary",
                            on_click=lambda: open_cat_dialog(None),
                        ).props("dense text-color=white").classes("rounded-lg")
                        ui.button("Reload", icon="refresh", on_click=lambda: reload_cat_rules()).props(
                            "flat dense color=primary"
                        )

                ui.label(
                    "Evaluated top-to-bottom. For Simple mode, separate keywords with English commas (,)."
                ).classes("text-[11px] text-purple-900/70 mb-1")

                with ui.row().classes("gap-2 mb-2 flex-wrap"):
                    run_rules_btn = (
                        ui.button("Run Tagging", icon="play_arrow", color="primary")
                        .props("dense text-color=white")
                        .classes("rounded-lg")
                    )
                    run_rules_btn.disable()
                    run_rules_btn.tooltip("Run Start Tidying first to enable tagging")
                    if on_navigate_masker is not None:
                        ui.button(
                            "Need AI Rules? Mask Files",
                            icon="shield",
                            on_click=on_navigate_masker,
                        ).props("outline dense color=primary").classes("rounded-lg")

                cat_table = ui.table(
                    columns=[
                        {"name": "category", "label": "Category", "field": "category", "align": "left"},
                        {"name": "subcategory", "label": "Subcategory", "field": "subcategory", "align": "left"},
                        {"name": "pattern", "label": "Keywords / Pattern", "field": "pattern", "align": "left"},
                        {"name": "mode", "label": "Mode", "field": "mode", "align": "left"},
                        {"name": "actions", "label": "", "field": "actions", "align": "right"},
                    ],
                    rows=category_rules,
                    row_key="id",
                ).props("dense flat").classes("w-full")

                cat_table.add_slot(
                    "body-cell-actions",
                    r"""
                    <q-td :props="props" class="text-right">
                        <q-btn flat dense round size="sm" icon="edit" color="primary"
                               @click="$parent.$emit('edit_row', props.row)" />
                        <q-btn flat dense round size="sm" icon="delete" color="negative"
                               @click="$parent.$emit('delete_row', props.row)" />
                    </q-td>
                    """,
                )

                def reload_cat_rules(notify: bool = True) -> None:
                    category_rules[:] = load_category_rules(CATEGORY_RULES_FILE)
                    cat_table.rows = [dict(r) for r in category_rules]
                    cat_table.update()
                    if notify:
                        _soft_notify("Reloaded category rules.", "info")

                def open_cat_dialog(existing: dict | None = None) -> None:
                    is_edit = existing is not None
                    with ui.dialog() as dlg, ui.card().classes("w-96 rounded-2xl"):
                        ui.label("Edit Tag Rule" if is_edit else "New Tag Rule").classes(
                            "text-lg font-bold text-purple-950"
                        )
                        in_cat = ui.input(
                            "Category",
                            value=existing["category"] if is_edit else "",
                            placeholder="e.g. Food",
                        ).classes("w-full")
                        in_sub = ui.input(
                            "Subcategory",
                            value=existing["subcategory"] if is_edit else "",
                            placeholder="e.g. Groceries",
                        ).classes("w-full")
                        mode_toggle = ui.toggle(
                            ["Simple", "Regex"],
                            value=existing["mode"] if is_edit else "Simple",
                        ).props("toggle-color=primary")
                        in_pat = ui.input(
                            "Keywords (English commas) or Regex",
                            value=existing["pattern"] if is_edit else "",
                            placeholder="e.g. mushroom, coffee",
                        ).classes("w-full")
                        ui.label("Tip: Use English commas (,) — not Chinese commas (，).").classes(
                            "text-[11px] text-purple-900/65 -mt-1"
                        )

                        def _commit_save(clean_pat: str, overwrite_target: dict | None = None) -> None:
                            clean_cat = in_cat.value.strip()
                            clean_sub = in_sub.value.strip() or "Uncategorized"
                            if overwrite_target is not None:
                                overwrite_target.update(
                                    pattern=clean_pat,
                                    mode=mode_toggle.value,
                                    category=clean_cat,
                                    subcategory=clean_sub,
                                )
                                if is_edit and existing is not overwrite_target:
                                    category_rules[:] = [
                                        r for r in category_rules if r is not existing
                                    ]
                            elif is_edit:
                                existing.update(
                                    pattern=clean_pat,
                                    mode=mode_toggle.value,
                                    category=clean_cat,
                                    subcategory=clean_sub,
                                )
                            else:
                                category_rules.append(
                                    {
                                        "id": _next_id(category_rules),
                                        "pattern": clean_pat,
                                        "mode": mode_toggle.value,
                                        "category": clean_cat,
                                        "subcategory": clean_sub,
                                    }
                                )
                            save_category_rules(category_rules, CATEGORY_RULES_FILE)
                            cat_table.rows = [dict(r) for r in category_rules]
                            cat_table.update()
                            dlg.close()
                            _soft_notify(
                                "Existing tag rule overwritten." if overwrite_target is not None else "Tag rule saved.",
                                "positive",
                            )

                        def save() -> None:
                            pat = in_pat.value.strip()
                            if mode_toggle.value == "Simple":
                                pat = pat.replace("，", ",")
                            clean_cat = in_cat.value.strip()
                            clean_sub = in_sub.value.strip() or "Uncategorized"
                            if not pat or not clean_cat:
                                _soft_notify("Category and Keywords/Regex are required.", "warning")
                                return
                            if mode_toggle.value == "Regex":
                                try:
                                    re.compile(pat)
                                except re.error as err:
                                    _soft_notify(f"Invalid regex: {err}", "negative")
                                    return

                            dup_target = next(
                                (
                                    r
                                    for r in category_rules
                                    if (not is_edit or r is not existing)
                                    and str(r.get("category", "")).strip().lower() == clean_cat.lower()
                                    and str(r.get("subcategory") or "Uncategorized").strip().lower() == clean_sub.lower()
                                ),
                                None,
                            )
                            if dup_target is not None:
                                with ui.dialog().props("persistent") as dup_dlg, ui.card().classes("w-96 rounded-2xl"):
                                    ui.label("Duplicate Category & Subcategory").classes(
                                        "text-lg font-bold text-purple-950"
                                    )
                                    ui.label(
                                        f"A rule for '{dup_target.get('category')} / {dup_target.get('subcategory')}' "
                                        f"already exists ([{dup_target.get('mode')}] {dup_target.get('pattern')}). "
                                        "Do you want to overwrite it?"
                                    ).classes("text-xs text-purple-900/80")

                                    def choose_overwrite() -> None:
                                        dup_dlg.close()
                                        _commit_save(pat, overwrite_target=dup_target)

                                    def choose_keep_both() -> None:
                                        dup_dlg.close()
                                        _commit_save(pat, overwrite_target=None)

                                    with ui.row().classes("w-full justify-end gap-2 mt-3"):
                                        ui.button("Cancel", on_click=dup_dlg.close).props("flat")
                                        ui.button("Keep Both", on_click=choose_keep_both).props(
                                            "outline color=primary"
                                        )
                                        ui.button(
                                            "Yes, Overwrite",
                                            color="primary",
                                            on_click=choose_overwrite,
                                        ).props("text-color=white")
                                dup_dlg.open()
                                return

                            _commit_save(pat, overwrite_target=None)

                        with ui.row().classes("w-full justify-end gap-2 mt-3"):
                            ui.button("Cancel", on_click=dlg.close).props("flat")
                            ui.button("Save", color="primary", on_click=save).props("text-color=white")
                    dlg.open()

                def delete_cat(e) -> None:
                    row_id = e.args.get("id")
                    category_rules[:] = [row for row in category_rules if row.get("id") != row_id]
                    save_category_rules(category_rules, CATEGORY_RULES_FILE)
                    cat_table.rows = [dict(r) for r in category_rules]
                    cat_table.update()
                    _soft_notify("Tag rule removed.", "info")

                cat_table.on(
                    "edit_row",
                    lambda e: open_cat_dialog(next(r for r in category_rules if r["id"] == e.args["id"])),
                )
                cat_table.on("delete_row", delete_cat)

                with ui.card().classes("w-full mt-3 bg-purple-50/80 border border-purple-200/80 rounded-xl"):
                    ui.label("Try Your Rules Live").classes("text-xs font-semibold text-purple-950")
                    test_input = ui.input(
                        placeholder="Type a description, e.g. Magical Mushroom Mixer"
                    ).props("dense").classes("w-full bg-white rounded-lg")
                    test_result = ui.label("Enter text above to test matching.").classes(
                        "text-xs font-medium text-purple-900"
                    )

                    def run_test(e) -> None:
                        sample = (e.value or "").strip()
                        if not sample:
                            test_result.text = "Enter text above to test matching."
                            return
                        for rule in category_rules:
                            if match_rule(sample, rule["pattern"], rule["mode"]):
                                test_result.text = (
                                    f"Matched [{rule['mode']}] '{rule['pattern']}' -> "
                                    f"{rule['category']} / {rule['subcategory']}"
                                )
                                return
                        test_result.text = "No match -> Other / Uncategorized"

                    test_input.on_value_change(run_test)

        # --- RIGHT COLUMN: Scrollable Log & Table Preview ---
        with ui.column().classes("lg:col-span-8 w-full min-w-0 gap-4"):
            with ui.card().classes("w-full rounded-2xl bg-white/90 border border-purple-100 shadow-sm"):
                ui.label("Washing, Slicing & Tagging Log").classes("text-base font-semibold text-purple-950")
                log = ui.log(max_lines=200).classes(
                    "mogu-dark-log w-full min-w-0 h-44 overflow-auto "
                    "bg-purple-950 text-purple-200 font-mono text-xs leading-relaxed p-3 rounded-xl "
                    "[&>div]:whitespace-pre [&>div]:w-max [&>div]:min-w-full"
                )
            recon_card = ui.card().classes("w-full rounded-2xl bg-white/90 border border-purple-100 shadow-sm hidden")
            with recon_card:
                with ui.expansion(
                    "Do the Numbers Add Up?",
                    value=True,
                ).classes("w-full bg-purple-50/60 border border-purple-100 rounded-xl font-semibold text-purple-950") as recon_exp:
                    ui.markdown(
                        "- **Extracted Total:** Sum of all extracted transaction amounts in that PDF.\n"
                        "- **Statement Change:** Difference between the Starting (or Previous) Balance and Ending (or New) Balance detected on the PDF.\n"
                        "- **Difference:** `Extracted Total − Statement Change` (`0.00` = **Matched**; non-zero = **Needs Check**, meaning some rows may be missing or duplicated).\n"
                        "- **Not Applicable:** MOGU did not detect a paired starting and ending balance summary on that PDF layout (this does not automatically mean rows are missing)."
                    ).classes("text-xs font-normal text-purple-900/85 mb-2")
                    recon_summary_label = ui.label("").classes("text-xs font-semibold text-purple-950 mb-2")
                    recon_table = ui.table(
                        columns=[
                            {"name": "account", "label": "Account", "field": "account", "align": "left"},
                            {"name": "source_file", "label": "PDF File", "field": "source_file", "align": "left"},
                            {"name": "rows", "label": "Extracted Num. Rows", "field": "rows", "align": "right"},
                            {"name": "actual_net", "label": "Extracted Total", "field": "actual_net", "align": "right"},
                            {"name": "expected_net", "label": "Statement Change", "field": "expected_net", "align": "right"},
                            {"name": "diff", "label": "Difference", "field": "diff", "align": "right"},
                            {"name": "status", "label": "Check Result", "field": "status", "align": "left"},
                        ],
                        rows=[],
                        row_key="_key",
                    ).props("dense flat").classes("w-full font-normal")


            with ui.card().classes(
                "w-full rounded-2xl bg-white/90 border border-purple-100 shadow-sm"
            ) as preview_card:
                with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                    with ui.row().classes("items-center gap-2"):
                        preview_title = ui.label("Table Preview").classes(
                            "text-lg font-bold text-purple-950"
                        )
                        status_badge = ui.badge("Demo Sample", color="warning").props("text-color=white")
                    mode_toggle = ui.toggle(
                        ["Demo Sample", "Current Ledger"],
                        value="Demo Sample",
                    ).props("dense toggle-color=primary")

                table_subtitle = ui.label("").classes("text-xs text-purple-900/75")

                search_input = (
                    ui.input(placeholder="Search description, currency, category, or account...")
                    .props("clearable dense outlined color=primary")
                    .classes("w-full sm:w-80 bg-white rounded-lg mt-1")
                )

                with ui.column().classes("w-full gap-1 mt-1 p-2 rounded-xl bg-purple-50/60 border border-purple-100"):
                    with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                        ui.label("Columns (drag chips to reorder, click × to hide):").classes(
                            "text-xs font-semibold text-purple-900"
                        )
                        add_col_select = (
                            ui.select(options=[], label="Add hidden column", on_change=lambda e: add_column(e.value))
                            .props("dense outlined options-dense color=primary")
                            .classes("w-48 bg-white rounded-lg")
                        )
                    col_chips_row = ui.row().classes("w-full items-center gap-1.5 flex-wrap")

                # Action buttons placed directly below Search & Column bar, right above the Table
                with ui.row().classes("w-full items-center justify-between flex-wrap gap-2 mt-2"):
                    with ui.row().classes("gap-2 flex-wrap"):
                        ui.button(
                            "Export CSV",
                            icon="download",
                            color="primary",
                            on_click=lambda: export_csv(),
                        ).props("dense text-color=white").classes("rounded-lg")
                        ui.button(
                            "Load Saved CSV",
                            icon="table_view",
                            on_click=lambda: load_saved_csv(),
                        ).props("outline dense color=primary").classes("rounded-lg")
                        ui.button(
                            "Reset Columns",
                            icon="view_column",
                            on_click=lambda: reset_column_order(),
                        ).props("outline dense color=primary").classes("rounded-lg")
                    summary_label = ui.label("").classes("text-base font-semibold text-purple-900")

                # Top-synced horizontal scrollbar placed right above the table body
                top_scroll_bar = ui.element("div").classes("w-full overflow-x-auto overflow-y-hidden h-4 mt-1")
                with top_scroll_bar:
                    top_scroll_spacer = ui.element("div").classes("h-1")

                table_container = (
                    ui.element("div")
                    .style("scrollbar-width: none;")
                    .classes("w-full overflow-x-auto [&::-webkit-scrollbar]:hidden")
                )
                with table_container:
                    table = (
                        ui.table(
                            columns=[
                                {"name": col, "label": col, "field": col, "sortable": True, "align": "left"}
                                for col in column_order
                            ],
                            rows=[],
                            row_key="_row_id",
                            pagination={
                                "sortBy": "date",
                                "descending": True,
                                "page": 1,
                                "rowsPerPage": PREVIEW_ROW_LIMIT,
                            },
                        )
                        .props("dense flat binary-state-sort")
                        .classes("w-full [&_.q-table__middle]:overflow-visible")
                    )

                with ui.expansion(
                    "Missing rows or shifted columns? Share a masked sample",
                    value=False,
                    icon="help_outline",
                ).classes("w-full mt-3 bg-purple-50/70 border border-purple-100 rounded-xl"):
                    ui.markdown(
                        "1. Go to **3. Mask Files** and generate a **Masked Summary Table** (personal names, numbers, and amounts are redacted locally).\n"
                        "2. Glance through the masked output to confirm no private details remain.\n"
                        "3. Paste that masked Markdown table into a **GitHub Issue** on the MOGU Sheets repository so support for that bank layout can be added."
                    ).classes("text-xs text-purple-950")

    def _sync_top_scrollbar() -> None:
        ui.run_javascript(
            f"""
            (() => {{
                const topEl = getElement({top_scroll_bar.id});
                const spacerEl = getElement({top_scroll_spacer.id});
                const bodyEl = getElement({table_container.id});
                if (!topEl || !spacerEl || !bodyEl) return;
                const syncWidth = () => {{
                    spacerEl.style.width = bodyEl.scrollWidth + 'px';
                    topEl.style.display = bodyEl.scrollWidth > bodyEl.clientWidth + 1 ? 'block' : 'none';
                }};
                if (!topEl._moguBound) {{
                    topEl._moguBound = true;
                    topEl.addEventListener('scroll', () => {{ bodyEl.scrollLeft = topEl.scrollLeft; }});
                    bodyEl.addEventListener('scroll', () => {{ topEl.scrollLeft = bodyEl.scrollLeft; }});
                    const ro = new ResizeObserver(syncWidth);
                    ro.observe(bodyEl);
                    if (bodyEl.firstElementChild) ro.observe(bodyEl.firstElementChild);
                }}
                requestAnimationFrame(syncWidth);
            }})();
            """
        )

    def _set_toggle_silent(value: str) -> None:
        nonlocal syncing_toggle
        syncing_toggle = True
        try:
            if mode_toggle.value != value:
                mode_toggle.value = value
        finally:
            syncing_toggle = False

    def move_column(src_col: str | None, dst_col: str) -> None:
        if not src_col or src_col == dst_col or src_col not in column_order or dst_col not in column_order:
            return
        src_idx = column_order.index(src_col)
        dst_idx = column_order.index(dst_col)
        column_order.insert(dst_idx, column_order.pop(src_idx))
        render_column_chips()
        refresh_ledger_table()

    def remove_column(col_name: str) -> None:
        if len(column_order) <= 1:
            _soft_notify("Keep at least one column visible.", "warning")
            return
        if col_name in column_order:
            column_order.remove(col_name)
        render_column_chips()
        refresh_ledger_table()

    def add_column(col_name: str | None) -> None:
        if col_name and col_name not in column_order:
            column_order.append(col_name)
            add_col_select.value = None
            render_column_chips()
            refresh_ledger_table()

    def render_column_chips() -> None:
        avail = list(ledger_df.columns)
        hidden = [c for c in avail if c not in column_order]
        add_col_select.options = hidden
        add_col_select.update()

        col_chips_row.clear()
        with col_chips_row:
            for col in column_order:
                with (
                    ui.element("div")
                    .props("draggable=true")
                    .classes(
                        "inline-flex items-center gap-1 px-2.5 py-1 rounded-full "
                        "bg-white border border-purple-300 text-xs font-medium text-purple-950 "
                        "cursor-move select-none shadow-2xs hover:bg-purple-100"
                    ) as chip
                ):
                    chip.on("dragstart", lambda _, c=col: dragged_col.update({"name": c}))
                    chip.on("dragover.prevent", lambda _: None)
                    chip.on("drop.prevent", lambda _, c=col: move_column(dragged_col["name"], c))
                    ui.icon("drag_indicator", size="14px").classes("text-primary")
                    ui.label(col)
                    ui.button(
                        icon="close",
                        on_click=lambda _, c=col: remove_column(c),
                    ).props("flat dense round size=xs color=primary")

    def reset_column_order() -> None:
        nonlocal column_order
        column_order = _ordered_columns(list(ledger_df.columns))
        render_column_chips()
        refresh_ledger_table()

    def _sort_dataframe(df: pd.DataFrame) -> pd.DataFrame:
        sort_col = sort_state.get("by")
        if df.empty or not sort_col or sort_col not in df.columns:
            return df
        asc = not bool(sort_state.get("descending", True))
        if sort_col == "amount":
            sort_keys = pd.to_numeric(df["amount"], errors="coerce")
            order = sort_keys.sort_values(ascending=asc, kind="mergesort", na_position="last").index
            return df.loc[order].reset_index(drop=True)
        sort_keys = df[sort_col].astype(str).str.strip().str.lower().replace("", pd.NA)
        order = sort_keys.sort_values(ascending=asc, kind="mergesort", na_position="last").index
        return df.loc[order].reset_index(drop=True)

    def refresh_ledger_table(target_mode: str | None = None) -> None:
        nonlocal ledger_df, preview_mode, column_order
        if target_mode is not None:
            preview_mode = target_mode
            _set_toggle_silent(target_mode)

        if preview_mode == "Current Ledger":
            live_df = load_cleaned_csv_data()
            if live_df is not None:
                ledger_df = live_df
                table_subtitle.text = ""
                table_subtitle.classes(add="hidden")
            else:
                ledger_df = pd.DataFrame(columns=DEFAULT_COLUMN_ORDER)
                table_subtitle.text = "No cleaned rows yet — showing empty ledger."
                table_subtitle.classes(remove="hidden")
            preview_title.text = "Table Preview"
            status_badge.text = "Live Ledger"
            status_badge.props("color=purple-2 text-color=purple-10")
        else:
            ledger_df = pd.DataFrame(DEMO_FIXED_TRANSACTIONS)
            preview_title.text = "Table Preview"
            status_badge.text = "Demo Sample"
            status_badge.props("color=warning text-color=white")
            table_subtitle.text = ""
            table_subtitle.classes(add="hidden")

        avail_cols = list(ledger_df.columns)
        valid_order = [c for c in column_order if c in avail_cols]
        column_order = valid_order if valid_order else _ordered_columns(avail_cols)
        render_column_chips()

        keyword = (search_input.value or "").strip().lower()
        if not keyword or ledger_df.empty:
            filtered = ledger_df
        else:
            mask = ledger_df.apply(
                lambda row: row.astype(str).str.lower().str.contains(keyword, na=False).any(),
                axis=1,
            )
            filtered = ledger_df[mask]

        filtered = _sort_dataframe(filtered)
        preview_slice = filtered.head(PREVIEW_ROW_LIMIT)
    
        display_rows = []
        for idx, rec in enumerate(preview_slice.to_dict(orient="records")):
            rec["_row_id"] = idx
            display_rows.append(rec)

        table.columns = [
            {"name": col, "label": col, "field": col, "sortable": True, "align": "left"}
            for col in column_order
        ]
        table.rows = display_rows

        table.pagination = {
            "sortBy": sort_state.get("by"),
            "descending": bool(sort_state.get("descending", True)),
            "page": 1,
            "rowsPerPage": PREVIEW_ROW_LIMIT,
        }

        table.update()

        stale_hint = (
            "  —  Previous ledger shown; tidying is still running!"
            if (preview_mode == "Current Ledger" and is_tidying)
            else ""
        )
        summary_label.text = (
            f"Previewing first {len(display_rows)} of {len(filtered)} matching rows ({len(ledger_df)} total)"
            f"{stale_hint}"
        )
        _sync_top_scrollbar()

    def load_saved_csv() -> None:
        live_df = load_cleaned_csv_data()
        if live_df is None:
            _soft_notify("No saved cleaned CSV found yet — run Start Tidying first.", "warning")
            _set_toggle_silent("Demo Sample")
            return
        refresh_ledger_table(target_mode="Current Ledger")
        _soft_notify("Loaded saved CSV into preview.", "positive")

    def export_csv() -> None:
        live_df = load_cleaned_csv_data()
        if live_df is None or live_df.empty:
            _soft_notify("No cleaned CSV yet. Run Start Tidying first.", "warning")
            return
        
        sorted_df = _sort_dataframe(live_df)
        export_cols = [c for c in column_order if c in sorted_df.columns]
        df_export = sorted_df[export_cols] if export_cols else sorted_df

        if getattr(app.native, "main_window", None) is not None:
            downloads_dir = get_downloads_dir()
            dest = unique_target_path(downloads_dir, "all_transactions_cleaned.csv")
            df_export.to_csv(dest, index=False, encoding="utf-8-sig")
            _soft_notify(f"Saved CSV to Downloads: {dest.name}", "positive")
        else:
            export_path = OUTPUT_DIR / "all_transactions_export.csv"
            export_path.parent.mkdir(parents=True, exist_ok=True)
            df_export.to_csv(export_path, index=False, encoding="utf-8-sig")
            ui.download(str(export_path), filename="all_transactions_cleaned.csv")
            _soft_notify("Downloading unified CSV!", "positive")

    def stop_tidying() -> None:
        cancel_state["requested"] = True
        proc = cancel_state.get("proc")
        if proc is not None and proc.poll() is None:
            proc.terminate()
        run_status_label.text = "Stopping tidying..."
        log.push("[STOP] Cancellation requested — stopping current step...")

    async def run_cleaning_pipeline() -> None:
        nonlocal has_tidied, is_tidying
        is_tidying = True
        refresh_ledger_table()
        cancel_state["requested"] = False
        cancel_state["proc"] = None
        run_btn.disable()
        clear_cache_btn.disable()
        run_rules_btn.disable()
        stop_btn.classes(remove="hidden")
        log.clear()
        progress.value = 0.08
        run_status_label.text = "Tidying in progress locally... Click 'Stop Tidying' anytime to cancel."
        run_status_label.classes(remove="hidden")
        main_loop = asyncio.get_running_loop()

        def push_log_threadsafe(msg: str) -> None:
            main_loop.call_soon_threadsafe(log.push, msg)

        def set_progress_threadsafe(val: float) -> None:
            main_loop.call_soon_threadsafe(setattr, progress, "value", val)

        try:
            ensure_project_dirs()
            latest_cat_rules = load_category_rules(CATEGORY_RULES_FILE)
            enable_ocr = bool(enable_ocr_cb.value)
            force_reparse = bool(force_reparse_cb.value)

            log.push(f"[1/3] Washing & slicing PDF tables from {short_path(RAW_DIR)}...")
            await asyncio.to_thread(
                _run_batched_extraction,
                RAW_DIR,
                CACHE_DIR,
                enable_ocr,
                force_reparse,
                push_log_threadsafe,
                set_progress_threadsafe,
                cancel_state,
            )

            if cancel_state.get("requested"):
                raise _TidyingCancelled()

            progress.value = 0.60
            log.push(f"[2/3] Cleaning cached tables into {short_path(OUTPUT_DIR)}...")
            merged_df, _, recon_report = await asyncio.to_thread(
                clean_all_accounts_with_report,
                cache_dir=CACHE_DIR,
                plugins_dir=CLEANERS_DIR,
                output_dir=OUTPUT_DIR,
                raw_dir=RAW_DIR,
                log_fn=push_log_threadsafe,
            )

            if cancel_state.get("requested"):
                raise _TidyingCancelled()

            progress.value = 0.85
            log.push(f"[3/3] Organizing & tagging with {len(latest_cat_rules)} rule(s)...")
            tagged_df = await asyncio.to_thread(
                categorize_transactions,
                df=merged_df,
                rules=latest_cat_rules,
                overrides_path=USER_OVERRIDES_CSV,
            )

            ordered = _ordered_columns(list(tagged_df.columns))
            tagged_df = tagged_df[ordered]
            tagged_df.to_csv(CLEANED_CSV, index=False, encoding="utf-8-sig")

            progress.value = 1.0
            has_tidied = True
            is_tidying = False
            log.push(f"[ALL DONE] {len(tagged_df)} washed & tagged rows ready!")
            refresh_ledger_table(target_mode="Current Ledger")

            preview_card.classes(remove="mogu-soft-flash")
            preview_card.classes(add="mogu-soft-flash")
            ui.timer(3.2, lambda: preview_card.classes(remove="mogu-soft-flash"), once=True)

            if recon_report:
                balanced_cnt = sum(1 for r in recon_report if r["status"] == "Balanced")
                mismatch_cnt = sum(1 for r in recon_report if r["status"] == "Mismatch")
                na_cnt = sum(1 for r in recon_report if r["status"] == "N/A")
                recon_summary_label.text = (
                    f"{balanced_cnt} Matched  |  {mismatch_cnt} Needs Check  |  {na_cnt} Not Applicable"
                )
                formatted_rows = []
                for idx, r in enumerate(recon_report):
                    formatted_rows.append({
                        "_key": idx,
                        "account": r["account"],
                        "source_file": r["source_file"],
                        "rows": r["rows"],
                        "actual_net": f"{r['actual_net']:,.2f}",
                        "expected_net": f"{r['expected_net']:,.2f}" if r["expected_net"] is not None else "—",
                        "diff": f"{r['diff']:+.2f}" if r["diff"] is not None else "—",
                        "status": (
                            "Matched" if r["status"] == "Balanced"
                            else ("Needs Check" if r["status"] == "Mismatch" else "Not Applicable")
                        ),
                    })
                recon_table.rows = formatted_rows
                recon_table.row_key = "_key"
                recon_table.update()
                recon_exp.set_value(True)
                recon_card.classes(remove="hidden")
            else:
                recon_card.classes(add="hidden")

            _soft_notify(f"MOGU finished ({len(tagged_df)} rows).", "positive")
        except _TidyingCancelled:
            progress.value = 0.0
            log.push("[STOPPED] Tidying cancelled by user (already extracted PDFs stay cached).")
            _soft_notify("Tidying stopped.", "info")
        except Exception as err:
            log.push(f"[ERROR] {err}")
            _soft_notify(f"Pipeline error: {err}", "negative")
        finally:
            is_tidying = False
            cancel_state["requested"] = False
            cancel_state["proc"] = None
            stop_btn.classes(add="hidden")
            run_status_label.classes(add="hidden")
            run_btn.enable()
            clear_cache_btn.enable()
            if has_tidied:
                run_rules_btn.enable()

    async def run_tagging_only() -> None:
        """Apply updated category rules directly onto the existing cleaned ledger without re-running Docling."""
        if not has_tidied:
            _soft_notify("Run Start Tidying first before Run Tagging.", "warning")
            return
        existing_df = load_cleaned_csv_data()
        if existing_df is None or existing_df.empty:
            _soft_notify("No tidied ledger found yet. Run Start Tidying first.", "warning")
            return

        run_rules_btn.disable()
        run_btn.disable()
        try:
            latest_cat_rules = load_category_rules(CATEGORY_RULES_FILE)
            base_df = existing_df.drop(columns=["category", "subcategory"], errors="ignore")
            tagged_df = await asyncio.to_thread(
                categorize_transactions,
                df=base_df,
                rules=latest_cat_rules,
                overrides_path=USER_OVERRIDES_CSV,
            )
            ordered = _ordered_columns(list(tagged_df.columns))
            tagged_df = tagged_df[ordered]
            tagged_df.to_csv(CLEANED_CSV, index=False, encoding="utf-8-sig")

            log.push(
                f"[TAG] Re-tagged {len(tagged_df)} row(s) with {len(latest_cat_rules)} rule(s) "
                "(no PDF re-extraction)."
            )
            refresh_ledger_table(target_mode="Current Ledger")
            preview_card.classes(remove="mogu-soft-flash")
            preview_card.classes(add="mogu-soft-flash")
            ui.timer(3.2, lambda: preview_card.classes(remove="mogu-soft-flash"), once=True)
            _soft_notify(f"Re-tagged {len(tagged_df)} rows.", "positive")
        except Exception as err:
            log.push(f"[ERROR] Tagging failed: {err}")
            _soft_notify(f"Tagging error: {err}", "negative")
        finally:
            run_btn.enable()
            if has_tidied:
                run_rules_btn.enable()

    def on_mode_switch(e) -> None:
        if syncing_toggle:
            return
        if e.value == "Current Ledger":
            refresh_ledger_table(target_mode="Current Ledger")
        else:
            refresh_ledger_table(target_mode="Demo Sample")

    run_btn.on_click(run_cleaning_pipeline)
    stop_btn.on_click(stop_tidying)
    run_rules_btn.on_click(run_tagging_only)
    mode_toggle.on_value_change(on_mode_switch)
    search_input.on_value_change(lambda _: refresh_ledger_table())

    def on_table_pagination(e) -> None:
        args = e.args if isinstance(e.args, dict) else {}
        new_by = args.get("sortBy")
        new_desc = bool(args.get("descending", False))
        if not new_by:
            return
        if new_by == sort_state["by"] and new_desc == sort_state["descending"]:
            return
        sort_state["by"] = new_by
        sort_state["descending"] = new_desc
        refresh_ledger_table()

    table.on("update:pagination", on_table_pagination)


    refresh_ledger_table(target_mode="Demo Sample")

    def sync_all_views() -> None:
        reload_cat_rules(notify=False)

    return sync_all_views