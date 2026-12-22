"""Cleaner plugin for Chase credit card and checking statements."""

from __future__ import annotations

import re

import pandas as pd

from core.cleaner import (
    STANDARD_COLUMNS,
    extract_statement_year_month,
    parse_amount_float,
    parse_date_str,
)
from core.settings import RAW_DIR

ACCOUNT_PREFIXES = ("Chase_",)

_PAT_MMDD = re.compile(r"^(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?$")
_PAT_PURE_NUM_OR_AMT = re.compile(r"^[\d,.\-+%$€£¥￥()\s]+$")


def _norm(val: object) -> str:
    return re.sub(r"\s+", " ", str(val)).strip()


def _is_credit_card(account: str, source_file: str, raw_tables: list[dict]) -> bool:
    probe = f"{account} {source_file}".lower()
    if any(tok in probe for tok in ("credit", "card", "visa", "mastercard", "sapphire", "freedom", "amazon")):
        return True
    if "checking" in probe or "savings" in probe:
        return False
    sample = " ".join(
        _norm(c) for t in raw_tables[:3] for c in list(t.get("columns", [])) + [x for r in t.get("data", [])[:6] for x in r]
    ).lower()
    return any(k in sample for k in ("payments and other credits", "purchases", "minimum payment", "credit limit"))


def _clean_credit_card(
    raw_tables: list[dict],
    source_file: str,
    account: str,
    stmt_year: int,
    stmt_month: int | None,
) -> pd.DataFrame:
    """Parse Chase credit card activity tables regardless of 2-line headers or 3/4-col Docling splits."""
    records: list[dict] = []
    skip_banners = (
        "payments and other credits",
        "purchase",
        "purchases",
        "fees charged",
        "interest charged",
        "total fees",
        "total interest",
        "date of transaction",
        "merchant name or transaction description",
    )

    for tbl in raw_tables:
        cols = [_norm(c) for c in tbl.get("columns", [])]
        data = [list(r) for r in tbl.get("data", [])]
        if len(cols) < 3:
            continue

        # Skip 2-column Account Summary tables
        non_empty_cols = [c for c in cols if c and not c.lower().startswith("unnamed")]
        if len(cols) == 2 or (len(non_empty_cols) <= 2 and not any(_PAT_MMDD.match(_norm(x)) for r in data[:5] for x in r)):
            continue

        candidate_rows = [cols, *data] if any(_PAT_MMDD.match(c) for c in cols) else data
        for row in candidate_rows:
            cells = [_norm(x) for x in row]
            non_empty = [c for c in cells if c and c.lower() not in {"nan", "none"}]
            if not non_empty:
                continue

            joined_low = " ".join(non_empty).lower()
            if any(b == joined_low or joined_low.startswith(b + " ") for b in skip_banners):
                continue
            if len(non_empty) > 1 and len(set(non_empty)) == 1 and any(b in joined_low for b in skip_banners):
                continue

            # Find leftmost MM/DD date cell
            date_idx = None
            parsed_date = None
            for idx, cell in enumerate(cells):
                if _PAT_MMDD.match(cell):
                    d = parse_date_str(cell, fallback_year=stmt_year, statement_month=stmt_month)
                    if d:
                        date_idx = idx
                        parsed_date = d
                        break

            # Find rightmost amount cell
            amt_idx = None
            parsed_amt = None
            for idx in range(len(cells) - 1, -1, -1):
                if idx == date_idx:
                    continue
                val = cells[idx]
                if val and _PAT_PURE_NUM_OR_AMT.match(val):
                    a = parse_amount_float(val)
                    if a is not None:
                        amt_idx = idx
                        parsed_amt = a
                        break

            if parsed_date and parsed_amt is not None:
                desc_parts = [
                    cells[i]
                    for i in range(len(cells))
                    if i not in {date_idx, amt_idx}
                    and cells[i]
                    and cells[i].lower() not in {"nan", "none"}
                    and not _PAT_PURE_NUM_OR_AMT.match(cells[i])
                ]
                desc = " ".join(dict.fromkeys(desc_parts)).strip()
                if not desc:
                    continue
                records.append({
                    "date": parsed_date,
                    "month": parsed_date[:7],
                    "description": desc,
                    "amount": -parsed_amt,
                    "currency": "USD",
                    "account": account,
                    "source_file": source_file,
                })
            elif date_idx is None and parsed_amt is None and records:
                cont_parts = [
                    c for c in non_empty
                    if not _PAT_PURE_NUM_OR_AMT.match(c) and not c.isupper()
                ]
                if cont_parts:
                    records[-1]["description"] += " " + " ".join(cont_parts)

    return pd.DataFrame(records, columns=STANDARD_COLUMNS) if records else pd.DataFrame(columns=STANDARD_COLUMNS)


def _clean_checking(
    raw_tables: list[dict],
    source_file: str,
    account: str,
    stmt_year: int,
    stmt_month: int | None,
) -> pd.DataFrame:
    """Parse Chase checking tables (Date | Description | Amount | Balance)."""
    records: list[dict] = []
    col_map: dict[str, int] | None = None

    for tbl in raw_tables:
        cols = [_norm(c) for c in tbl.get("columns", [])]
        data = [list(r) for r in tbl.get("data", [])]
        if len(cols) < 3:
            continue

        def _detect(cells: list[str]) -> dict[str, int] | None:
            m: dict[str, int] = {}
            for idx, c in enumerate(cells):
                t = c.lower()
                if t.startswith("date") and "date" not in m:
                    m["date"] = idx
                elif t.startswith("description") and "desc" not in m:
                    m["desc"] = idx
                elif t.startswith("amount") and "amount" not in m:
                    m["amount"] = idx
                elif t.startswith("balance") and "balance" not in m:
                    m["balance"] = idx
            return m if {"date", "desc", "amount"}.issubset(m.keys()) else None

        found = _detect(cols)
        start_idx = 0
        if found is None:
            for i, r in enumerate(data[:5]):
                found = _detect([_norm(x) for x in r])
                if found is not None:
                    start_idx = i + 1
                    break
        if found is not None:
            col_map = found
        elif col_map is None or len(cols) <= max(col_map.values()):
            continue

        for row in data[start_idx:]:
            cells = [_norm(x) for x in row]
            if _detect(cells) is not None or max(col_map.values()) >= len(cells):
                continue
            raw_date = cells[col_map["date"]]
            raw_desc = cells[col_map["desc"]]
            raw_amt = cells[col_map["amount"]]
            if any(k in raw_desc.lower() for k in ("beginning balance", "ending balance")):
                continue
            parsed_date = parse_date_str(raw_date, fallback_year=stmt_year, statement_month=stmt_month)
            amt = parse_amount_float(raw_amt)
            if parsed_date and amt is not None:
                records.append({
                    "date": parsed_date,
                    "month": parsed_date[:7],
                    "description": raw_desc,
                    "amount": amt,
                    "currency": "USD",
                    "account": account,
                    "source_file": source_file,
                })
            elif not raw_date and amt is None and raw_desc and records:
                records[-1]["description"] += " " + raw_desc

    return pd.DataFrame(records, columns=STANDARD_COLUMNS) if records else pd.DataFrame(columns=STANDARD_COLUMNS)


def clean_statement(raw_tables: list[dict], source_file: str, account: str) -> pd.DataFrame:
    """Clean Chase credit card or checking statement tables."""
    pdf_path = RAW_DIR / account / source_file
    stmt_year, stmt_month = extract_statement_year_month(
        raw_tables,
        source_file,
        pdf_path=pdf_path if pdf_path.exists() else None,
    )
    if _is_credit_card(account, source_file, raw_tables):
        return _clean_credit_card(raw_tables, source_file, account, stmt_year, stmt_month)
    return _clean_checking(raw_tables, source_file, account, stmt_year, stmt_month)