"""Cleaner plugin for Alipay (CNY) statement PDFs."""

from __future__ import annotations

import re

import pandas as pd

from core.cleaner import STANDARD_COLUMNS, parse_amount_float, parse_date_str

ACCOUNT_PREFIXES = ("支付宝_", "Alipay_")

_PAT_DATETIME_ISO = re.compile(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?$")


def _norm(val: object) -> str:
    s = re.sub(r"\s+", " ", str(val)).strip()
    return "" if s.lower() in {"nan", "none"} else s


def _is_placeholder(val: str) -> bool:
    s = _norm(val)
    return (not s) or bool(re.fullmatch(r"[-—–/\s]+", s))


def clean_statement(
    raw_tables: list[dict],
    source_file: str,
    account: str,
    skip_internal_transfers: bool = True,
) -> pd.DataFrame:
    """Parse 8-column Alipay PDF tables (handles headerless continuation & '不计收支' rules)."""
    records: list[dict] = []
    skipped_internal = 0

    for tbl in raw_tables:
        raw_cols = [_norm(c) for c in tbl.get("columns", [])]
        raw_data = [[_norm(x) for x in r] for r in tbl.get("data", [])]
        if len(raw_cols) > 8:
            keep = [
                i for i, c in enumerate(raw_cols)
                if (c and not c.lower().startswith("unnamed") and not c.isdigit())
                or any(i < len(r) and bool(r[i]) for r in raw_data)
            ]
            if len(keep) >= 8:
                raw_cols = [raw_cols[i] for i in keep]
                raw_data = [[r[i] if i < len(r) else "" for i in keep] for r in raw_data]
        cols, data = raw_cols, raw_data
        if len(cols) < 8:
            continue

        candidate_rows: list[list[str]] = []
        # Recover first row if Docling promoted a transaction row into column headers
        if _PAT_DATETIME_ISO.match(cols[7]):
            candidate_rows.append(cols)
        candidate_rows.extend(data)

        for cells in candidate_rows:
            if len(cells) < 8:
                continue

            parsed_date = parse_date_str(cells[7])
            amt = parse_amount_float(cells[4])
            if not parsed_date or amt is None:
                continue

            raw_dir = cells[0].replace(" ", "")
            counterparty = cells[1]
            prod_desc = cells[2]
            pay_method = cells[3]
            prod_desc_nospace = prod_desc.replace(" ", "")

            if "不计" in raw_dir or (raw_dir not in ("支出", "收入") and "收支" in raw_dir):
                if any(k in prod_desc_nospace for k in ("收益发放", "退款")):
                    amount = abs(amt)
                elif skip_internal_transfers:
                    skipped_internal += 1
                    continue
                else:
                    amount = abs(amt)
            elif "支出" in raw_dir:
                amount = -abs(amt)
            elif "收入" in raw_dir:
                amount = abs(amt)
            else:
                if any(k in prod_desc_nospace for k in ("收益发放", "退款")):
                    amount = abs(amt)
                elif skip_internal_transfers:
                    skipped_internal += 1
                    continue
                else:
                    amount = abs(amt)

            desc_parts: list[str] = []
            for part in (counterparty, prod_desc, pay_method):
                if not _is_placeholder(part) and part not in desc_parts:
                    desc_parts.append(part)

            records.append({
                "date": parsed_date,
                "month": parsed_date[:7],
                "description": " | ".join(desc_parts) if desc_parts else "Alipay Transaction",
                "amount": amount,
                "currency": "CNY",
                "account": account,
                "source_file": source_file,
            })

    if not records:
        return pd.DataFrame(columns=STANDARD_COLUMNS)

    df_out = pd.DataFrame(records, columns=STANDARD_COLUMNS) if records else pd.DataFrame(columns=STANDARD_COLUMNS)
    if skipped_internal > 0:
        df_out.attrs["clean_note"] = (
            f"Skipped {skipped_internal} internal '不计收支' transfer row(s) "
            "(e.g., top-ups / Yu'ebao transfers) to avoid double-counting."
        )
    return df_out
    
