"""Cleaner plugin for Capital One credit card and savings statements."""

from __future__ import annotations

import re

import pandas as pd

from core.cleaner import (
    MONTH_MAP,
    STANDARD_COLUMNS,
    extract_statement_year_month,
    parse_amount_float,
    parse_date_str,
    resolve_cross_year,
)
from core.settings import RAW_DIR

ACCOUNT_PREFIXES = ("Capital One_",)

_PAT_MON_DAY = re.compile(r"^([A-Za-z]{3,9})\.?\s+(\d{1,2})$")
_PAT_AMT_TOKEN = re.compile(r"^[+\-]?\s*\$?\s*[\d,]+\.\d{2}$")


def _norm(val: object) -> str:
    return re.sub(r"\s+", " ", str(val)).strip()


def _drop_empty_cols(df: pd.DataFrame) -> pd.DataFrame:
    return df.loc[:, ~(df.astype(str).apply(lambda col: col.str.strip().isin(["", "nan", "None"]).all()))]


def _detect_hysa_cols(cells: list[str]) -> dict[str, int] | None:
    col_map: dict[str, int] = {}
    for idx, c in enumerate(cells):
        t = _norm(c).lower()
        if t == "date" and "date" not in col_map:
            col_map["date"] = idx
        elif "description" in t and "desc" not in col_map:
            col_map["desc"] = idx
        elif "category" in t and "category" not in col_map:
            col_map["category"] = idx
        elif "amount" in t and "amount" not in col_map:
            col_map["amount"] = idx
        elif "balance" in t and "balance" not in col_map:
            col_map["balance"] = idx
    return col_map if {"date", "desc", "amount", "balance"}.issubset(col_map.keys()) else None


def _detect_cc_cols(cells: list[str]) -> dict[str, int] | None:
    col_map: dict[str, int] = {}
    for idx, c in enumerate(cells):
        t = _norm(c).lower()
        if ("trans date" in t or (t == "date" and "date" not in col_map)) and "date" not in col_map:
            col_map["date"] = idx
        elif ("description" in t or "merchant" in t) and "desc" not in col_map:
            col_map["desc"] = idx
        elif "amount" in t and "amount" not in col_map:
            col_map["amount"] = idx
    return col_map if {"date", "desc", "amount"}.issubset(col_map.keys()) else None


def _is_cc_tx_table(df: pd.DataFrame) -> bool:
    if df.shape[1] < 3:
        return False
    for row in [list(df.columns)] + df.head(10).values.tolist():
        if _detect_cc_cols([_norm(x) for x in row]) is not None:
            return True
    col_str = " ".join(_norm(c).lower() for c in df.columns)
    if "transactions" in col_str or "continued" in col_str:
        return True
    for row in df.itertuples(index=False):
        cells = [_norm(x) for x in row]
        if any(_PAT_MON_DAY.match(c) for c in cells) and any(_PAT_AMT_TOKEN.match(c) for c in cells):
            return True
    return False


def _clean_hysa(raw_tables: list[dict], source_file: str, account: str, stmt_year: int, stmt_month: int | None) -> pd.DataFrame:
    records: list[dict] = []
    for tbl in raw_tables:
        df = _drop_empty_cols(pd.DataFrame(tbl.get("data", []), columns=tbl.get("columns", [])))
        if df.shape[1] < 4:
            continue
        col_map = _detect_hysa_cols([str(c) for c in df.columns])
        if col_map is None:
            for r in df.head(6).values.tolist():
                col_map = _detect_hysa_cols([str(x) for x in r])
                if col_map is not None:
                    break
        if col_map is None:
            continue

        for row in df.itertuples(index=False):
            cells = [_norm(x) for x in row]
            if _detect_hysa_cols(cells) is not None or max(col_map.values()) >= len(cells):
                continue
            raw_date = cells[col_map["date"]]
            raw_desc = cells[col_map["desc"]]
            raw_amt = cells[col_map["amount"]]
            raw_cat = cells[col_map["category"]].lower() if "category" in col_map else ""

            if any(k in raw_desc.lower() for k in ("opening balance", "closing balance")):
                continue

            parsed_date = parse_date_str(raw_date, fallback_year=stmt_year, statement_month=stmt_month)
            amount = parse_amount_float(raw_amt)
            if not parsed_date or amount is None:
                continue

            if raw_cat == "debit" and amount > 0:
                amount = -amount
            elif raw_cat == "credit" and amount < 0:
                amount = abs(amount)

            records.append({
                "date": parsed_date,
                "month": parsed_date[:7],
                "description": raw_desc,
                "amount": amount,
                "currency": "USD",
                "account": account,
                "source_file": source_file,
            })

    return pd.DataFrame(records, columns=STANDARD_COLUMNS) if records else pd.DataFrame(columns=STANDARD_COLUMNS)


def _clean_credit_card(raw_tables: list[dict], source_file: str, account: str, stmt_year: int, stmt_month: int | None) -> pd.DataFrame:
    records: list[dict] = []
    current_col_map: dict[str, int] | None = None

    for tbl in raw_tables:
        df = _drop_empty_cols(pd.DataFrame(tbl.get("data", []), columns=tbl.get("columns", [])))
        if not _is_cc_tx_table(df):
            continue

        header_map = _detect_cc_cols([_norm(c) for c in df.columns])
        if header_map is None:
            for r in df.head(8).values.tolist():
                header_map = _detect_cc_cols([_norm(x) for x in r])
                if header_map is not None:
                    break
        if header_map is not None:
            current_col_map = header_map

        for row in df.itertuples(index=False):
            cells = [_norm(x) for x in row]
            non_empty = [c for c in cells if c]
            if not non_empty or (len(non_empty) > 1 and len(set(non_empty)) == 1):
                continue

            row_map = _detect_cc_cols(cells)
            if row_map is not None:
                current_col_map = row_map
                continue

            col_map = current_col_map or {"date": 0, "desc": max(0, len(cells) - 2), "amount": len(cells) - 1}
            if max(col_map.values()) >= len(cells):
                continue

            raw_date = cells[col_map["date"]]
            raw_desc = cells[col_map["desc"]]
            raw_amt = cells[col_map["amount"]]

            if "total" in raw_date.lower() or "total" in raw_desc.lower():
                continue

            parsed_date = parse_date_str(raw_date, fallback_year=stmt_year, statement_month=stmt_month)
            amt_val = parse_amount_float(raw_amt)

            if parsed_date and amt_val is not None:
                records.append({
                    "date": parsed_date,
                    "month": parsed_date[:7],
                    "description": raw_desc,
                    "amount": -amt_val,
                    "currency": "USD",
                    "account": account,
                    "source_file": source_file,
                })
            elif not raw_date and amt_val is None and raw_desc and records:
                records[-1]["description"] += " " + raw_desc

    return pd.DataFrame(records, columns=STANDARD_COLUMNS) if records else pd.DataFrame(columns=STANDARD_COLUMNS)


def clean_statement(raw_tables: list[dict], source_file: str, account: str) -> pd.DataFrame:
    """Clean Capital One credit card or HYSA statement tables."""
    pdf_path = RAW_DIR / account / source_file
    stmt_year, stmt_month = extract_statement_year_month(
        raw_tables,
        source_file,
        pdf_path=pdf_path if pdf_path.exists() else None,
    )

    # Detect HYSA tables first if a Balance column accompanies Date/Description/Amount
    for tbl in raw_tables:
        cols = [_norm(c) for c in tbl.get("columns", [])]
        if _detect_hysa_cols(cols) is not None:
            return _clean_hysa(raw_tables, source_file, account, stmt_year, stmt_month)
        for r in tbl.get("data", [])[:5]:
            if _detect_hysa_cols([_norm(x) for x in r]) is not None:
                return _clean_hysa(raw_tables, source_file, account, stmt_year, stmt_month)

    return _clean_credit_card(raw_tables, source_file, account, stmt_year, stmt_month)