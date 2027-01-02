"""Page 1: Organize PDFs — upload statements, edit folder rules, and manage inbox/raw."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable

from nicegui import app, events, ui

from core.router import (
    clear_workspace_all,
    delete_workspace_files,
    find_existing_accounts_for_pdf,
    resort_other_folder,
    route_inbox_pdfs,
    save_uploaded_pdf_safe,
)

from core.settings import (
    CACHE_DIR,
    DATA_DIR,
    INBOX_DIR,
    RAW_DIR,
    ROUTING_RULES_FILE,
    ensure_project_dirs,
    get_downloads_dir,
    get_uncached_pdf_stats,
    load_routing_rules,
    save_routing_rules,
    short_path,
    unique_target_path,
    zip_sorted_raw_folders,
)

MAX_RECOMMENDED_BYTES = 5 * 1024 * 1024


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


def build_organize_page(
    on_navigate_sheet: Callable[[], None] | None = None,
) -> Callable[[], None]:
    """Render Page 1 (Organize PDFs) with left controls/rules and right logs/explorer."""
    ensure_project_dirs()
    routing_rules = load_routing_rules()
    selected_paths: set[str] = set()

    with ui.element("div").classes("w-full grid grid-cols-1 lg:grid-cols-12 gap-5 items-start"):
        # --- LEFT COLUMN: Guide, Upload, Run, and Routing Rules Table ---
        with ui.column().classes("lg:col-span-5 w-full min-w-0 gap-4"):
            with ui.expansion("How Folder Sorting Works", value=True, icon="help_outline").classes(
                "w-full bg-purple-50/90 border border-purple-200/80 rounded-2xl shadow-xs"
            ):
    
                ui.markdown(
                    "1. Drop one or more PDF statements into **Drop PDF Statements** below (or click **+**).\n"
                    "2. MOGU immediately peeks at each file's name and **page 1** locally and auto-sorts it — watch **Workspace Folders** on the right light up!\n"
                    "3. Matched PDFs move to `<Institution>_<Currency>_<AccountType>/`; unmatched files land in `Other/` (add a rule below and click **Re-sort files in 'Other'** anytime).\n"
                    "4. When ready, click **Next: Make MOGU Sheet**."
                ).classes("text-xs text-purple-950")    

            with ui.card().classes("w-full rounded-2xl bg-white/90 border border-purple-100 shadow-sm"):
                ui.label("Drop PDF Statements").classes("text-base font-semibold text-purple-950")
                ui.label(
                    "Keep each batch under 5 MB total (about ten 5-page PDFs) for snappy runs."
                ).classes("text-xs text-purple-900/75 mb-1")

                batch_notice_box = ui.card().classes(
                    "w-full bg-orange-50 border border-orange-300 rounded-xl p-3 mb-2 hidden"
                )
                with batch_notice_box:
                    batch_notice = ui.label("").classes("text-xs font-semibold text-orange-800")

                async def handle_multi_upload(e: events.MultiUploadEventArguments) -> None:
                    INBOX_DIR.mkdir(parents=True, exist_ok=True)
                    uploaded_items: list[tuple[str, bytes]] = []
                    try:
                        if hasattr(e, "files") and e.files is not None:
                            for f in e.files:
                                data = f.read()
                                raw_bytes = await data if asyncio.iscoroutine(data) else data
                                uploaded_items.append((f.name, raw_bytes))
                        elif hasattr(e, "contents") and e.contents is not None:
                            names = getattr(e, "names", []) or []
                            for idx, content in enumerate(e.contents):
                                fname = names[idx] if idx < len(names) else f"statement_{idx + 1}.pdf"
                                raw = content.read() if hasattr(content, "read") else content
                                raw_bytes = await raw if asyncio.iscoroutine(raw) else raw
                                uploaded_items.append((fname, raw_bytes))
                        else:
                            raise RuntimeError("Unsupported multi-upload payload.")

                        saved_msgs: list[str] = []
                        uploader.reset()

                        fresh_items: list[tuple[str, bytes]] = []
                        dup_items: list[tuple[str, bytes, list[str]]] = []
                        for raw_name, raw_bytes in uploaded_items:
                            safe_name = Path(raw_name).name or "statement.pdf"
                            locs: list[str] = []
                            if (INBOX_DIR / safe_name).is_file():
                                locs.append("inbox")
                            locs.extend(find_existing_accounts_for_pdf(RAW_DIR, safe_name))
                            if locs:
                                dup_items.append((raw_name, raw_bytes, locs))
                            else:
                                fresh_items.append((raw_name, raw_bytes))

                        async def _process_upload_batch(
                            items_to_save: list[tuple[str, bytes]],
                            force_overwrite: bool,
                            skipped_names: list[str] | None = None,
                        ) -> None:
                            if skipped_names:
                                log.push(
                                    f"[SKIP] Kept existing file(s): {', '.join(skipped_names)}"
                                )

                            if not items_to_save:
                                refresh_workspace()
                                _soft_notify("Kept existing file(s) without overwriting.", "info")
                                return

                            for r_name, r_bytes in items_to_save:
                                saved_path, _ = save_uploaded_pdf_safe(INBOX_DIR, r_name, r_bytes)
                                saved_msgs.append(saved_path.name)

                            log.push(f"[UPLOAD] Added {len(saved_msgs)} file(s): {', '.join(saved_msgs)}")

                            latest_rules = load_routing_rules()
                            events_out = await asyncio.to_thread(
                                route_inbox_pdfs,
                                inbox_dir=INBOX_DIR,
                                raw_dir=RAW_DIR,
                                rules=latest_rules,
                                skip_existing=not force_overwrite,
                                cache_dir=CACHE_DIR,
                            )

                            touched_accounts: set[str] = set()
                            other_hits = 0
                            for evt in events_out:
                                acc = evt.get("account")
                                if acc:
                                    touched_accounts.add(acc)
                                if evt.get("status") == "other":
                                    other_hits += 1
                                    log.push(
                                        f"[MYSTERY FILE] Spotted mystery file -> {evt.get('message')} "
                                        "(add keywords & click Re-sort, or go straight to Make MOGU Sheet)"
                                    )
                                else:
                                    log.push(evt.get("message", str(evt)))

                            refresh_workspace(
                                expanded_accounts=touched_accounts,
                                flash_accounts=touched_accounts,
                            )
                            workspace_card.classes(remove="mogu-soft-flash")
                            workspace_card.classes(add="mogu-soft-flash")
                            ui.timer(
                                3.2,
                                lambda: workspace_card.classes(remove="mogu-soft-flash"),
                                once=True,
                            )

                            if other_hits > 0:
                                _soft_notify(
                                    f"Sorted {len(saved_msgs)} PDF(s) — {other_hits} landed in Other/ on the right!",
                                    "info",
                                )
                            else:
                                _soft_notify(
                                    f"Uploaded & auto-sorted {len(saved_msgs)} PDF(s) — see Workspace Folders on the right!",
                                    "positive",
                                )

                        if not dup_items:
                            await _process_upload_batch(fresh_items, force_overwrite=True)
                        else:
                            dup_lines = [
                                f"• {Path(n).name} (exists in {', '.join(locs)})"
                                for n, _, locs in dup_items
                            ]
                            dup_names = [Path(n).name for n, _, _ in dup_items]

                            with ui.dialog().props("persistent") as dlg, ui.card().classes("w-[28rem] max-w-full rounded-2xl"):
                                ui.label("Duplicate Filename Detected").classes("text-lg font-bold text-purple-950")
                                ui.label(
                                    "A file with the same name already exists. Do you want to overwrite it?"
                                ).classes("text-xs text-purple-900/80")
                                ui.markdown("\n".join(dup_lines)).classes("text-xs text-purple-950 bg-purple-50/70 p-2 rounded-lg w-full")

                                async def on_keep_existing() -> None:
                                    dlg.close()
                                    await _process_upload_batch(
                                        fresh_items,
                                        force_overwrite=False,
                                        skipped_names=dup_names,
                                    )

                                async def on_overwrite() -> None:
                                    dlg.close()
                                    await _process_upload_batch(
                                        uploaded_items,
                                        force_overwrite=True,
                                    )

                                with ui.row().classes("w-full justify-end gap-2 mt-3"):
                                    ui.button("No, Keep Existing", on_click=on_keep_existing).props("flat")
                                    ui.button(
                                        "Yes, Overwrite",
                                        color="primary",
                                        on_click=on_overwrite,
                                    ).props("text-color=white")
                            dlg.open()

                    except Exception as err:
                        log.push(f"[ERROR] Upload failed: {err}")
                        _soft_notify(f"Upload error: {err}", "negative")

                uploader = (
                    ui.upload(
                        label="Drag & drop multiple PDFs here or click +",
                        multiple=True,
                        auto_upload=True,
                        on_multi_upload=handle_multi_upload,
                    )
                    .props("accept=.pdf,.PDF,application/pdf outlined color=primary")
                    .classes("w-full mb-2")
                )
                uploader.on(
                    "rejected",
                    lambda _: _soft_notify("Please upload .pdf files only.", "warning"),
                )

                skip_existing_cb = ui.checkbox("Skip files already sorted", value=False).props("color=primary")

                with ui.row().classes("gap-2 mt-2 flex-wrap"):
                    resort_btn = (
                        ui.button("Re-sort files in 'Other'", icon="autorenew", color="primary")
                        .props("text-color=white")
                        .classes("rounded-lg")
                    )
                    if on_navigate_sheet is not None:
                        ui.button(
                            "Next: Make MOGU Sheet",
                            icon="arrow_forward",
                            on_click=on_navigate_sheet,
                        ).props("outline color=primary").classes("rounded-lg")

            # Routing Rules Editor Card
            with ui.card().classes("w-full rounded-2xl bg-white/90 border border-purple-100 shadow-sm"):
                with ui.row().classes("w-full justify-between items-center"):
                    ui.label("Folder Sorting Rules").classes("text-base font-semibold text-purple-950")
                    ui.button(
                        "Add Rule",
                        icon="add",
                        color="primary",
                        on_click=lambda: open_routing_dialog(None),
                    ).props("dense text-color=white").classes("rounded-lg")

                ui.label(
                    "All keywords must appear on page 1 or in the filename. Separate keywords with English commas (,)."
                ).classes("text-[11px] text-purple-900/70 mb-2")

                routing_table = ui.table(
                    columns=[
                        {"name": "institution", "label": "Institution", "field": "institution", "align": "left"},
                        {"name": "currency", "label": "Currency", "field": "currency", "align": "left"},
                        {"name": "type", "label": "Type", "field": "type", "align": "left"},
                        {"name": "keywords", "label": "Keywords", "field": "keywords", "align": "left"},
                        {"name": "actions", "label": "", "field": "actions", "align": "right"},
                    ],
                    rows=routing_rules,
                    row_key="id",
                ).props("dense flat").classes("w-full")

                routing_table.add_slot(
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

                def open_routing_dialog(existing: dict | None = None) -> None:
                    is_edit = existing is not None
                    with ui.dialog() as dlg, ui.card().classes("w-96 rounded-2xl"):
                        ui.label("Edit Folder Rule" if is_edit else "New Folder Rule").classes(
                            "text-lg font-bold text-purple-950"
                        )
                        in_inst = ui.input(
                            "Institution",
                            value=existing["institution"] if is_edit else "",
                            placeholder="e.g. BankA",
                        ).classes("w-full")
                        in_cur = ui.input(
                            "Currency",
                            value=existing["currency"] if is_edit else "USD",
                        ).classes("w-full")
                        in_type = ui.input(
                            "Account Type",
                            value=existing["type"] if is_edit else "Checking",
                        ).classes("w-full")
                        in_kw = ui.input(
                            "Keywords (English commas)",
                            value=existing["keywords"] if is_edit else "",
                            placeholder="e.g. bank a, checking",
                        ).classes("w-full")
                        ui.label("Tip: Use English commas (,) — not Chinese commas (，).").classes(
                            "text-[11px] text-purple-900/65 -mt-1"
                        )

                        def _commit_save(
                            clean_inst: str,
                            clean_cur: str,
                            clean_type: str,
                            clean_kw: str,
                            overwrite_target: dict | None = None,
                        ) -> None:
                            if overwrite_target is not None:
                                overwrite_target.update(
                                    institution=clean_inst,
                                    currency=clean_cur,
                                    type=clean_type,
                                    keywords=clean_kw,
                                )
                                if is_edit and existing is not overwrite_target:
                                    routing_rules[:] = [
                                        r for r in routing_rules if r is not existing
                                    ]
                            elif is_edit:
                                existing.update(
                                    institution=clean_inst,
                                    currency=clean_cur,
                                    type=clean_type,
                                    keywords=clean_kw,
                                )
                            else:
                                routing_rules.append(
                                    {
                                        "id": _next_id(routing_rules),
                                        "institution": clean_inst,
                                        "currency": clean_cur,
                                        "type": clean_type,
                                        "keywords": clean_kw,
                                    }
                                )
                            save_routing_rules(routing_rules)
                            routing_table.rows = [dict(r) for r in routing_rules]
                            routing_table.update()
                            dlg.close()
                            _soft_notify(
                                "Existing folder rule overwritten."
                                if overwrite_target is not None
                                else "Folder rule saved.",
                                "positive",
                            )

                        def save() -> None:
                            clean_inst = in_inst.value.strip()
                            clean_cur = in_cur.value.strip() or "USD"
                            clean_type = in_type.value.strip() or "Checking"
                            clean_kw = in_kw.value.strip().replace("，", ",")
                            if not clean_inst or not clean_kw:
                                _soft_notify("Institution and keywords are required.", "warning")
                                return

                            dup_target = next(
                                (
                                    r
                                    for r in routing_rules
                                    if (not is_edit or r is not existing)
                                    and str(r.get("institution", "")).strip().lower() == clean_inst.lower()
                                    and str(r.get("currency") or "USD").strip().lower() == clean_cur.lower()
                                    and str(r.get("type") or "Checking").strip().lower() == clean_type.lower()
                                ),
                                None,
                            )
                            if dup_target is not None:
                                with ui.dialog().props("persistent") as dup_dlg, ui.card().classes("w-96 rounded-2xl"):
                                    ui.label("Duplicate Folder Rule").classes(
                                        "text-lg font-bold text-purple-950"
                                    )
                                    ui.label(
                                        f"A rule for '{dup_target.get('institution')}_{dup_target.get('currency')}_{dup_target.get('type')}' "
                                        f"already exists (keywords: {dup_target.get('keywords')}). "
                                        "Do you want to overwrite it?"
                                    ).classes("text-xs text-purple-900/80")

                                    def choose_overwrite() -> None:
                                        dup_dlg.close()
                                        _commit_save(
                                            clean_inst,
                                            clean_cur,
                                            clean_type,
                                            clean_kw,
                                            overwrite_target=dup_target,
                                        )

                                    def choose_keep_both() -> None:
                                        dup_dlg.close()
                                        _commit_save(
                                            clean_inst,
                                            clean_cur,
                                            clean_type,
                                            clean_kw,
                                            overwrite_target=None,
                                        )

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

                            _commit_save(clean_inst, clean_cur, clean_type, clean_kw, overwrite_target=None)

                        with ui.row().classes("w-full justify-end gap-2 mt-3"):
                            ui.button("Cancel", on_click=dlg.close).props("flat")
                            ui.button("Save", color="primary", on_click=save).props("text-color=white")
                    dlg.open()

                def delete_routing(e) -> None:
                    row_id = e.args.get("id")
                    routing_rules[:] = [r for r in routing_rules if r.get("id") != row_id]
                    save_routing_rules(routing_rules)
                    routing_table.rows = [dict(r) for r in routing_rules]
                    routing_table.update()
                    _soft_notify("Folder rule removed.", "info")

                routing_table.on(
                    "edit_row",
                    lambda e: open_routing_dialog(next(r for r in routing_rules if r["id"] == e.args["id"])),
                )
                routing_table.on("delete_row", delete_routing)

        # --- RIGHT COLUMN: Scrollable Log & Collapsible Inbox/Raw Explorer ---
        with ui.column().classes("lg:col-span-7 w-full min-w-0 gap-4"):
            with ui.card().classes(
                "w-full rounded-2xl bg-white/90 border border-purple-100 shadow-sm"
            ) as workspace_card:
                ui.label("Sorting Log & Mystery File Alerts").classes(
                    "text-base font-semibold text-purple-950"
                )
                log = ui.log(max_lines=150).classes(
                    "mogu-dark-log w-full min-w-0 h-52 overflow-auto "
                    "bg-purple-950 text-purple-200 font-mono text-xs leading-relaxed p-3 rounded-xl "
                    "[&>div]:whitespace-pre [&>div]:w-max [&>div]:min-w-full"
                )
            with ui.card().classes("w-full rounded-2xl bg-white/90 border border-purple-100 shadow-sm"):
                with ui.row().classes("w-full justify-between items-center mb-1 flex-wrap gap-2"):
                    ui.label("Workspace Folders (inbox/ & raw/)").classes(
                        "text-base font-semibold text-purple-950"
                    )
                    with ui.row().classes("gap-2 flex-wrap"):
                        download_zip_btn = (
                            ui.button("Download Sorted Folders (.zip)", icon="folder_zip", color="primary")
                            .props("dense text-color=white")
                            .classes("rounded-lg")
                        )
                        delete_sel_btn = (
                            ui.button("Delete Selected (0)", icon="delete_sweep", color="negative")
                            .props("outline dense")
                            .classes("rounded-lg")
                        )
                        clear_all_btn = (
                            ui.button("Clear All", icon="delete_sweep", color="negative")
                            .props("outline dense")
                            .classes("rounded-lg")
                        )                        
                        ui.button("Refresh", icon="refresh", on_click=lambda: refresh_workspace()).props(
                            "flat dense color=primary"
                        )

                workspace_container = ui.column().classes("w-full gap-2")

    def _toggle_file(path_str: str, checked: bool) -> None:
        if checked:
            selected_paths.add(path_str)
        else:
            selected_paths.discard(path_str)
        delete_sel_btn.text = f"Delete Selected ({len(selected_paths)})"

    def _execute_delete(targets: list[Path]) -> None:
        del_logs = delete_workspace_files(
            file_paths=targets,
            inbox_dir=INBOX_DIR,
            raw_dir=RAW_DIR,
            cache_dir=CACHE_DIR,
        )
        for msg in del_logs:
            log.push(msg)
        selected_paths.clear()
        delete_sel_btn.text = "Delete Selected (0)"
        refresh_workspace()
        _soft_notify(f"Removed {len(targets)} selected item(s).", "positive")

    def _delete_selected_files() -> None:
        if not selected_paths:
            _soft_notify("Select at least one PDF or folder checkbox first.", "info")
            return
        targets = [Path(p) for p in sorted(selected_paths)]
        has_folder = any(t.is_dir() for t in targets)
        if not has_folder:
            _execute_delete(targets)
            return

        folder_names = ", ".join(t.name for t in targets if t.is_dir())
        with ui.dialog() as dlg, ui.card().classes("w-96 rounded-2xl"):
            ui.label("Delete Selected Folders & Files?").classes("text-lg font-bold text-purple-950")
            ui.label(
                f"This will permanently remove folder(s) ({folder_names}) and any selected PDFs, "
                "along with their cached tables."
            ).classes("text-xs text-purple-900/80")

            def confirm() -> None:
                dlg.close()
                _execute_delete(targets)

            with ui.row().classes("w-full justify-end gap-2 mt-3"):
                ui.button("Cancel", on_click=dlg.close).props("flat")
                ui.button("Delete", color="negative", on_click=confirm).props("text-color=white")
        dlg.open()

    def _confirm_clear_all() -> None:
        has_inbox = INBOX_DIR.exists() and any(INBOX_DIR.iterdir())
        has_raw = RAW_DIR.exists() and any(RAW_DIR.iterdir())
        if not has_inbox and not has_raw:
            _soft_notify("Workspace folders are already empty.", "info")
            return

        with ui.dialog() as dlg, ui.card().classes("w-96 rounded-2xl"):
            ui.label("Clear All Inbox & Sorted Folders?").classes("text-lg font-bold text-purple-950")
            ui.label(
                "This removes all PDFs in data/inbox/, all sorted folders in data/raw/, "
                "and cached tables in data/cache/. Your rules will not be affected."
            ).classes("text-xs text-purple-900/80")

            def do_clear() -> None:
                removed = clear_workspace_all(INBOX_DIR, RAW_DIR, CACHE_DIR)
                dlg.close()
                selected_paths.clear()
                delete_sel_btn.text = "Delete Selected (0)"
                log.push(f"[CLEAR] Emptied inbox/, raw/, and cache/ ({removed} item(s) removed).")
                refresh_workspace()
                _soft_notify("Cleared all workspace folders.", "positive")

            with ui.row().classes("w-full justify-end gap-2 mt-3"):
                ui.button("Cancel", on_click=dlg.close).props("flat")
                ui.button("Clear All", color="negative", on_click=do_clear).props("text-color=white")
        dlg.open()

    def _download_sorted_folders() -> None:
        if getattr(app.native, "main_window", None) is not None:
            downloads_dir = get_downloads_dir()
            dest_zip = unique_target_path(downloads_dir, "mogu_sorted_pdfs.zip")
            count = zip_sorted_raw_folders(RAW_DIR, dest_zip)
            if count == 0:
                if dest_zip.exists():
                    dest_zip.unlink()
                _soft_notify("No sorted PDFs in data/raw/ yet.", "warning")
                return
            _soft_notify(f"Saved {count} sorted PDF(s) to Downloads: {dest_zip.name}", "positive")
        else:
            dest_zip = DATA_DIR / "mogu_sorted_pdfs.zip"
            count = zip_sorted_raw_folders(RAW_DIR, dest_zip)
            if count == 0:
                _soft_notify("No sorted PDFs in data/raw/ yet.", "warning")
                return
            ui.download(str(dest_zip), filename="mogu_sorted_pdfs.zip")
            _soft_notify(f"Downloading {count} sorted PDF(s) as ZIP!", "positive")

    delete_sel_btn.on_click(_delete_selected_files)
    clear_all_btn.on_click(_confirm_clear_all)
    download_zip_btn.on_click(_download_sorted_folders)

    def refresh_workspace(
        expanded_accounts: set[str] | None = None,
        flash_accounts: set[str] | None = None,
    ) -> None:
        exp_set = expanded_accounts or set()
        flash_set = flash_accounts or set()
        INBOX_DIR.mkdir(parents=True, exist_ok=True)
        RAW_DIR.mkdir(parents=True, exist_ok=True)
        selected_paths.clear()
        delete_sel_btn.text = "Delete Selected (0)"

        inbox_pdfs = sorted(p for p in INBOX_DIR.iterdir() if p.is_file() and p.suffix.lower() == ".pdf")
        uncached_count, uncached_bytes = get_uncached_pdf_stats(INBOX_DIR, RAW_DIR, CACHE_DIR)

        if uncached_bytes > MAX_RECOMMENDED_BYTES:
            mb = uncached_bytes / (1024 * 1024)
            batch_notice.text = (
                f"Whoa, that's {mb:.1f} MB of fresh PDFs waiting ({uncached_count} file(s), over our 5 MB sweet spot)! "
                "Folder sorting here will still zip right through, but Make MOGU Sheet will need extra time "
                "to wash and read all those pages — are you sure?"
            )
            batch_notice_box.classes(remove="hidden")
        else:
            batch_notice_box.classes(add="hidden")

        workspace_container.clear()
        with workspace_container:
            with ui.expansion(
                f"data/inbox/ ({len(inbox_pdfs)} PDF)",
                value=len(inbox_pdfs) > 0,
                icon="inbox",
            ).classes("w-full rounded-xl border border-purple-100 bg-purple-50/40"):
                if not inbox_pdfs:
                    ui.label("Inbox is empty.").classes("text-xs text-purple-900/60")
                else:
                    for pdf in inbox_pdfs:
                        p_str = str(pdf)
                        ui.checkbox(
                            pdf.name,
                            on_change=lambda e, s=p_str: _toggle_file(s, bool(e.value)),
                        ).props("dense color=primary").classes("text-xs font-mono text-purple-950")

            account_dirs = sorted(p for p in RAW_DIR.iterdir() if p.is_dir())
            if not account_dirs:
                ui.label("No sorted folders in data/raw/ yet.").classes("text-xs text-purple-900/60 italic")
            else:
                for acc_dir in account_dirs:
                    pdfs = sorted(p for p in acc_dir.iterdir() if p.is_file() and p.suffix.lower() == ".pdf")
                    is_other = acc_dir.name == "Other" and len(pdfs) > 0
                    is_flashed = acc_dir.name in flash_set
                    is_expanded = is_other or (acc_dir.name in exp_set)
                    exp_classes = (
                        "mogu-other-highlight flex-1 min-w-0 rounded-xl border-2 border-orange-400 bg-orange-50/80"
                        if is_other
                        else "flex-1 min-w-0 rounded-xl border border-purple-100 bg-purple-50/40"
                    )
                    if is_flashed:
                        exp_classes += " mogu-soft-flash"
                    title = f"{acc_dir.name} ({len(pdfs)} PDF)" + (" — Needs Rule!" if is_other else "")
                    acc_str = str(acc_dir)
                    with ui.row().classes("w-full items-start gap-2 no-wrap"):
                        ui.checkbox(
                            "",
                            on_change=lambda e, s=acc_str: _toggle_file(s, bool(e.value)),
                        ).props("dense color=primary").classes("mt-2").tooltip(
                            f"Select entire {acc_dir.name}/ folder"
                        )
                        with ui.expansion(title, value=is_expanded, icon="warning" if is_other else "folder").classes(
                            exp_classes
                        ):
                            if not pdfs:
                                ui.label("Empty folder").classes("text-xs text-purple-900/60")
                            else:
                                for pdf in pdfs:
                                    p_str = str(pdf)
                                    ui.checkbox(
                                        pdf.name,
                                        on_change=lambda e, s=p_str: _toggle_file(s, bool(e.value)),
                                    ).props("dense color=primary").classes("text-xs font-mono text-purple-950")


    async def handle_resort_other() -> None:
        resort_btn.disable()
        try:
            latest_rules = load_routing_rules()
            events_out = await asyncio.to_thread(
                resort_other_folder,
                raw_dir=RAW_DIR,
                rules=latest_rules,
                skip_existing=False,
                cache_dir=CACHE_DIR,
            )
            for evt in events_out:
                log.push(evt.get("message", str(evt)))
            refresh_workspace()
            summary = events_out[-1].get("message", "Re-sort complete.") if events_out else "Done."
            _soft_notify(summary, "positive")
        finally:
            resort_btn.enable()

    resort_btn.on_click(handle_resort_other)
    refresh_workspace()

    def sync_view() -> None:
        routing_rules[:] = load_routing_rules()
        routing_table.rows = [dict(r) for r in routing_rules]
        routing_table.update()
        refresh_workspace()

    return sync_view