"""Cleaner plugin for Wise multi-currency account statements."""

from __future__ import annotations

import re

import pandas as pd

from core.cleaner import (
    MONTH_MAP,
    STANDARD_COLUMNS,
    infer_currency_from_account,
    infer_currency_from_tables,
    parse_amount_float,
)

from core.settings import RAW_DIR

ACCOUNT_PREFIXES = ("Wise_",)

_PAT_DMY = re.compile(r"\b(\d{1,2})\s+([A-Za-z]{3,9})\.?\s+(20\d{2}|19\d{2})\b")
_PAT_MDY = re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(20\d{2}|19\d{2})\b")
_PAT_PURE_NUM = re.compile(r"^[\d,.\-+%$€£¥￥()\s]+$")
_INCOMING_HINTS = ("received", "topped up", "top up", "cashback", "interest", "refund", "deposit", "added")
_BANNER_HINTS = (
    "gmt+",
    "gmt-",
    "generated on:",
    "account holder",
    "swift/bic",
    "iban",
    "eur statement",
    "usd statement",
    "gbp statement",
    "cad statement",
    "eur on ",
    "usd on ",
    "gbp on ",
    "cad on ",
    "balance summary",
)


def _norm(val: object) -> str:
    s = re.sub(r"\s+", " ", str(val)).strip()
    return "" if s.lower() in {"nan", "none"} else s


def _is_banner_row(cells: list[str]) -> bool:
    joined = " ".join(c for c in cells if c).lower()
    if not joined:
        return True
    if any(h in joined for h in _BANNER_HINTS):
        return True
    if re.match(r"^(?:eur|usd|gbp|cad|aud|cny|hkd|jpy)\s+on\s+", joined):
        return True
    return False


def _drop_unnamed_empty_cols(cols: list[str], data: list[list[str]]) -> tuple[list[str], list[list[str]]]:
    """Remove completely empty spacer columns without dropping named Incoming/Outgoing columns."""
    if not cols:
        return cols, data
    keep: list[int] = []
    for idx, col in enumerate(cols):
        has_header = bool(col and not col.lower().startswith("unnamed") and not re.fullmatch(r"\d+", col))
        has_cell = any(idx < len(r) and bool(r[idx]) for r in data)
        if has_header or has_cell:
            keep.append(idx)
    if not keep or len(keep) == len(cols):
        return cols, data
    return [cols[i] for i in keep], [[r[i] if i < len(r) else "" for i in keep] for r in data]


def _infer_currency(account: str, source_file: str, raw_tables: list[dict] | None = None) -> str:
    combined = f"{account}_{source_file}".upper()
    for code in ("EUR", "USD", "GBP", "CAD", "AUD", "JPY", "CNY", "HKD"):
        if re.search(rf"(?<![A-Z]){code}(?![A-Z])", combined):
            return code
    acc_cur = infer_currency_from_account(account, default="")
    if acc_cur:
        return acc_cur
    if raw_tables:
        return infer_currency_from_tables(raw_tables, default="EUR")
    return "EUR"


def _recover_header_row(columns: list[str]) -> list[str] | None:
    if len(columns) < 3:
        return None
    c0 = _norm(columns[0])
    if c0.lower().startswith("description.") and len(c0) > len("description."):
        prefixes = ("description.", "incoming.", "outgoing.", "amount.")
        recovered: list[str] = []
        for idx, col in enumerate(columns):
            s = _norm(col)
            if idx < len(prefixes) and s.lower().startswith(prefixes[idx]):
                s = s[len(prefixes[idx]):].strip()
            recovered.append(s)
        return recovered
    return None


def _detect_wise_cols(cells: list[str]) -> dict[str, int] | None:
    """Detect Description / Incoming / Outgoing / Balance indices across 3-5 col variants."""
    col_map: dict[str, int] = {}
    for idx, c in enumerate(cells):
        t = _norm(c).lower()
        if "description" in t and "desc" not in col_map:
            col_map["desc"] = idx
        elif "incoming" in t and "incoming" not in col_map:
            col_map["incoming"] = idx
        elif "outgoing" in t and "outgoing" not in col_map:
            col_map["outgoing"] = idx
        elif "amount" in t and "balance" not in col_map:
            col_map["balance"] = idx
    if "desc" in col_map and ("incoming" in col_map or "outgoing" in col_map):
        return col_map
    return None


def _extract_wise_date(text: str) -> str | None:
    for m in _PAT_DMY.finditer(text):
        mon = MONTH_MAP.get(m.group(2).lower())
        day = int(m.group(1))
        if mon and 1 <= day <= 31:
            return f"{int(m.group(3)):04d}-{mon:02d}-{day:02d}"

    for m in _PAT_MDY.finditer(text):
        mon = MONTH_MAP.get(m.group(1).lower())
        day = int(m.group(2))
        if mon and 1 <= day <= 31:
            return f"{int(m.group(3)):04d}-{mon:02d}-{day:02d}"

    return None


def _is_meaningful_desc(text: str) -> bool:
    """Return True if text is a real description rather than an empty string, bare date, or pure number."""
    s = _norm(text)
    if not s or _PAT_PURE_NUM.match(s):
        return False
    # Reject bare date-only strings like "April 24, 2026"
    stripped_date = _PAT_DMY.sub("", _PAT_MDY.sub("", s)).strip(" |-:,.")
    return bool(stripped_date)


def _recover_tail_date(desc: str, source_file: str, account: str) -> str | None:
    """Recover trailing transaction date from PDF text only (never use filename start date)."""
    pdf_path = RAW_DIR / account / source_file
    if pdf_path.exists() and desc:
        try:
            import pypdf

            reader = pypdf.PdfReader(str(pdf_path))
            for page in reversed(reader.pages[-2:]):
                page_text = re.sub(r"\s+", " ", page.extract_text() or "")
                idx = page_text.lower().rfind(desc[:25].lower())
                if idx != -1:
                    iso_date = _extract_wise_date(page_text[idx : idx + 220])
                    if iso_date:
                        return iso_date
        except Exception:
            pass
    return None


def clean_statement(raw_tables: list[dict], source_file: str, account: str) -> pd.DataFrame:
    """Normalize Wise 3/4/5-column statement tables into standard transactions."""
    currency = _infer_currency(account, source_file, raw_tables)
    records: list[dict] = []
    pending_txs: list[dict] = []
    last_map: dict[str, int] | None = None

    for tbl in raw_tables:
        raw_cols = [_norm(c) for c in tbl.get("columns", [])]
        raw_data = [[_norm(x) for x in r] for r in tbl.get("data", [])]
        cols, data = _drop_unnamed_empty_cols(raw_cols, raw_data)
        if len(cols) < 3:
            continue

        col_map = _detect_wise_cols(cols)
        if col_map is not None:
            last_map = col_map

        candidate_rows: list[list[str]] = []
        header_tx = _recover_header_row(cols)
        if header_tx and not _is_banner_row(header_tx):
            candidate_rows.append(header_tx)
        elif col_map is None and not _is_banner_row(cols) and (
            _extract_wise_date(" ".join(cols)) is not None
            or any(parse_amount_float(c) is not None for c in cols[1:])
        ):
            candidate_rows.append(cols)
        candidate_rows.extend(data)

        for cells in candidate_rows:
            if len(cells) < 3 or _is_banner_row(cells):
                continue

            row_map = _detect_wise_cols(cells)
            if row_map is not None:
                last_map = row_map
                continue

            active_map = last_map
            if active_map is None or max(active_map.values()) >= len(cells):
                if len(cells) >= 4:
                    active_map = {"desc": 0, "incoming": 1, "outgoing": 2, "balance": 3}
                else:
                    active_map = {"desc": 0, "single_flow": 1, "balance": 2}

            c0 = cells[active_map["desc"]]
            if c0.lower() == "description":
                continue

            non_empty = [c for c in cells if c]
            is_merged_row = len(non_empty) > 1 and len(set(non_empty)) == 1

            if is_merged_row:
                iso_date = _extract_wise_date(c0)
                if iso_date and pending_txs:
                    ptx = pending_txs.pop(0)
                    records.append({
                        "date": iso_date,
                        "month": iso_date[:7],
                        "description": f"{ptx['desc']} | {c0}",
                        "amount": ptx["amount"],
                        "currency": currency,
                        "account": account,
                        "source_file": source_file,
                    })
                continue

            amount: float | None = None
            if "single_flow" in active_map:
                flow_raw = cells[active_map["single_flow"]]
                flow_val = parse_amount_float(flow_raw)
                if flow_val is not None and flow_val != 0:
                    if "-" in flow_raw:
                        amount = -abs(flow_val)
                    elif "+" in flow_raw or any(h in c0.lower() for h in _INCOMING_HINTS):
                        amount = abs(flow_val)
                    else:
                        amount = -abs(flow_val)
            else:
                inc_idx = active_map.get("incoming")
                out_idx = active_map.get("outgoing")
                inc_val = parse_amount_float(cells[inc_idx]) if inc_idx is not None and inc_idx < len(cells) else None
                out_val = parse_amount_float(cells[out_idx]) if out_idx is not None and out_idx < len(cells) else None
                if out_val is not None and out_val != 0:
                    amount = -abs(out_val)
                elif inc_val is not None and inc_val != 0:
                    amount = abs(inc_val)
                elif _is_meaningful_desc(c0):
                    # Fallback if Docling shifted Incoming/Outgoing into another non-balance column
                    bal_idx = active_map.get("balance")
                    for idx, val in enumerate(cells):
                        if idx in {active_map["desc"], bal_idx} or not val:
                            continue
                        alt = parse_amount_float(val)
                        if alt is not None and alt != 0:
                            if "-" in val:
                                amount = -abs(alt)
                            elif "+" in val or any(h in c0.lower() for h in _INCOMING_HINTS):
                                amount = abs(alt)
                            else:
                                amount = -abs(alt)
                            break

            if amount is None:
                if c0:
                    iso_date = _extract_wise_date(c0)
                    if iso_date and pending_txs:
                        ptx = pending_txs.pop(0)
                        records.append({
                            "date": iso_date,
                            "month": iso_date[:7],
                            "description": f"{ptx['desc']} | {c0}",
                            "amount": ptx["amount"],
                            "currency": currency,
                            "account": account,
                            "source_file": source_file,
                        })
                    elif records and _is_meaningful_desc(c0):
                        records[-1]["description"] += " " + c0
                continue

            if not _is_meaningful_desc(c0):
                continue

            iso_date = _extract_wise_date(c0)
            if iso_date:
                records.append({
                    "date": iso_date,
                    "month": iso_date[:7],
                    "description": c0,
                    "amount": amount,
                    "currency": currency,
                    "account": account,
                    "source_file": source_file,
                })
            else:
                pending_txs.append({"desc": c0, "amount": amount})

    for ptx in pending_txs:
        tail_date = _recover_tail_date(ptx["desc"], source_file, account)
        if tail_date is None and records:
            tail_date = records[-1]["date"]
        if tail_date:
            records.append({
                "date": tail_date,
                "month": tail_date[:7],
                "description": ptx["desc"],
                "amount": ptx["amount"],
                "currency": currency,
                "account": account,
                "source_file": source_file,
            })

    if not records:
        return pd.DataFrame(columns=STANDARD_COLUMNS)
    return pd.DataFrame(records)[STANDARD_COLUMNS]