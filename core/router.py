"""Route statement PDFs from an inbox folder into account directories."""

from __future__ import annotations

from pathlib import Path
import shutil

import pypdf


def save_uploaded_pdf_safe(inbox_dir: Path, filename: str, data: bytes) -> tuple[Path, bool]:
    """Save an uploaded PDF into inbox_dir, overwriting same-name files.

    Returns (saved_path, was_overwritten).
    """
    inbox_path = Path(inbox_dir)
    inbox_path.mkdir(parents=True, exist_ok=True)
    safe_name = Path(filename).name or "statement.pdf"
    target = inbox_path / safe_name
    was_overwritten = target.exists()
    target.write_bytes(data)
    return target, was_overwritten

def find_existing_accounts_for_pdf(raw_dir: Path, filename: str) -> list[str]:
    """Return sorted account folder names in raw_dir that already contain filename."""
    raw_root = Path(raw_dir)
    if not raw_root.exists():
        return []
    safe_name = Path(filename).name
    matches: list[str] = []
    for acc_dir in sorted(p for p in raw_root.iterdir() if p.is_dir()):
        if (acc_dir / safe_name).is_file():
            matches.append(acc_dir.name)
    return matches


def extract_first_page_text(pdf_path: Path) -> str:
    """Read text from the first page of a PDF locally for routing checks."""
    try:
        reader = pypdf.PdfReader(str(pdf_path))
        if not reader.pages:
            return ""
        return reader.pages[0].extract_text() or ""
    except Exception:
        return ""


def match_routing_rule(pdf_path: Path, rules: list[dict]) -> str:
    """Return '<Institution>_<Currency>_<Type>' if all keywords match, else 'Other'."""
    haystack = f"{pdf_path.name}\n{extract_first_page_text(pdf_path)}".lower()
    for rule in rules:
        raw_kw = str(rule.get("keywords", "")).replace("，", ",")
        keywords = [k.strip().lower() for k in raw_kw.split(",") if k.strip()]
        if keywords and all(kw in haystack for kw in keywords):
            inst = str(rule.get("institution", "")).strip()
            cur = str(rule.get("currency", "")).strip()
            acc_type = str(rule.get("type", "")).strip()
            if inst and cur and acc_type:
                return f"{inst}_{cur}_{acc_type}"
    return "Other"


def route_inbox_pdfs(
    inbox_dir: Path,
    raw_dir: Path,
    rules: list[dict],
    skip_existing: bool = True,
    cache_dir: Path | None = None,
) -> list[dict]:
    """Scan inbox recursively, move matched PDFs into raw/<Account>/, and log results."""
    inbox_path = Path(inbox_dir)
    raw_path = Path(raw_dir)
    raw_path.mkdir(parents=True, exist_ok=True)
    events: list[dict] = []

    if not inbox_path.exists():
        return [{"status": "warn", "message": f"[WARN] Inbox folder not found: {inbox_path}"}]

    pdf_files = sorted(p for p in inbox_path.rglob("*") if p.is_file() and p.suffix.lower() == ".pdf")
    if not pdf_files:
        return [{"status": "info", "message": "[INFO] No PDF files waiting in Inbox."}]

    for pdf_path in pdf_files:
        account = match_routing_rule(pdf_path, rules)
        dest_folder = raw_path / account
        dest_folder.mkdir(parents=True, exist_ok=True)
        dest_file = dest_folder / pdf_path.name

        if skip_existing and dest_file.exists():
            events.append({
                "status": "skip",
                "message": f"[SKIP] {pdf_path.name} already exists in {account}/",
                "account": account,
                "file": dest_file,
            })
            continue
        
        overwrote = dest_file.exists()
        shutil.move(str(pdf_path), str(dest_file))
        tag = "OTHER" if account == "Other" else "SORT"
        suffix = " (already imported before, overwrote existing)" if overwrote else ""
        events.append({
            "status": tag.lower(),
            "message": f"[{tag}] {pdf_path.name} -> {account}/{suffix}",
            "account": account,
            "file": dest_file,
        })
        if overwrote and cache_dir is not None:
            stale_cache = Path(cache_dir) / account / f"{pdf_path.stem}.json"
            if stale_cache.exists():
                stale_cache.unlink()
                events.append({
                    "status": "info",
                    "message": f"[CACHE] Cleared stale cache {account}/{stale_cache.name}",
                })
    return events


def resort_other_folder(
    raw_dir: Path,
    rules: list[dict],
    skip_existing: bool = False,
    cache_dir: Path | None = None,
) -> list[dict]:
    """Re-evaluate PDFs in raw_dir/Other against updated rules and sync cache/Other/."""
    raw_path = Path(raw_dir)
    other_dir = raw_path / "Other"
    if not other_dir.exists():
        return [{"status": "info", "message": "[INFO] Other/ folder does not exist yet."}]

    other_pdfs = sorted(p for p in other_dir.iterdir() if p.is_file() and p.suffix.lower() == ".pdf")
    if not other_pdfs:
        return [{"status": "info", "message": "[INFO] No PDF files waiting in Other/."}]

    events: list[dict] = []
    moved_count = 0

    for pdf_path in other_pdfs:
        account = match_routing_rule(pdf_path, rules)
        if account == "Other":
            events.append({
                "status": "other",
                "message": f"[OTHER] {pdf_path.name} still does not match any rule.",
                "account": "Other",
                "file": pdf_path,
            })
            continue

        dest_folder = raw_path / account
        dest_folder.mkdir(parents=True, exist_ok=True)
        dest_file = dest_folder / pdf_path.name

        if skip_existing and dest_file.exists():
            events.append({
                "status": "skip",
                "message": f"[SKIP] {pdf_path.name} already exists in {account}/",
                "account": account,
                "file": dest_file,
            })
            continue

        shutil.move(str(pdf_path), str(dest_file))
        moved_count += 1
        events.append({
            "status": "sort",
            "message": f"[SORT] Moved {pdf_path.name} from Other/ -> {account}/",
            "account": account,
            "file": dest_file,
        })

        # Keep cache/ aligned with raw/ so stale Other/<stem>.json cannot cause duplicate rows.
        if cache_dir is not None:
            cache_path = Path(cache_dir)
            old_cache = cache_path / "Other" / f"{pdf_path.stem}.json"
            if old_cache.exists():
                target_cache_dir = cache_path / account
                target_cache_dir.mkdir(parents=True, exist_ok=True)
                target_cache = target_cache_dir / old_cache.name
                if not target_cache.exists():
                    shutil.move(str(old_cache), str(target_cache))
                    events.append({
                        "status": "info",
                        "message": f"[CACHE] Moved cached tables Other/{old_cache.name} -> {account}/",
                    })
                else:
                    old_cache.unlink()
                    events.append({
                        "status": "info",
                        "message": f"[CACHE] Removed stale cache Other/{old_cache.name}",
                    })

    events.append({
        "status": "done",
        "message": f"Re-sorted {moved_count} / {len(other_pdfs)} file(s) out of Other/.",
    })
    return events


def delete_workspace_files(
    file_paths: list[Path],
    inbox_dir: Path,
    raw_dir: Path,
    cache_dir: Path | None = None,
) -> list[str]:
    """Safely delete selected PDFs or account folders inside inbox_dir/raw_dir and sync cache."""
    inbox_root = Path(inbox_dir).resolve()
    raw_root = Path(raw_dir).resolve()
    cache_root = Path(cache_dir).resolve() if cache_dir is not None else None
    logs: list[str] = []

    for candidate in file_paths:
        target = Path(candidate).resolve()
        if not target.exists():
            continue

        if target.is_dir():
            if target.parent == raw_root:
                folder_name = target.name
                shutil.rmtree(target)
                logs.append(f"[DELETE] Removed folder raw/{folder_name}/")
                if cache_root is not None:
                    acc_cache = cache_root / folder_name
                    if acc_cache.is_dir():
                        shutil.rmtree(acc_cache)
                        logs.append(f"[CACHE] Removed folder cache/{folder_name}/")
            continue

        if not target.is_file():
            continue

        if target.parent == inbox_root or inbox_root in target.parents:
            target.unlink()
            logs.append(f"[DELETE] Removed inbox/{target.name}")
        elif raw_root in target.parents:
            account_name = target.parent.name
            target.unlink()
            logs.append(f"[DELETE] Removed raw/{account_name}/{target.name}")
            if cache_root is not None:
                cached_json = cache_root / account_name / f"{target.stem}.json"
                if cached_json.exists():
                    cached_json.unlink()
                    logs.append(f"[CACHE] Removed stale cache {account_name}/{cached_json.name}")

    return logs


def clear_workspace_all(
    inbox_dir: Path,
    raw_dir: Path,
    cache_dir: Path | None = None,
) -> int:
    """Remove all files and folders inside inbox_dir, raw_dir, and cache_dir while keeping roots."""
    removed = 0
    for root in (inbox_dir, raw_dir, cache_dir):
        if root is None:
            continue
        root_path = Path(root)
        if not root_path.exists():
            root_path.mkdir(parents=True, exist_ok=True)
            continue
        for child in list(root_path.iterdir()):
            if child.is_dir():
                shutil.rmtree(child)
                removed += 1
            elif child.is_file():
                child.unlink()
                removed += 1
    return removed