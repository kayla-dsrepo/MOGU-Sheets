"""Desktop application entry point for MOGU Sheets."""

from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
import mimetypes
import multiprocessing
import sys
import os
from pathlib import Path

from nicegui import app, ui

from core.settings import BASE_DIR, ensure_project_dirs
from ui.page_masker import build_masker_page
from ui.page_organize import build_organize_page
from ui.page_rules import build_rules_page

if os.name == "nt":
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("mogu.sheets.desktop")
    except Exception:
        pass


def _resolve_banner_style() -> str:
    """Use custom banner artwork in assets/ if present, else a solid soft-purple color."""
    assets_dir = BASE_DIR / "assets"
    if assets_dir.exists():
        for name in ("banner.png", "banner.jpg", "banner.jpeg", "banner.webp"):
            if (assets_dir / name).exists():
                app.add_static_files("/assets", str(assets_dir))
                return (
                    f"background-image: linear-gradient(rgba(239, 231, 255, 0.55), "
                    f"rgba(239, 231, 255, 0.55)), url('/assets/{name}'); "
                    "background-size: cover; background-position: center;"
                )
    return "background-color: #c9b4fe;"


def _resolve_icon_paths() -> tuple[Path | None, Path | None]:
    """Return (ico_path, favicon_path) if available in assets/."""
    assets_dir = BASE_DIR / "assets"
    ico = assets_dir / "icon.ico"
    png = assets_dir / "icon.png"
    ico_path = ico if ico.is_file() else None
    fav_path = png if png.is_file() else ico_path
    return ico_path, fav_path


async def _apply_windows_taskbar_icon() -> None:
    """Replace the default Python taskbar/titlebar icon with assets/icon.ico on Windows."""
    if os.name != "nt":
        return
    ico_path, _ = _resolve_icon_paths()
    if ico_path is None:
        return

    user32 = ctypes.windll.user32
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = wintypes.HWND
    user32.LoadImageW.argtypes = [
        wintypes.HINSTANCE,
        wintypes.LPCWSTR,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = ctypes.c_ssize_t

    WM_SETICON = 0x0080
    ICON_SMALL = 0
    ICON_BIG = 1
    IMAGE_ICON = 1
    LR_LOADFROMFILE = 0x0010

    for _ in range(25):
        hwnd = user32.FindWindowW(None, "MOGU Sheets")
        if hwnd:
            h_small = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
            h_big = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, 48, 48, LR_LOADFROMFILE)
            if h_small:
                user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, h_small)
            if h_big:
                user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, h_big)
            break
        await asyncio.sleep(0.25)


@ui.page("/")
def main_page() -> None:
    """Build top banner, horizontal navigation bar, and three workflow pages."""
    ensure_project_dirs()
    ui.colors(
        primary="#8772af",
        secondary="#c9b4fe",
        accent="#ba68c8",
        positive="#8772af",
        negative="#ca5c29",
        warning="#8772af",
        info="#ba68c8",
    )
    ui.query("body").classes("text-purple-950")
    ui.add_head_html(
        """
        <style>
        /* #11: Window base background behind tabs & cards -> #fffaf6 */
        html body,
        html body .q-layout,
        html body .q-page-container {
            background: #fffaf6 !important;
            background-color: #fffaf6 !important;
        }

        /* #2: Nav bar & soft lavender fills -> #efe7ff */
        html body .bg-purple-100,
        html body [class*="bg-purple-100/"],
        html body .bg-purple-2 {
            background: #efe7ff !important;
            background-color: #efe7ff !important;
        }
        html body .bg-purple-50,
        html body [class*="bg-purple-50/"] {
            background: rgba(239, 231, 255, 0.52) !important;
            background-color: rgba(239, 231, 255, 0.52) !important;
        }
        html body .border-purple-100,
        html body [class*="border-purple-200"],
        html body .border-purple-300 {
            border-color: #d9ceff !important;
        }

        /* #3: Primary typography -> #50307e */
        html body .text-purple-950,
        html body .text-purple-900,
        html body .text-purple-800,
        html body .text-purple-9,
        html body .text-purple-10 {
            color: #50307e !important;
        }

        /* #4: Upload box, checkboxes, toggles, progress bar & primary buttons -> #8772af */
        html body .bg-purple-4,
        html body .bg-purple-5,
        html body .bg-purple-6,
        html body .bg-purple-7 {
            background: #8772af !important;
            background-color: #8772af !important;
        }
        html body .text-purple-4,
        html body .text-purple-5,
        html body .text-purple-6,
        html body .text-purple-7 {
            color: #8772af !important;
        }

        /* #6: Re-sort, Demo badge, outline buttons -> #8772af */
        html body .bg-orange-6,
        html body .bg-orange-7,
        html body .bg-amber-2,
        html body .bg-amber-7,
        html body .bg-warning {
            background: #8772af !important;
            background-color: #8772af !important;
        }
        html body .text-warning {
            color: #8772af !important;
        }
        html body .text-amber-10 {
            color: #ffffff !important;
        }

        /* #5: Log box background -> #470366 */
        html body .bg-purple-950 {
            background: #470366 !important;
            background-color: #470366 !important;
        }

        /* #10: Toast notification color -> #ba68c8 */
        html body .bg-accent,
        html body .bg-info {
            background: #ba68c8 !important;
            background-color: #ba68c8 !important;
        }

        /* Outline buttons default (Re-sort, Need AI Rules?..., Load Saved CSV, Reset Columns, Copy Prompt) -> #8772af */
        html body .q-btn--outline,
        html body .q-btn--outline.text-primary,
        html body .q-btn--outline.text-warning,
        html body .q-btn--outline .q-btn__content {
            color: #8772af !important;
            background: transparent !important;
        }
        html body .q-btn--outline::before,
        html body .q-btn--outline:before {
            border-color: #8772af !important;
        }

        /* #7, #8, #9: Alert cards (#fff0dd fill) + Delete Selected / Clear Cache / Other highlight (#ca5c29) */
        html body .bg-orange-50,
        html body [class*="bg-orange-50/"] {
            background: #fff0dd !important;
            background-color: #fff0dd !important;
        }
        html body .bg-negative {
            background: #ca5c29 !important;
            background-color: #ca5c29 !important;
        }
        html body .text-orange-800,
        html body .text-orange-700,
        html body .text-orange-600,
        html body .text-negative {
            color: #ca5c29 !important;
        }
        html body .border-orange-300,
        html body .border-orange-400 {
            border-color: #ca5c29 !important;
        }
        html body .q-btn--outline.text-negative,
        html body .q-btn--outline.text-negative .q-btn__content {
            color: #ca5c29 !important;
        }
        html body .q-btn--outline.text-negative::before,
        html body .q-btn--outline.text-negative:before {
            border-color: #ca5c29 !important;
        }
        html body .mogu-other-highlight .q-item,
        html body .mogu-other-highlight .q-icon {
            color: #ca5c29 !important;
            font-weight: 600;
        }

        /* Log box scrollbar */
        .mogu-dark-log {
            color-scheme: light;
        }
        .mogu-dark-log::-webkit-scrollbar {
            width: 11px !important;
            height: 11px !important;
        }
        .mogu-dark-log::-webkit-scrollbar-track {
            background: #470366 !important;
            border-radius: 8px;
        }
        .mogu-dark-log::-webkit-scrollbar-thumb {
            background-color: #efe7ff !important;
            border-radius: 8px;
            border: 2px solid #470366;
        }
        .mogu-dark-log::-webkit-scrollbar-thumb:hover {
            background-color: #ffffff !important;
        }
        .mogu-dark-log::-webkit-scrollbar-corner {
            background: #470366 !important;
        }
        /* Soft highlight pulse for newly sorted workspace folders */
        @keyframes moguSoftGlow {
            0% { box-shadow: 0 0 0 0 rgba(186, 104, 200, 0.55); background-color: #efe7ff; }
            60% { box-shadow: 0 0 0 10px rgba(186, 104, 200, 0); background-color: #f7f2ff; }
            100% { box-shadow: 0 0 0 0 rgba(186, 104, 200, 0); }
        }
        .mogu-soft-flash {
            animation: moguSoftGlow 1.5s ease-out 2;
        }
        </style>
        """
    )

    banner_style = _resolve_banner_style()

    panels = None
    refresh_organize_fn = None
    refresh_sheet_fn = None
    refresh_masker_fn = None

    def switch_panel(target: str) -> None:
        if nav_tabs.value != target:
            nav_tabs.set_value(target)
        if panels is not None and panels.value != target:
            panels.set_value(target)
        if target == "organize" and refresh_organize_fn is not None:
            refresh_organize_fn()
        elif target == "sheet":
            sheet_updated_badge.classes(add="hidden")
            if refresh_sheet_fn is not None:
                refresh_sheet_fn()
        elif target == "masker" and refresh_masker_fn is not None:
            refresh_masker_fn()

    with ui.header().style("background: transparent;").classes(
        "flex-col items-stretch p-0 gap-0 bg-transparent text-purple-950 shadow-sm"
    ):
        # Banner slot: place assets/banner.png (or .jpg/.webp) to replace the solid background color.
        with ui.row().style(banner_style).classes("w-full items-center px-6 py-4 m-0"):
            with ui.row().classes("items-center gap-3"):
                _, brand_icon = _resolve_icon_paths()
                if brand_icon is not None:
                    ui.image(brand_icon).props("fit=contain no-spinner").classes(
                        "w-10 h-10 rounded-xl shrink-0 overflow-hidden"
                    ).style("border: 2px solid #efe7ff;")
                else:
                    ui.icon("lock", size="md").classes("text-purple-900")                
                with ui.column().classes("gap-0"):
                    ui.label("MOGU Sheets").classes("text-xl font-bold tracking-tight leading-tight")
                    ui.label("Mask, Organize, Group & Unify — Local & Private").classes(
                        "text-xs text-purple-900/80"
                    )

        # Horizontal navigation bar directly below the banner
        with ui.row().classes("w-full bg-purple-100/95 border-t border-b border-purple-200 px-4 m-0"):
            with ui.tabs(on_change=lambda e: switch_panel(e.value)).props(
                "align=left active-color=purple-9 indicator-color=primary dense"
            ).classes("text-purple-900") as nav_tabs:
                ui.tab("organize", label="1. Organize PDFs", icon="folder_copy")
                with ui.tab("sheet", label="2. Make MOGU Sheet", icon="auto_fix_high"):
                    sheet_updated_badge = ui.badge("Updated", color="primary").props("floating").classes("hidden")
                ui.tab("masker", label="3. Mask Files", icon="shield")

    def on_rules_updated() -> None:
        sheet_updated_badge.classes(remove="hidden")
        if refresh_sheet_fn is not None:
            refresh_sheet_fn()

    with ui.tab_panels(nav_tabs, value="organize").classes(
        "w-full max-w-[1440px] mx-auto p-5 bg-transparent"
    ) as panels:
        with ui.tab_panel("organize").classes("p-0"):
            refresh_organize_fn = build_organize_page(
                on_navigate_sheet=lambda: switch_panel("sheet"),
            )
        with ui.tab_panel("sheet").classes("p-0"):
            refresh_sheet_fn = build_rules_page(
                on_navigate_masker=lambda: switch_panel("masker"),
            )
        with ui.tab_panel("masker").classes("p-0"):
            refresh_masker_fn = build_masker_page(
                on_rules_imported=on_rules_updated,
                on_navigate_sheet=lambda: switch_panel("sheet"),
            )

    # Reserved floating slot for future interactive MOGU mascot widget
    with ui.row().classes("fixed bottom-4 right-4 z-40 items-center gap-2") as mascot_slot:
        pass


if __name__ == "__main__":
    multiprocessing.freeze_support()
    if "--extract-worker" in sys.argv:
        from core.extractor import run_cli

        worker_args = [arg for arg in sys.argv[1:] if arg != "--extract-worker"]
        run_cli(worker_args)
        raise SystemExit(0)

    mimetypes.add_type("application/javascript", ".js")
    mimetypes.add_type("text/css", ".css")

    use_native = True
    _, favicon_path = _resolve_icon_paths()
    app.on_startup(_apply_windows_taskbar_icon)
    ui.run(
        native=use_native,
        title="MOGU Sheets",
        favicon=None if (use_native and os.name == "nt") else (str(favicon_path) if favicon_path else None),
        reload=False,
        reconnect_timeout=30.0,
    )