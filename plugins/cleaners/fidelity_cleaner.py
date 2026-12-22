"""Cleaner plugin for Fidelity statements: extract Core Fund cash activity across layout variants."""

from __future__ import annotations

import re

import pandas as pd

from core.cleaner import (
    STANDARD_COLUMNS,
    extract_statement_year_month,
    infer_currency_from_account,
    parse_amount_float,
    parse_date_str,
)
from core.settings import RAW_DIR

ACCOUNT_PREFIXES = ("Fidelity_",)


def _norm(val: object) -> str:
    s = re.sub(r"\s+", " ", str(val)).strip()
    return "" if s.lower() in {"nan", "none"} else s


def _is_placeholder(val: str) -> bool:
    s = _norm(val)
    return (not s) or bool(re.fullmatch(r"[-—–\s]+", s))


def _detect_core_col_map(cells: list[str]) -> dict[str, int] | None:
    """Match Core/Settlement Fund Activity tables (5-col or 8-col variants)."""
    lower_cells = [_norm(c).lower() for c in cells]
    col_map: dict[str, int] = {}
    for idx, text in enumerate(lower_cells):
        if "date" in text and "date" not in col_map:
            col_map["date"] = idx
        elif text.endswith("transaction") and "tx_type" not in col_map:
            col_map["tx_type"] = idx
        elif "description" in text and "desc" not in col_map:
            col_map["desc"] = idx
        elif text.startswith("amount") and "amount" not in col_map:
            col_map["amount"] = idx
        elif text.startswith("balance") and "balance" not in col_map:
            col_map["balance"] = idx

    if {"date", "desc", "amount", "balance"}.issubset(col_map.keys()):
        return col_map
    return None


def _combine_header_rows(row_a: list[str], row_b: list[str]) -> list[str]:
    """Merge 2-line headers such as ['Settlement', 'Account', ...] + ['Date', 'Type', ...]."""
    combined: list[str] = []
    for idx in range(max(len(row_a), len(row_b))):
        a = _norm(row_a[idx]) if idx < len(row_a) else ""
        b = _norm(row_b[idx]) if idx < len(row_b) else ""
        combined.append(f"{a} {b}".strip())
    return combined


def clean_statement(raw_tables: list[dict], source_file: str, account: str) -> pd.DataFrame:
    """Extract Core Fund cash activity rows from Fidelity statement tables."""
    pdf_path = RAW_DIR / account / source_file
    stmt_year, stmt_month = extract_statement_year_month(
        raw_tables,
        source_file,
        pdf_path=pdf_path if pdf_path.exists() else None,
    )
    currency = infer_currency_from_account(account, default="USD")
    records: list[dict] = []
    current_col_map: dict[str, int] | None = None
    in_core_section = False

    for tbl in raw_tables:
        cols = [_norm(c) for c in tbl.get("columns", [])]
        data = [[_norm(x) for x in r] for r in tbl.get("data", [])]
        if len(cols) < 4:
            continue

        start_idx = 0
        header_map = _detect_core_col_map(cols)
        if header_map is None and data:
            merged_top = _combine_header_rows(cols, data[0])
            header_map = _detect_core_col_map(merged_top)
            if header_map is not None:
                start_idx = 1

        if header_map is None:
            for idx, row in enumerate(data[:5]):
                header_map = _detect_core_col_map(row)
                if header_map is not None:
                    start_idx = idx + 1
                    break
                if idx + 1 < len(data):
                    merged_sub = _combine_header_rows(row, data[idx + 1])
                    header_map = _detect_core_col_map(merged_sub)
                    if header_map is not None:
                        start_idx = idx + 2
                        break

        if header_map is not None:
            current_col_map = header_map
            in_core_section = True
        elif current_col_map is None or not in_core_section or len(cols) <= max(current_col_map.values()):
            continue

        for cells in data[start_idx:]:
            if _detect_core_col_map(cells) is not None:
                continue
            if max(current_col_map.values()) >= len(cells):
                continue

            raw_date = cells[current_col_map["date"]]
            raw_type = cells[current_col_map["tx_type"]] if "tx_type" in current_col_map else ""
            raw_desc = cells[current_col_map["desc"]]
            raw_amt = cells[current_col_map["amount"]]

            row_low = f"{raw_date} {raw_desc}".lower()
            if raw_date.lower().startswith(("total", "net", "subtotal")) or raw_desc.lower().startswith(
                ("total", "net", "subtotal", "for more information")
            ) or "total core fund" in row_low:
                in_core_section = False
                continue

            parsed_date = parse_date_str(raw_date, fallback_year=stmt_year, statement_month=stmt_month)
            amount = parse_amount_float(raw_amt)

            if parsed_date and amount is not None:
                desc_parts = [p for p in (raw_type, raw_desc) if not _is_placeholder(p)]
                records.append({
                    "date": parsed_date,
                    "month": parsed_date[:7],
                    "description": " | ".join(desc_parts) if desc_parts else "Core Fund Activity",
                    "amount": amount,
                    "currency": currency,
                    "account": account,
                    "source_file": source_file,
                })
            elif not parsed_date and amount is None and records:
                # Merge wrapped continuation text from description/tx_type columns
                extra_parts = [p for p in (raw_type, raw_desc) if not _is_placeholder(p)]
                if extra_parts:
                    records[-1]["description"] += " " + " ".join(extra_parts)

    if not records:
        return pd.DataFrame(columns=STANDARD_COLUMNS)
    return pd.DataFrame(records)[STANDARD_COLUMNS]