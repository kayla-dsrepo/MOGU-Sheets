"""Page 3: Mask Files — privacy settings, semantic merchant export, and AI rule import."""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
from typing import Callable

from nicegui import app, ui

from core.categorizer import inspect_ai_category_rules, merge_ai_category_rules
from core.masker import (
    build_ai_rule_prompt,
    export_cleaned_budget_md,
    extract_uncategorized_merchants_with_stats,
    load_masking_config,
    save_masking_config,
)
from core.settings import (
    CATEGORY_RULES_FILE,
    CLEANED_CSV,
    MASKERS_DIR,
    MASKING_CONFIG_FILE,
    ensure_project_dirs,
)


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


def _copy_text_native_os(text: str) -> bool:
    """Write text directly to the OS clipboard when running in native desktop mode."""
    try:
        if os.name == "nt":
            from ctypes import wintypes

            CF_UNICODETEXT = 13
            GMEM_MOVEABLE = 0x0002

            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32

            kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
            kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
            kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
            kernel32.GlobalLock.restype = wintypes.LPVOID
            kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
            kernel32.GlobalUnlock.restype = wintypes.BOOL
            kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
            kernel32.GlobalFree.restype = wintypes.HGLOBAL

            user32.OpenClipboard.argtypes = [wintypes.HWND]
            user32.OpenClipboard.restype = wintypes.BOOL
            user32.EmptyClipboard.argtypes = []
            user32.EmptyClipboard.restype = wintypes.BOOL
            user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
            user32.SetClipboardData.restype = wintypes.HANDLE
            user32.CloseClipboard.argtypes = []
            user32.CloseClipboard.restype = wintypes.BOOL

            encoded = (text + "\x00").encode("utf-16-le")
            h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
            if not h_mem:
                return False
            ptr = kernel32.GlobalLock(h_mem)
            if not ptr:
                kernel32.GlobalFree(h_mem)
                return False
            try:
                ctypes.memmove(ptr, encoded, len(encoded))
            finally:
                kernel32.GlobalUnlock(h_mem)

            if not user32.OpenClipboard(None):
                kernel32.GlobalFree(h_mem)
                return False
            try:
                user32.EmptyClipboard()
                if not user32.SetClipboardData(CF_UNICODETEXT, h_mem):
                    kernel32.GlobalFree(h_mem)
                    return False
            finally:
                user32.CloseClipboard()
            return True

        if sys.platform == "darwin":
            subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True)
            return True

        for cmd in (
            ["wl-copy"],
            ["xclip", "-selection", "clipboard"],
            ["xsel", "--clipboard", "--input"],
        ):
            try:
                subprocess.run(cmd, input=text.encode("utf-8"), check=True)
                return True
            except FileNotFoundError:
                continue
    except Exception:
        return False
    return False


def build_masker_page(
    on_rules_imported: Callable[[], None] | None = None,
    on_navigate_sheet: Callable[[], None] | None = None,
) -> Callable[[], None]:
    """Render Page 3 (Mask Files) and return a refresh callback."""
    ensure_project_dirs()
    cfg = load_masking_config(MASKING_CONFIG_FILE)

    ui.label("3. Mask Files").classes("text-2xl font-bold text-purple-950")
    ui.label(
        "Use local Semantic Masking to hide personal details, let any AI draft JSON category rules, "
        "and import them straight back into Make MOGU Sheet."
    ).classes("text-sm text-purple-900/75 mb-4")

    with ui.element("div").classes("w-full grid grid-cols-1 lg:grid-cols-12 gap-5 items-start"):
        # --- LEFT COLUMN: Friendly Guide + Masking Prefs ---
        with ui.column().classes("lg:col-span-5 w-full gap-4"):
            with ui.expansion("How MOGU Protects Your Privacy", value=True, icon="help_outline").classes(
                "w-full bg-purple-100/60 border border-purple-200/80 rounded-2xl"
            ):
                ui.markdown(
                    "- **1. Save Names to Hide:** List any personal names below so MOGU redacts them locally.\n"
                    "- **2. Semantic Masking:** Keeps recognizable merchant words readable for categorization "
                    "while stripping US/CA/CN phone numbers, SSN/SIN, IBAN, account/card numbers, street addresses, "
                    "postal codes, alphanumeric codes (`[CODE]`), store numbers, and amounts (`[AMOUNT]`).\n"
                    "- **3. Safe Export:** Transfers (which often carry personal names) are automatically excluded, "
                    "and uncategorized merchants are deduplicated into a short list for a quick 5-second glance."
                ).classes("text-xs text-purple-950")

            with ui.card().classes("w-full rounded-2xl bg-white/90 border border-purple-100 shadow-sm"):
                ui.label("Masking Prefs").classes("text-base font-semibold text-purple-950")
                ui.label("Saved locally in config/masking_config.json.").classes(
                    "text-xs text-purple-900/70 mb-1"
                )
                names_input = ui.input(
                    label="Names to Hide (English commas)",
                    value=", ".join(cfg.get("names_to_hide", [])),
                    placeholder="e.g. Jane Doe, John Smith",
                ).props("color=primary").classes("w-full")
                headers_input = ui.textarea(
                    label="Headers to Keep Visible (English commas)",
                    value=", ".join(cfg.get("keep_headers", [])),
                ).props("rows=3 color=primary").classes("w-full")

                def save_prefs() -> None:
                    updated_cfg = load_masking_config(MASKING_CONFIG_FILE)
                    updated_cfg["names_to_hide"] = [
                        x.strip() for x in names_input.value.replace("，", ",").split(",") if x.strip()
                    ]
                    updated_cfg["keep_headers"] = [
                        x.strip() for x in headers_input.value.replace("，", ",").split(",") if x.strip()
                    ]
                    save_masking_config(updated_cfg, MASKING_CONFIG_FILE)
                    _soft_notify("Masking preferences saved locally.", "positive")

                ui.button(
                    "Save Masking Preferences",
                    icon="save",
                    color="primary",
                    on_click=save_prefs,
                ).props("text-color=white").classes("mt-2 rounded-lg")

        # --- RIGHT COLUMN: Semantic Merchant Export + AI JSON Rule Import ---
        with ui.column().classes("lg:col-span-7 w-full gap-4"):
            with ui.card().classes("w-full rounded-2xl bg-white/90 border border-purple-100 shadow-sm"):
                ui.label("Step 1: Export Semantic Masked Merchants").classes(
                    "text-base font-semibold text-purple-950"
                )
                ui.label(
                    "Descriptions with common personal transfer keywords are excluded automatically. Account numbers, alphanumeric IDs, "
                    "embedded amounts ([AMOUNT]), and known names are redacted locally."
                ).classes("text-xs text-purple-900/75")

                with ui.row().classes("gap-2 mt-2 flex-wrap"):
                    extract_btn = (
                        ui.button("Extract Masked Merchants", icon="shield", color="primary")
                        .props("text-color=white")
                        .classes("rounded-lg")
                    )
                    copy_prompt_btn = (
                        ui.button("Copy Prompt + Merchants", icon="content_copy", color="primary")
                        .props("outline")
                        .classes("rounded-lg")
                    )

                with ui.card().classes("w-full bg-orange-50 border border-orange-300 rounded-xl p-3 mt-1"):
                    ui.label(
                        "Take 5 seconds to scan the short list below and delete any personal notes before copying."
                    ).classes("text-xs font-semibold text-orange-800")

                with ui.card().classes("w-full bg-orange-50 border border-orange-300 rounded-xl p-3 mt-1"):
                    ui.label(
                        "MOGU prepares and copies the masked text to your clipboard. It does not automatically "
                        "upload it. Pasting it into an external AI service may share that information with the service provider."
                    ).classes("text-xs font-semibold text-orange-800")

                extract_stats_label = ui.label("").classes("text-base font-semibold text-purple-900 mt-1 hidden")

                merchants_area = (
                    ui.textarea(
                        label="Editable Masked Merchant List (1 per line)",
                        placeholder="Click 'Extract Masked Merchants' after running Page 2 (Make MOGU Sheet)...",
                    )
                    .props("outlined rows=7 color=primary input-class='font-mono text-xs'")
                    .classes("w-full")
                )

                with ui.expansion("Optional: Export Masked Summary Table (Markdown)", value=False).classes(
                    "w-full mt-2 bg-purple-50/50 border border-purple-100 rounded-xl"
                ):
                    budget_md_preview = ui.markdown("_Click below to generate a masked summary table._").classes(
                        "w-full text-xs overflow-auto max-h-56"
                    )

                    def refresh_budget_md() -> None:
                        latest_cfg = load_masking_config(MASKING_CONFIG_FILE)
                        md = export_cleaned_budget_md(
                            CLEANED_CSV,
                            config=latest_cfg,
                            mask_amount=True,
                            plugins_dir=MASKERS_DIR,
                        )
                        budget_md_preview.content = md
                        _soft_notify("Generated masked summary table.", "positive")

                    ui.button("Generate Masked Table", icon="table_rows", on_click=refresh_budget_md).props(
                        "outline dense color=primary"
                    )

            with ui.card().classes("w-full rounded-2xl bg-white/90 border border-purple-100 shadow-sm"):
                ui.label("Step 2: Paste AI-Generated JSON Rules").classes(
                    "text-base font-semibold text-purple-950"
                )
                ui.label(
                    "Paste the JSON array from your AI tool below to merge new rules into Page 2."
                ).classes("text-xs text-purple-900/70 mb-1")

                ai_json_area = (
                    ui.textarea(
                        placeholder='[{"pattern": "mushroom mixer", "mode": "Simple", "category": "Housing", "subcategory": "Home & Daily"}]',
                    )
                    .props("outlined rows=6 color=primary input-class='font-mono text-xs'")
                    .classes("w-full")
                )

                import_status = ui.label("").classes("text-xs font-medium text-purple-900 hidden")

                with ui.row().classes("gap-2 mt-2 flex-wrap"):
                    import_btn = (
                        ui.button("Import & Merge Rules", icon="playlist_add_check", color="primary")
                        .props("text-color=white")
                        .classes("rounded-lg")
                    )
                    if on_navigate_sheet is not None:
                        ui.button(
                            "Go to Make MOGU Sheet",
                            icon="arrow_back",
                            on_click=on_navigate_sheet,
                        ).props("outline color=primary").classes("rounded-lg")

    def handle_extract_merchants() -> None:
        try:
            if not CLEANED_CSV.exists():
                merchants_area.value = ""
                extract_stats_label.text = (
                    "No cleaned ledger found yet. Run 'Start Tidying' on Page 2 first."
                )
                extract_stats_label.classes(remove="hidden")
                _soft_notify(
                    "No cleaned ledger found yet. Run Start Tidying on Page 2 first!",
                    "warning",
                )
                return

            latest_cfg = load_masking_config(MASKING_CONFIG_FILE)
            latest_cfg["names_to_hide"] = [
                x.strip() for x in (names_input.value or "").replace("，", ",").split(",") if x.strip()
            ]
            save_masking_config(latest_cfg, MASKING_CONFIG_FILE)

            merchants, stats = extract_uncategorized_merchants_with_stats(
                csv_path=CLEANED_CSV,
                config=latest_cfg,
                exclude_transfers=True,
                plugins_dir=MASKERS_DIR,
            )
            if not merchants:
                merchants_area.value = ""
                extract_stats_label.text = (
                    f"Checked {stats['total_rows']} row(s): skipped {stats['excluded_transfers']} transfer(s), "
                    "0 non-transfer descriptions left."
                )
                extract_stats_label.classes(remove="hidden")
                _soft_notify(
                    "No cleaned non-transfer rows found yet. Run Start Tidying on Page 2 first!",
                    "warning",
                )
                return

            merchants_area.value = "\n".join(merchants)
            extract_stats_label.text = (
                f"From {stats['total_rows']} total rows, skipped {stats['already_categorized']} tagged, "
                f"{stats['excluded_transfers']} transfers, {stats['duplicates_collapsed']} duplicates "
                f"({stats['extracted']} shown)."
            )
            extract_stats_label.classes(remove="hidden")
            _soft_notify(f"Extracted {len(merchants)} semantic masked merchant line(s).", "positive")
        except Exception as err:
            extract_stats_label.text = f"Extraction failed: {err}"
            extract_stats_label.classes(remove="hidden")
            _soft_notify(f"Extract failed: {err}", "negative")

    async def handle_copy_prompt() -> None:
        text = (merchants_area.value or "").strip()
        if not text:
            _soft_notify("Merchant list is empty — extract masked merchants first.", "warning")
            return

        full_prompt = build_ai_rule_prompt(text)

        if getattr(app.native, "main_window", None) is not None and _copy_text_native_os(full_prompt):
            _soft_notify("Copied AI prompt + masked merchants to clipboard!", "positive")
            return

        js_text = json.dumps(full_prompt)
        copied = False
        try:
            copied = bool(
                await ui.run_javascript(
                    f"""
                    (async () => {{
                        const text = {js_text};
                        if (navigator.clipboard && navigator.clipboard.writeText) {{
                            try {{
                                await navigator.clipboard.writeText(text);
                                return true;
                            }} catch (err) {{}}
                        }}
                        try {{
                            const ta = document.createElement('textarea');
                            ta.value = text;
                            ta.setAttribute('readonly', '');
                            ta.style.position = 'fixed';
                            ta.style.top = '-9999px';
                            ta.style.left = '-9999px';
                            document.body.appendChild(ta);
                            ta.focus();
                            ta.select();
                            ta.setSelectionRange(0, text.length);
                            const ok = document.execCommand('copy');
                            document.body.removeChild(ta);
                            return Boolean(ok);
                        }} catch (err) {{
                            return false;
                        }}
                    }})()
                    """,
                    timeout=3.0,
                )
            )
        except Exception:
            copied = False

        if copied:
            _soft_notify("Copied AI prompt + masked merchants to clipboard!", "positive")
            return

        # Fallback dialog with synchronous browser-click copy when automatic clipboard access is blocked
        with ui.dialog() as dlg, ui.card().classes("w-[36rem] max-w-full rounded-2xl"):
            ui.label("Copy Prompt + Masked Merchants").classes("text-base font-bold text-purple-950")
            ui.label(
                "Automatic clipboard access was blocked. Click Copy Text below or press Ctrl+C / Cmd+C."
            ).classes("text-xs text-purple-900/80")
            prompt_preview = (
                ui.textarea(value=full_prompt)
                .props("outlined readonly rows=10 color=primary input-class='font-mono text-xs'")
                .classes("w-full")
            )
            with ui.row().classes("w-full justify-end gap-2 mt-2"):
                ui.button("Close", on_click=dlg.close).props("flat")
                copy_now_btn = (
                    ui.button("Copy Text", icon="content_copy", color="primary")
                    .props("text-color=white")
                    .classes("rounded-lg")
                )
                copy_now_btn.on(
                    "click",
                    js_handler=f"""
                    () => {{
                        const text = {js_text};
                        const root = getElement({prompt_preview.id});
                        const ta = (root?.$el || root)?.querySelector?.('textarea');
                        if (ta) {{
                            ta.focus();
                            ta.select();
                            ta.setSelectionRange(0, ta.value.length);
                        }}
                        if (navigator.clipboard && navigator.clipboard.writeText) {{
                            navigator.clipboard.writeText(text).catch(() => document.execCommand('copy'));
                        }} else {{
                            document.execCommand('copy');
                        }}
                    }}
                    """,
                )
        dlg.open()

    def _finish_import(raw_json: str, overwrite: bool) -> None:
        changed, _, msg = merge_ai_category_rules(
            raw_json,
            CATEGORY_RULES_FILE,
            overwrite_duplicates=overwrite,
        )
        import_status.text = f"{msg} Return to Page 2 (Make MOGU Sheet) — rules are already updated!"
        import_status.classes(remove="hidden")
        if changed > 0:
            if on_rules_imported is not None:
                on_rules_imported()
            _soft_notify(f"{msg} Page 2 rules updated!", "positive")
        else:
            _soft_notify(msg, "info")

    def handle_import_rules() -> None:
        raw_json = (ai_json_area.value or "").strip()
        if not raw_json:
            _soft_notify("Paste a JSON array of rules first.", "warning")
            return

        _, duplicate_patterns, _, err_msg = inspect_ai_category_rules(raw_json, CATEGORY_RULES_FILE)
        if err_msg is not None:
            _soft_notify(err_msg, "negative")
            return

        if duplicate_patterns:
            preview_dups = ", ".join(duplicate_patterns[:5])
            if len(duplicate_patterns) > 5:
                preview_dups += f" (+{len(duplicate_patterns) - 5} more)"

            with ui.dialog() as dlg, ui.card().classes("w-96 rounded-2xl"):
                ui.label("Duplicate Patterns Found").classes("text-lg font-bold text-purple-950")
                ui.label(
                    f"{len(duplicate_patterns)} pattern(s) already exist in your rules ({preview_dups}). "
                    "Do you want to overwrite existing rules or skip duplicates?"
                ).classes("text-xs text-purple-900/80")

                def choose(overwrite: bool) -> None:
                    dlg.close()
                    _finish_import(raw_json, overwrite=overwrite)

                with ui.row().classes("w-full justify-end gap-2 mt-3"):
                    ui.button("No, Skip Duplicates", on_click=lambda: choose(False)).props("flat")
                    ui.button(
                        "Yes, Overwrite",
                        color="primary",
                        on_click=lambda: choose(True),
                    ).props("text-color=white")
            dlg.open()
            return

        _finish_import(raw_json, overwrite=False)

    extract_btn.on_click(handle_extract_merchants)
    copy_prompt_btn.on_click(handle_copy_prompt)
    import_btn.on_click(handle_import_rules)

    def sync_masker_view() -> None:
        latest = load_masking_config(MASKING_CONFIG_FILE)
        names_input.value = ", ".join(latest.get("names_to_hide", []))
        headers_input.value = ", ".join(latest.get("keep_headers", []))

    return sync_masker_view