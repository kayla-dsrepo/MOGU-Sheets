"""Centralized paths, constants, and routing rule persistence for MOGU Sheets."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys
import zipfile

IS_FROZEN = getattr(sys, "frozen", False)
BASE_DIR = (
    Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    if IS_FROZEN
    else Path(__file__).resolve().parent.parent
)


def _resolve_user_data_dir() -> Path:
    """Use project root in source mode, or an OS-standard writable directory when packaged."""
    if not IS_FROZEN:
        return BASE_DIR
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "MOGU Sheets"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "MOGU Sheets"
    return Path.home() / ".local" / "share" / "MOGU Sheets"


USER_DATA_DIR = _resolve_user_data_dir()
_LOCAL_CONFIG_DIR = BASE_DIR / "config" / "local"
CONFIG_DIR = (
    _LOCAL_CONFIG_DIR
    if (not IS_FROZEN and "PYTEST_CURRENT_TEST" not in os.environ and _LOCAL_CONFIG_DIR.is_dir())
    else (USER_DATA_DIR / "config")
)
DATA_DIR = USER_DATA_DIR / "data"
PLUGINS_DIR = BASE_DIR / "plugins"

INBOX_DIR = DATA_DIR / "inbox"
RAW_DIR = DATA_DIR / "raw"
CACHE_DIR = DATA_DIR / "cache"
OUTPUT_DIR = DATA_DIR / "output"

CLEANERS_DIR = PLUGINS_DIR / "cleaners"
MASKERS_DIR = PLUGINS_DIR / "maskers"

ROUTING_RULES_FILE = CONFIG_DIR / "routing_rules.json"
CATEGORY_RULES_FILE = CONFIG_DIR / "category_rules.json"
MASKING_CONFIG_FILE = CONFIG_DIR / "masking_config.json"
USER_OVERRIDES_CSV = CONFIG_DIR / "user_overrides.csv"
CLEANED_CSV = OUTPUT_DIR / "all_transactions_cleaned.csv"

DEFAULT_ROUTING_RULES: list[dict] = [
    {
        "id": 1,
        "institution": "BankA",
        "currency": "USD",
        "type": "Checking",
        "keywords": "bank a, checking",
    },
    {
        "id": 2,
        "institution": "BankB",
        "currency": "EUR",
        "type": "Checking",
        "keywords": "bank b, iban, eur",
    },
    {
        "id": 3,
        "institution": "BankC",
        "currency": "CNY",
        "type": "Debit",
        "keywords": "statement, cny",
    },
]


def ensure_project_dirs() -> None:
    """Create expected writable data/config directories and copy default templates if packaged."""
    folders = [CONFIG_DIR, INBOX_DIR, RAW_DIR, CACHE_DIR, OUTPUT_DIR]
    if not IS_FROZEN:
        folders.extend([CLEANERS_DIR, MASKERS_DIR])
    for folder in folders:
        folder.mkdir(parents=True, exist_ok=True)

    if IS_FROZEN:
        bundled_cfg = BASE_DIR / "config"
        for fname in ("routing_rules.json", "category_rules.json", "masking_config.json"):
            src = bundled_cfg / fname
            dst = CONFIG_DIR / fname
            if src.is_file() and not dst.exists():
                shutil.copy2(src, dst)


def short_path(path: Path, base: Path = USER_DATA_DIR) -> str:
    """Return a path relative to user data or project root when possible for compact logs."""
    resolved = Path(path).resolve()
    for root in (base, BASE_DIR):
        try:
            return str(resolved.relative_to(root.resolve()))
        except ValueError:
            continue
    return Path(path).name


def load_routing_rules(rules_path: Path = ROUTING_RULES_FILE) -> list[dict]:
    """Load folder routing rules from JSON or fall back to built-in defaults."""
    path = Path(rules_path)
    if not path.exists():
        return [dict(item) for item in DEFAULT_ROUTING_RULES]
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, list) else [dict(item) for item in DEFAULT_ROUTING_RULES]
    except Exception:
        return [dict(item) for item in DEFAULT_ROUTING_RULES]


def save_routing_rules(rules: list[dict], rules_path: Path = ROUTING_RULES_FILE) -> None:
    """Persist folder routing rules to JSON."""
    path = Path(rules_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(rules, handle, ensure_ascii=False, indent=2)


def get_downloads_dir() -> Path:
    """Resolve the user's OS Downloads folder, including redirected Windows paths."""
    if os.name == "nt":
        try:
            import winreg

            key_path = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                raw_val, _ = winreg.QueryValueEx(key, "{374DE290-123F-4565-9164-39C4925E467B}")
                expanded = Path(os.path.expandvars(raw_val))
                if expanded.exists():
                    return expanded
        except Exception:
            pass
    fallback = Path.home() / "Downloads"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def unique_target_path(folder: Path, filename: str) -> Path:
    """Return a non-overwriting file path inside folder."""
    candidate = folder / filename
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    idx = 1
    while True:
        alt = folder / f"{stem} ({idx}){suffix}"
        if not alt.exists():
            return alt
        idx += 1


def zip_sorted_raw_folders(raw_dir: Path, dest_zip: Path) -> int:
    """Package all sorted PDFs inside raw_dir/<Account>/ into dest_zip.

    Returns the number of PDF files archived.
    """
    raw_root = Path(raw_dir)
    if not raw_root.exists():
        return 0

    pdf_files = sorted(
        p for p in raw_root.rglob("*") if p.is_file() and p.suffix.lower() == ".pdf"
    )
    if not pdf_files:
        return 0

    dest = Path(dest_zip)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for pdf in pdf_files:
            zf.write(pdf, arcname=str(pdf.relative_to(raw_root)))
    return len(pdf_files)


def get_uncached_pdf_stats(
    inbox_dir: Path | None = None,
    raw_dir: Path | None = None,
    cache_dir: Path | None = None,
) -> tuple[int, int]:
    """Return (uncached_file_count, uncached_total_bytes) across inbox and raw."""
    inbox_root = Path(inbox_dir or INBOX_DIR)
    raw_root = Path(raw_dir or RAW_DIR)
    cache_root = Path(cache_dir or CACHE_DIR)

    cached_stems: set[str] = set()
    if cache_root.exists():
        for jf in cache_root.rglob("*.json"):
            cached_stems.add(jf.stem)

    seen_names: set[str] = set()
    total_count = 0
    total_bytes = 0

    if inbox_root.exists():
        for pdf in sorted(p for p in inbox_root.rglob("*") if p.is_file() and p.suffix.lower() == ".pdf"):
            if pdf.stem not in cached_stems:
                total_count += 1
                total_bytes += pdf.stat().st_size
                seen_names.add(pdf.name)

    if raw_root.exists():
        for acc_dir in sorted(p for p in raw_root.iterdir() if p.is_dir()):
            acc_cache = cache_root / acc_dir.name
            for pdf in sorted(p for p in acc_dir.iterdir() if p.is_file() and p.suffix.lower() == ".pdf"):
                if pdf.name in seen_names:
                    continue
                if not (acc_cache / f"{pdf.stem}.json").exists():
                    total_count += 1
                    total_bytes += pdf.stat().st_size

    return total_count, total_bytes


def clear_cache_dir(cache_dir: Path | None = None) -> int:
    """Delete all cached table JSON files under cache_dir while keeping raw PDFs intact."""
    cache_root = Path(cache_dir or CACHE_DIR)
    if not cache_root.exists():
        return 0
    removed = 0
    for jf in list(cache_root.rglob("*.json")):
        if jf.is_file():
            jf.unlink()
            removed += 1
    return removed