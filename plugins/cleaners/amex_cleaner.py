"""Cleaner plugin for American Express credit card and savings statements."""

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

ACCOUNT_PREFIXES = ("Amex_",)

_PAT_PURE_AMT = re.compile(r"^[\d,.\-+%$€£¥￥()\s]+$")
_PAT_LEADING_DATE = re.compile(r"^(\d{1,2}/\d{1,2}(?:/\d{2,4})?)\*?(?:\s+(.*))?$")
_PAT_MULTI_USD = re.compile(r"[+\-]?\s*\$\s*[\d,]+\.\d{2}")

_SKIP_SECTIONS = (
    "interest charge calculation",
    "balance subject to interest",
    "annual percentage rate",
    "days in billing period",
    "type of balance",
)
_SKIP_SUMMARY_ROWS = (
    "beginning balance",
    "ending balance",
    "balance last statement",
    "previous balance",
    "prior balance",
    "opening balance",
    "closing balance",
    "new balance",
    "current balance",
    "statement balance",
    "account summary",
    "total credits",
    "total debits",
    "interest credited this period",
    "interest credited year-to-date",
    "interest earned",
    "annual percentage yield",
    "annual interest rate",
    "fees charged",
    "interest charged",
)


def _norm(val: object) -> str:
    s = re.sub(r"\s+", " ", str(val)).strip()
    return "" if s.lower() in {"nan", "none"} else s


def _looks_like_hysa(account: str, raw_tables: list[dict]) -> bool:
    """Identify Amex HYSA/savings statements so they never fall back to credit card parsing."""
    acc_low = account.lower()
    if "hysa" in acc_low or "saving" in acc_low:
        return True
    joined = " ".join(
        _norm(c)
        for tbl in raw_tables[:4]
        for c in list(tbl.get("columns", [])) + [x for r in tbl.get("data", [])[:12] for x in r]
    ).lower()
    return any(
        k in joined
        for k in (
            "account activity",
            "beginning balance",
            "annual percentage yield",
            "balance last statement",
            "interest credited this period",
        )
    )


def _detect_hysa_cols(cells: list[str]) -> dict[str, int] | None:
    """Detect HYSA Account Activity columns (requires Date, Transactions, Balance, and Debits or Credits)."""
    col_map: dict[str, int] = {}
    for idx, c in enumerate(cells):
        t = _norm(c).lower()
        if "date" in t and "date" not in col_map:
            col_map["date"] = idx
        elif "transaction" in t and "desc" not in col_map:
            col_map["desc"] = idx
        elif "debit" in t and "debit" not in col_map:
            col_map["debit"] = idx
        elif "credit" in t and "credit" not in col_map:
            col_map["credit"] = idx
        elif "balance" in t and "balance" not in col_map:
            col_map["balance"] = idx
    if {"date", "desc", "balance"}.issubset(col_map.keys()) and ("debit" in col_map or "credit" in col_map):
        return col_map
    return None


def _is_summary_desc(desc_low: str) -> bool:
    return (
        not desc_low
        or any(k in desc_low for k in _SKIP_SUMMARY_ROWS)
        or desc_low.startswith(("total ", "interest credited", "interest earned"))
    )


def _clean_hysa(
    raw_tables: list[dict],
    source_file: str,
    account: str,
    stmt_year: int,
    stmt_month: int | None,
) -> pd.DataFrame:
    """Parse Amex HYSA Account Activity tables while skipping Account Summary rows."""
    records: list[dict] = []
    current_map: dict[str, int] | None = None
    pending_row: dict | None = None
    pending_amt: dict | None = None

    for tbl in raw_tables:
        cols = [_norm(c) for c in tbl.get("columns", [])]
        data = [list(r) for r in tbl.get("data", [])]
        if len(cols) < 4:
            continue

        header_map = _detect_hysa_cols(cols)
        start_idx = 0
        if header_map is None:
            for idx, r in enumerate(data):
                header_map = _detect_hysa_cols([_norm(x) for x in r])
                if header_map is not None:
                    start_idx = idx + 1
                    break

        if header_map is not None:
            current_map = header_map
        elif current_map is None or len(cols) <= max(current_map.values()):
            continue

        for row in data[start_idx:]:
            cells = [_norm(x) for x in row]
            row_map = _detect_hysa_cols(cells)
            if row_map is not None:
                current_map = row_map
                pending_row = None
                pending_amt = None
                continue
            if max(current_map.values()) >= len(cells):
                continue

            raw_date = cells[current_map["date"]]
            raw_desc = cells[current_map["desc"]]
            raw_debit = cells[current_map["debit"]] if "debit" in current_map else ""
            raw_credit = cells[current_map["credit"]] if "credit" in current_map else ""
            raw_bal = cells[current_map["balance"]]

            desc_low = raw_desc.lower()
            if _is_summary_desc(desc_low):
                pending_row = None
                pending_amt = None
                continue

            parsed_date = parse_date_str(raw_date, fallback_year=stmt_year, statement_month=stmt_month)
            debit_val = parse_amount_float(raw_debit)
            credit_val = parse_amount_float(raw_credit)

            amount: float | None = None
            if debit_val is not None and debit_val != 0:
                amount = -abs(debit_val)
            elif credit_val is not None and credit_val != 0:
                amount = abs(credit_val)
            else:
                # Fallback 1: check adjacent non-balance columns
                skip_set = {current_map["date"], current_map["desc"], current_map["balance"]}
                for c_idx, cell in enumerate(cells):
                    if c_idx in skip_set or not cell:
                        continue
                    alt_val = parse_amount_float(cell)
                    if alt_val is not None and alt_val != 0:
                        amount = -abs(alt_val) if ("-" in cell or "withdraw" in desc_low or "debit" in desc_low) else alt_val
                        break
                # Fallback 2: check if Docling merged Debits/Credits and Balance into the Balance cell
                if amount is None and raw_bal:
                    usd_tokens = _PAT_MULTI_USD.findall(raw_bal)
                    if len(usd_tokens) >= 2:
                        first_val = parse_amount_float(usd_tokens[0])
                        if first_val is not None and first_val != 0:
                            amount = -abs(first_val) if ("-" in usd_tokens[0] or "withdraw" in desc_low or "debit" in desc_low) else first_val

            if parsed_date and amount is not None:
                records.append({
                    "date": parsed_date,
                    "month": parsed_date[:7],
                    "description": raw_desc,
                    "amount": amount,
                    "currency": "USD",
                    "account": account,
                    "source_file": source_file,
                })
                pending_row = None
                pending_amt = None
            elif parsed_date and amount is None:
                if pending_amt is not None:
                    full_desc = " ".join(p for p in (pending_amt["desc"], raw_desc) if p).strip()
                    records.append({
                        "date": parsed_date,
                        "month": parsed_date[:7],
                        "description": full_desc or "Amex HYSA Activity",
                        "amount": pending_amt["amount"],
                        "currency": "USD",
                        "account": account,
                        "source_file": source_file,
                    })
                    pending_amt = None
                else:
                    pending_row = {"date": parsed_date, "desc": raw_desc}
            elif not parsed_date and amount is not None:
                if pending_row is not None:
                    full_desc = " ".join(p for p in (pending_row["desc"], raw_desc) if p).strip()
                    records.append({
                        "date": pending_row["date"],
                        "month": pending_row["date"][:7],
                        "description": full_desc or "Amex HYSA Activity",
                        "amount": amount,
                        "currency": "USD",
                        "account": account,
                        "source_file": source_file,
                    })
                    pending_row = None
                else:
                    pending_amt = {"amount": amount, "desc": raw_desc}
            elif not parsed_date and amount is None and raw_desc:
                if pending_row is not None:
                    pending_row["desc"] = (pending_row["desc"] + " " + raw_desc).strip()
                elif pending_amt is not None:
                    pending_amt["desc"] = (pending_amt["desc"] + " " + raw_desc).strip()
                elif records:
                    records[-1]["description"] += " " + raw_desc

    return pd.DataFrame(records, columns=STANDARD_COLUMNS) if records else pd.DataFrame(columns=STANDARD_COLUMNS)


def _is_cc_detail_header(cells: list[str]) -> bool:
    joined = " ".join(_norm(c).lower() for c in cells)
    return "amount" in joined and any(k in joined for k in ("payments", "credits", "charges", "fees", "detail"))


def _clean_credit_card(
    raw_tables: list[dict],
    source_file: str,
    account: str,
    stmt_year: int,
    stmt_month: int | None,
) -> pd.DataFrame:
    records: list[dict] = []

    for tbl in raw_tables:
        cols = [_norm(c) for c in tbl.get("columns", [])]
        data = [list(r) for r in tbl.get("data", [])]
        if len(cols) < 2:
            continue

        tbl_probe = " ".join(cols + [_norm(x) for r in data[:6] for x in r]).lower()
        if any(skip in tbl_probe for skip in _SKIP_SECTIONS) or "%" in tbl_probe:
            continue

        candidate_rows = [cols, *data] if any(_PAT_LEADING_DATE.match(c) for c in cols) else data
        for row in candidate_rows:
            cells = [_norm(x) for x in row]
            non_empty = [c for c in cells if c]
            if not non_empty or _is_cc_detail_header(cells):
                continue

            joined_low = " ".join(non_empty).lower()
            if any(s in joined_low for s in _SKIP_SECTIONS) or joined_low.startswith("total "):
                continue
            if any(b in joined_low for b in _SKIP_SUMMARY_ROWS):
                continue

            date_idx = None
            parsed_date = None
            inline_desc = ""
            for idx, cell in enumerate(cells):
                m = _PAT_LEADING_DATE.match(cell)
                if m:
                    d = parse_date_str(m.group(1), fallback_year=stmt_year, statement_month=stmt_month)
                    if d:
                        date_idx = idx
                        parsed_date = d
                        inline_desc = (m.group(2) or "").strip()
                        break

            amt_idx = None
            parsed_amt = None
            for idx in range(len(cells) - 1, -1, -1):
                if idx == date_idx:
                    continue
                if cells[idx] and _PAT_PURE_AMT.match(cells[idx]):
                    a = parse_amount_float(cells[idx])
                    if a is not None:
                        amt_idx = idx
                        parsed_amt = a
                        break

            if parsed_date and parsed_amt is not None:
                desc_parts: list[str] = []
                if inline_desc and not _PAT_PURE_AMT.match(inline_desc):
                    desc_parts.append(inline_desc)
                for i, val in enumerate(cells):
                    if i in {date_idx, amt_idx} or not val or _PAT_PURE_AMT.match(val):
                        continue
                    if val not in desc_parts:
                        desc_parts.append(val)
                desc = " ".join(desc_parts).strip()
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
                cont = " ".join(c for c in non_empty if not _PAT_PURE_AMT.match(c))
                if cont and not any(b in cont.lower() for b in _SKIP_SUMMARY_ROWS):
                    records[-1]["description"] += " " + cont

    return pd.DataFrame(records, columns=STANDARD_COLUMNS) if records else pd.DataFrame(columns=STANDARD_COLUMNS)


def clean_statement(raw_tables: list[dict], source_file: str, account: str) -> pd.DataFrame:
    """Clean American Express credit card or HYSA statements."""
    pdf_path = RAW_DIR / account / source_file
    stmt_year, stmt_month = extract_statement_year_month(
        raw_tables,
        source_file,
        pdf_path=pdf_path if pdf_path.exists() else None,
    )

    if _looks_like_hysa(account, raw_tables):
        return _clean_hysa(raw_tables, source_file, account, stmt_year, stmt_month)

    for tbl in raw_tables:
        cols = [_norm(c) for c in tbl.get("columns", [])]
        if _detect_hysa_cols(cols) is not None:
            return _clean_hysa(raw_tables, source_file, account, stmt_year, stmt_month)
        for r in tbl.get("data", [])[:8]:
            if _detect_hysa_cols([_norm(x) for x in r]) is not None:
                return _clean_hysa(raw_tables, source_file, account, stmt_year, stmt_month)

    return _clean_credit_card(raw_tables, source_file, account, stmt_year, stmt_month)