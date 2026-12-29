"""Normalize raw cached statement tables into a unified transaction DataFrame."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from typing import Callable

import pandas as pd

STANDARD_COLUMNS = [
    "date",
    "month",
    "description",
    "amount",
    "currency",
    "account",
    "source_file",
]

MONTH_MAP = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

CURRENCY_MAP = {
    "人民币": "CNY",
    "cny": "CNY",
    "rmb": "CNY",
    "美元": "USD",
    "usd": "USD",
    "港币": "HKD",
    "hkd": "HKD",
    "欧元": "EUR",
    "eur": "EUR",
    "日元": "JPY",
    "jpy": "JPY",
    "英镑": "GBP",
    "gbp": "GBP",
    "加元": "CAD",
    "cad": "CAD",
}
DATE_COL_HINTS = ("date", "posting", "trans date", "trans. date", "transaction date", "日期", "交易日", "记账日", "交易时间", "时间")
DESC_COL_HINTS = ("description", "merchant", "payee", "memo", "detail", "narration", "摘要", "描述", "商户", "附言", "交易对方", "商品说明", "交易说明")
DEBIT_COL_HINTS = ("debit", "withdrawal", "outflow", "outgoing", "money out", "paid out", "charge", "spent", "支出", "借方", "转出")
CREDIT_COL_HINTS = ("credit", "deposit", "inflow", "incoming", "money in", "paid in", "payment", "收入", "贷方", "转入")
AMOUNT_COL_HINTS = ("amount", "amt", "金额", "交易额", "交易金额")
DIR_COL_HINTS = ("dr/cr", "type", "收/支", "收支", "借/贷", "交易类型")
BALANCE_COL_HINTS = ("balance", "running", "余额")

SUMMARY_SKIP_HINTS = (
    "opening balance",
    "closing balance",
    "beginning balance",
    "ending balance",
    "balance last statement",
    "previous balance",
    "new balance",
    "total balance",
    "statement balance",
    "期初余额",
    "期末余额",
    "上期余额",
    "本期合计",
    "总计",
)

CleanerFn = Callable[[list[dict], str, str], pd.DataFrame]
LogCallback = Callable[[str], None]


def _emit(message: str, log_fn: LogCallback | None = None) -> None:
    """Send log output to stdout and an optional UI callback."""
    print(message, flush=True)
    if log_fn is not None:
        log_fn(message)

def infer_currency_from_account(account_name: str, default: str = "Unknown") -> str:
    """Infer currency code from '<Institution>_<Currency>_<Type>' folder naming."""
    parts = [p.strip() for p in account_name.split("_") if p.strip()]
    for part in parts:
        mapped = CURRENCY_MAP.get(part.lower())
        if mapped:
            return mapped
    upper_name = account_name.upper()
    for code in ("USD", "EUR", "CNY", "GBP", "CAD", "HKD", "JPY"):
        if code in upper_name:
            return code
    return default


def infer_currency_from_tables(raw_tables: list[dict], default: str = "Unknown") -> str:
    """Infer dominant statement currency from symbols or ISO codes inside tables."""
    text = " ".join(
        str(cell)
        for tbl in raw_tables[:6]
        for cell in list(tbl.get("columns", [])) + [c for r in tbl.get("data", [])[:25] for c in r]
    )
    counts = {
        "EUR": len(re.findall(r"€|\bEUR\b", text, flags=re.IGNORECASE)),
        "GBP": len(re.findall(r"£|\bGBP\b", text, flags=re.IGNORECASE)),
        "CNY": len(re.findall(r"人民币|\bCNY\b|\bRMB\b|[¥￥]", text, flags=re.IGNORECASE)),
        "CAD": len(re.findall(r"CA\$|\bCAD\b", text, flags=re.IGNORECASE)),
        "USD": len(re.findall(r"(?<![A-Z])\$|\bUSD\b", text, flags=re.IGNORECASE)),
    }
    best_cur, best_hits = max(counts.items(), key=lambda kv: kv[1])
    return best_cur if best_hits > 0 else default


def _detect_row_currency(row: list[object], fallback: str) -> str:
    """Detect explicit currency symbol in row cells (e.g. € in Revolut)."""
    joined = " ".join(str(c) for c in row)
    if "€" in joined:
        return "EUR"
    if "£" in joined:
        return "GBP"
    if "¥" in joined or "￥" in joined:
        return "CNY"
    return fallback

def _find_ym_in_probes(probes: list[str]) -> tuple[int | None, int | None]:
    """Scan text probes for explicit statement (year, month) candidates."""
    candidates: list[tuple[int, int]] = []
    found_year: int | None = None

    for text in probes:
        m_iso = re.search(r"\b(20\d{2}|19\d{2})[\-/\.年](\d{1,2})[\-/\.月]", text)
        if m_iso:
            y, m = int(m_iso.group(1)), int(m_iso.group(2))
            if 1 <= m <= 12:
                candidates.append((y, m))

        for m_str, d_str, y_str in re.findall(r"\b(\d{1,2})/(\d{1,2})/(20\d{2}|19\d{2})\b", text):
            mo, dy = int(m_str), int(d_str)
            if 1 <= mo <= 12 and 1 <= dy <= 31:
                candidates.append((int(y_str), mo))

        for mon_str, y_str in re.findall(r"\b([A-Za-z]{3,9})\.?\s+\d{1,2},?\s+(20\d{2}|19\d{2})\b", text):
            mo = MONTH_MAP.get(mon_str.lower())
            if mo:
                candidates.append((int(y_str), mo))

        for mon_str, y_str in re.findall(r"\b\d{1,2}\s+([A-Za-z]{3,9})\.?\s+(20\d{2}|19\d{2})\b", text):
            mo = MONTH_MAP.get(mon_str.lower())
            if mo:
                candidates.append((int(y_str), mo))

        m_yr = re.search(r"\b(20\d{2}|19\d{2})\b", text)
        if m_yr and found_year is None:
            found_year = int(m_yr.group(1))

    if candidates:
        return max(candidates)
    return found_year, None


def extract_statement_year_month(
    raw_tables: list[dict],
    source_file: str,
    pdf_path: Path | None = None,
) -> tuple[int, int | None]:
    """Extract statement (year, month) from filename, table contents, or PDF page 1."""
    m_ym = re.search(r"(20\d{2}|19\d{2})[_\-.]?(0[1-9]|1[0-2])\b", source_file)
    if m_ym:
        return int(m_ym.group(1)), int(m_ym.group(2))

    m_y = re.search(r"\b(20\d{2}|19\d{2})\b", source_file)
    filename_year = int(m_y.group(1)) if m_y else None

    probes: list[str] = []
    for tbl in raw_tables[:5]:
        probes.extend(str(c) for c in tbl.get("columns", []))
        for row in tbl.get("data", [])[:5]:
            probes.extend(str(v) for v in row)

    tbl_year, tbl_month = _find_ym_in_probes(probes)
    if tbl_year is not None and tbl_month is not None:
        return tbl_year, tbl_month

    if pdf_path is not None and Path(pdf_path).exists():
        try:
            import pypdf

            reader = pypdf.PdfReader(str(pdf_path))
            if reader.pages:
                p1_text = re.sub(r"\s+", " ", reader.pages[0].extract_text() or "")
                p1_year, p1_month = _find_ym_in_probes([p1_text])
                if p1_year is not None and p1_month is not None:
                    return p1_year, p1_month
                if tbl_year is None:
                    tbl_year = p1_year
        except Exception:
            pass

    return (filename_year or tbl_year or 2026), tbl_month


def resolve_cross_year(tx_month: int, stmt_year: int, stmt_month: int | None) -> int:
    """Adjust year when a January statement contains December transactions (or vice versa)."""
    if stmt_month is None:
        return stmt_year
    if stmt_month <= 2 and tx_month >= 11:
        return stmt_year - 1
    if stmt_month == 12 and tx_month == 1:
        return stmt_year + 1
    return stmt_year


def parse_date_str(
    value: object,
    fallback_year: int = 2026,
    statement_month: int | None = None,
) -> str | None:
    """Parse common English, European, or Chinese date strings into YYYY-MM-DD."""
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip().rstrip("*").strip()
    if not text or text.lower() in {"nan", "none", "nat", ""}:
        return None

    m = re.match(
        r"^(20\d{2}|19\d{2})[\-/\.年](\d{1,2})[\-/\.月](\d{1,2})日?(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?$",
        text,
    )
    if m:
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= month <= 12 and 1 <= day <= 31:
            return f"{year:04d}-{month:02d}-{day:02d}"

    m = re.match(r"^(\d{1,2})[\-/](\d{1,2})[\-/](20\d{2}|19\d{2})$", text)
    if m:
        first, second, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if first > 12 and 1 <= second <= 12:
            day, month = first, second
        else:
            month, day = first, second
        if 1 <= month <= 12 and 1 <= day <= 31:
            return f"{year:04d}-{month:02d}-{day:02d}"

    m = re.match(r"^(\d{1,2})[\-/](\d{1,2})[\-/](\d{2})$", text)
    if m:
        first, second, yy = int(m.group(1)), int(m.group(2)), int(m.group(3))
        year = (2000 + yy) if yy < 70 else (1900 + yy)
        if first > 12 and 1 <= second <= 12:
            day, month = first, second
        else:
            month, day = first, second
        if 1 <= month <= 12 and 1 <= day <= 31:
            return f"{year:04d}-{month:02d}-{day:02d}"

    m = re.match(r"^([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:,?\s+(20\d{2}|19\d{2}))?$", text)
    if m:
        month = MONTH_MAP.get(m.group(1).lower())
        day = int(m.group(2))
        if month and 1 <= day <= 31:
            year = int(m.group(3)) if m.group(3) else resolve_cross_year(month, fallback_year, statement_month)
            return f"{year:04d}-{month:02d}-{day:02d}"

    m = re.match(r"^(\d{1,2})\s+([A-Za-z]{3,9})\.?(?:\s+(20\d{2}|19\d{2}))?$", text)
    if m:
        day = int(m.group(1))
        month = MONTH_MAP.get(m.group(2).lower())
        if month and 1 <= day <= 31:
            year = int(m.group(3)) if m.group(3) else resolve_cross_year(month, fallback_year, statement_month)
            return f"{year:04d}-{month:02d}-{day:02d}"

    m = re.match(r"^(\d{1,2})[\-/月](\d{1,2})日?$", text)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12 and 1 <= day <= 31:
            year = resolve_cross_year(month, fallback_year, statement_month)
            return f"{year:04d}-{month:02d}-{day:02d}"

    return None


def parse_amount_float(value: object) -> float | None:
    """Parse US dot-decimal or European comma-decimal amount strings into float."""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not pd.isna(value):
        return float(value)

    raw = str(value).strip()
    if not raw or raw.lower() in {"nan", "none", "-", "--", ""}:
        return None

    is_negative = False
    if re.search(r"\bDR\b", raw, flags=re.IGNORECASE) or (raw.startswith("(") and raw.endswith(")")):
        is_negative = True
    if "-" in raw:
        is_negative = True

    cleaned = re.sub(
        r"(?:S\$|US\$|HK\$|A\$|C\$|CA\$|CAD|RMB|CNY|USD|EUR|GBP|[$€£¥￥()+\-\s]|CR|DR)",
        "",
        raw,
        flags=re.IGNORECASE,
    ).strip()
    if not cleaned:
        return None

    if "," in cleaned and "." not in cleaned:
        if re.search(r",\d{1,2}$", cleaned):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")

    try:
        num = float(cleaned)
    except ValueError:
        # Handle FX rows where a cell includes two amounts (e.g. "€92.15 ($100.00)").
        m_first = re.search(r"([+\-]?\s*(?:[$€£¥￥]\s*)?(?:\d{1,3}(?:[.,]\d{3})+|\d+)(?:[.,]\d{1,2})?)", raw)
        if not m_first:
            return None
        first_clean = re.sub(r"[^0-9.,+\-]", "", m_first.group(1))
        if "," in first_clean and "." not in first_clean:
            first_clean = first_clean.replace(",", ".") if re.search(r",\d{1,2}$", first_clean) else first_clean.replace(",", "")
        elif "," in first_clean and "." in first_clean:
            first_clean = first_clean.replace(".", "").replace(",", ".") if first_clean.rfind(",") > first_clean.rfind(".") else first_clean.replace(",", "")
        try:
            num = float(first_clean)
        except ValueError:
            return None

    if is_negative and num > 0:
        num = -num

    return round(num, 4)


def _is_credit_card_account(account: str, source_file: str, raw_tables: list[dict] | None = None) -> bool:
    """Detect whether the account represents a credit card statement."""
    probe = f"{account} {source_file}".lower()
    if any(tok in probe for tok in ("credit", "card", "visa", "mastercard", "amex", "savor", "信用卡")):
        return True
    if raw_tables:
        sample_text = " ".join(
            str(cell)
            for tbl in raw_tables[:3]
            for cell in list(tbl.get("columns", [])) + [c for r in tbl.get("data", [])[:8] for c in r]
        ).lower()
        return any(
            kw in sample_text
            for kw in ("minimum payment", "credit limit", "annual percentage rate", "payments and other credits")
        )
    return False


def _looks_headerless(cols: list[str]) -> bool:
    """Return True when Docling promoted the first data row into column headers."""
    if not cols:
        return False
    joined = " ".join(cols).lower()
    known_hints = DATE_COL_HINTS + DESC_COL_HINTS + DEBIT_COL_HINTS + CREDIT_COL_HINTS + AMOUNT_COL_HINTS + BALANCE_COL_HINTS
    if any(hint in joined for hint in known_hints):
        return False
    return any(parse_date_str(c) is not None or parse_amount_float(c) is not None for c in cols)


def _has_header_kw(text_low: str, hints: tuple[str, ...]) -> bool:
    """Match header keywords using word boundaries for ASCII and substring for CJK."""
    for h in hints:
        if re.search(r"[\u4e00-\u9fff]", h):
            if h in text_low:
                return True
        elif re.search(rf"\b{re.escape(h)}\b", text_low):
            return True
    return False


def _match_header_roles(cells: list[str]) -> dict[str, object] | None:
    """Return column role indices when cells clearly form a statement header row."""
    cleaned_cells = [re.sub(r"\s+", " ", str(c)).strip() for c in cells]
    # A real column-header row never contains transaction dates or monetary amounts,
    # nor long descriptive sentences.
    for c in cleaned_cells:
        if not c or c.lower() in {"nan", "none"}:
            continue
        if len(c) > 45:
            return None
        if parse_date_str(c) is not None or parse_amount_float(c) is not None:
            return None

    roles: dict[str, object] = {
        "date": None,
        "date_cols": set(),
        "desc": None,
        "debit": None,
        "credit": None,
        "amount": None,
        "dir": None,
        "balance": None,
    }

    for idx, col in enumerate(cleaned_cells):
        low = col.lower()
        if not low or low in {"nan", "none"}:
            continue
        if _has_header_kw(low, BALANCE_COL_HINTS):
            roles["balance"] = idx
        elif _has_header_kw(low, DATE_COL_HINTS) and "exp" not in low:
            roles["date_cols"].add(idx)
            if roles["date"] is None:
                roles["date"] = idx
        elif roles["debit"] is None and _has_header_kw(low, DEBIT_COL_HINTS):
            roles["debit"] = idx
        elif roles["credit"] is None and _has_header_kw(low, CREDIT_COL_HINTS):
            roles["credit"] = idx
        elif roles["dir"] is None and _has_header_kw(low, DIR_COL_HINTS):
            roles["dir"] = idx
        elif roles["amount"] is None and _has_header_kw(low, AMOUNT_COL_HINTS):
            roles["amount"] = idx
        elif roles["desc"] is None and _has_header_kw(low, DESC_COL_HINTS):
            roles["desc"] = idx

    has_val = any(roles[k] is not None for k in ("amount", "debit", "credit"))
    if roles["date"] is not None and has_val:
        return roles
    return None


def _guess_heuristic_roles(num_cols: int, rows: list[list[object]], fallback_year: int) -> dict[str, object] | None:
    """Infer column roles from cell shapes when a table has no recognizable header."""
    if num_cols < 3 or not rows:
        return None

    sample_rows = rows[:20]
    date_hits = [0] * num_cols
    amt_hits = [0] * num_cols
    text_lens = [0] * num_cols

    for r in sample_rows:
        for idx in range(min(num_cols, len(r))):
            cell = str(r[idx]).strip()
            if not cell or cell.lower() in {"nan", "none"}:
                continue
            if parse_date_str(cell, fallback_year=fallback_year) is not None:
                date_hits[idx] += 1
            elif parse_amount_float(cell) is not None:
                amt_hits[idx] += 1
            else:
                text_lens[idx] += len(cell)

    best_date = max(range(num_cols), key=lambda i: date_hits[i])
    if date_hits[best_date] == 0:
        return None

    amt_candidates = [i for i in range(num_cols) if i != best_date and amt_hits[i] > 0]
    if not amt_candidates:
        return None

    amt_col = amt_candidates[-2] if len(amt_candidates) >= 2 else amt_candidates[0]
    desc_candidates = [i for i in range(num_cols) if i not in {best_date, amt_col}]
    desc_col = max(desc_candidates, key=lambda i: text_lens[i]) if desc_candidates else None

    return {
        "date": best_date,
        "date_cols": {best_date},
        "desc": desc_col,
        "debit": None,
        "credit": None,
        "amount": amt_col,
        "dir": None,
        "balance": amt_candidates[-1] if len(amt_candidates) >= 2 else None,
    }


def _drop_empty_columns(cols: list[str], data: list[list[object]]) -> tuple[list[str], list[list[object]]]:
    """Remove spacer columns that are completely empty across header and rows."""
    if not cols:
        return cols, data
    keep_indices = []
    for idx, col in enumerate(cols):
        has_col = bool(col and not col.lower().startswith("unnamed"))
        has_cell = any(idx < len(r) and str(r[idx]).strip() not in {"", "nan", "None"} for r in data)
        if has_col or has_cell:
            keep_indices.append(idx)
    if not keep_indices or len(keep_indices) == len(cols):
        return cols, data
    new_cols = [cols[i] for i in keep_indices]
    new_data = [[r[i] if i < len(r) else "" for i in keep_indices] for r in data]
    return new_cols, new_data


def generic_fallback_cleaner(
    raw_tables: list[dict],
    source_file: str,
    account: str,
) -> pd.DataFrame:
    """Best-effort table cleaner for standard and multi-page statements."""
    explicit_acc_cur = infer_currency_from_account(account, default="")
    default_currency = explicit_acc_cur or infer_currency_from_tables(raw_tables, default="Unknown")
    stmt_year, stmt_month = extract_statement_year_month(raw_tables, source_file)
    is_cc = _is_credit_card_account(account, source_file, raw_tables)
    rows_out: list[dict] = []
    last_roles: dict[str, object] | None = None
    last_col_count: int | None = None
    used_split_cols = False

    for tbl in raw_tables:
        cols = [str(c).strip() for c in tbl.get("columns", [])]
        data = [list(r) for r in tbl.get("data", [])]
        if not cols and not data:
            continue

        cols, data = _drop_empty_columns(cols, data)
        if len(cols) < 3:
            continue

        if _looks_headerless(cols):
            data = [cols, *data]
            cols = [f"col_{i}" for i in range(len(cols))]

        if not data:
            continue

        # 1) Check top columns; 2) scan top 6 data rows for embedded headers; 3) carry over or guess.
        roles = _match_header_roles(cols)
        data_start_idx = 0

        if roles is None:
            for r_idx, row in enumerate(data):
                row_strs = [str(x).strip() for x in row]
                embedded = _match_header_roles(row_strs)
                if embedded is not None:
                    roles = embedded
                    data_start_idx = r_idx + 1
                    break

        if roles is not None:
            last_roles = roles
            last_col_count = len(cols)
        elif last_roles is not None and last_col_count == len(cols):
            roles = last_roles
        else:
            roles = _guess_heuristic_roles(len(cols), data, fallback_year=stmt_year)
            if roles is None:
                continue

        if roles["debit"] is not None or roles["credit"] is not None:
            used_split_cols = True

        date_cols_set: set[int] = set(roles.get("date_cols") or set())
        skip_indices = {
            idx for idx in (roles["date"], roles["debit"], roles["credit"], roles["amount"], roles["dir"], roles["balance"])
            if idx is not None
        } | date_cols_set

        for row in data[data_start_idx:]:
            row_strs = [re.sub(r"\s+", " ", str(c)).strip() for c in row]
            non_empty = [c for c in row_strs if c and c.lower() not in {"nan", "none"}]
            if not non_empty:
                continue
            # Skip merged section-banner rows (e.g. same title repeated across all columns)
            if len(non_empty) > 1 and len(set(non_empty)) == 1:
                continue
            # Skip repeated header rows inside multi-page tables
            mid_roles = _match_header_roles(row_strs)
            if mid_roles is not None:
                roles = mid_roles
                last_roles = mid_roles
                last_col_count = len(cols)
                if roles["debit"] is not None or roles["credit"] is not None:
                    used_split_cols = True
                date_cols_set = set(roles.get("date_cols") or set())
                skip_indices = {
                    idx for idx in (roles["date"], roles["debit"], roles["credit"], roles["amount"], roles["dir"], roles["balance"])
                    if idx is not None
                } | date_cols_set
                continue

            parsed_date: str | None = None
            if roles["date"] is not None and roles["date"] < len(row):
                parsed_date = parse_date_str(row[roles["date"]], fallback_year=stmt_year, statement_month=stmt_month)
            if parsed_date is None:
                for idx, cell in enumerate(row):
                    if idx == roles["balance"]:
                        continue
                    d = parse_date_str(cell, fallback_year=stmt_year, statement_month=stmt_month)
                    if d:
                        parsed_date = d
                        break

            parsed_amount: float | None = None
            has_split_cols = roles["debit"] is not None or roles["credit"] is not None
            if has_split_cols:
                debit_val = (
                    parse_amount_float(row[roles["debit"]])
                    if roles["debit"] is not None and roles["debit"] < len(row)
                    else None
                )
                credit_val = (
                    parse_amount_float(row[roles["credit"]])
                    if roles["credit"] is not None and roles["credit"] < len(row)
                    else None
                )
                if debit_val is not None and debit_val != 0:
                    parsed_amount = -abs(debit_val)
                elif credit_val is not None and credit_val != 0:
                    parsed_amount = abs(credit_val)
                elif roles["amount"] is not None and roles["amount"] < len(row):
                    parsed_amount = parse_amount_float(row[roles["amount"]])
                elif parsed_date:
                    # Scan other non-balance, non-date columns (e.g., FX rows shifted by Docling).
                    for idx, cell in enumerate(row):
                        if idx in skip_indices or idx == roles["desc"]:
                            continue
                        alt_amt = parse_amount_float(cell)
                        if alt_amt is not None and alt_amt != 0:
                            parsed_amount = alt_amt
                            break
            
            elif roles["amount"] is not None and roles["amount"] < len(row):
                parsed_amount = parse_amount_float(row[roles["amount"]])

            # Continuation description line (no date and no amount)
            if not parsed_date and parsed_amount is None:
                if rows_out:
                    cont = row_strs[roles["desc"]] if (roles["desc"] is not None and roles["desc"] < len(row_strs)) else " ".join(non_empty)
                    if cont and not any(kw in cont.lower() for kw in SUMMARY_SKIP_HINTS):
                        rows_out[-1]["description"] += " " + cont
                continue

            if not parsed_date or parsed_amount is None:
                continue

            if roles["dir"] is not None and roles["dir"] < len(row):
                dir_text = str(row[roles["dir"]]).replace(" ", "").strip().lower()
                if "不计" in dir_text:
                    joined_row = "".join(row_strs).replace(" ", "")
                    if any(k in joined_row for k in ("收益发放", "退款")):
                        parsed_amount = abs(parsed_amount)
                    else:
                        continue
                elif any(k in dir_text for k in ("支出", "借", "dr", "debit", "out")):
                    parsed_amount = -abs(parsed_amount)
                elif any(k in dir_text for k in ("收入", "贷", "cr", "credit", "in")):
                    parsed_amount = abs(parsed_amount)

            if roles["desc"] is not None and roles["desc"] < len(row):
                candidate_desc = row_strs[roles["desc"]]
                if candidate_desc and not re.fullmatch(r"[\d,.\-+%$€£¥￥()\s]+", candidate_desc):
                    desc_text = candidate_desc
                else:
                    desc_text = ""
            else:
                desc_text = ""

            if not desc_text:
                parts = []
                for idx, val in enumerate(row_strs):
                    if idx in skip_indices:
                        continue
                    if val and val.lower() not in {"nan", "none"} and not re.fullmatch(r"[\d,.\-+%$€£¥￥()\s]+", val):
                        parts.append(val)
                desc_text = " | ".join(dict.fromkeys(parts))

            if not desc_text or desc_text.lower() in {"nan", "none"}:
                continue
            if any(kw in desc_text.lower() for kw in SUMMARY_SKIP_HINTS):
                continue
            row_cur = explicit_acc_cur or _detect_row_currency(row, default_currency)
            rows_out.append(
                {
                    "date": parsed_date,
                    "month": parsed_date[:7],
                    "description": desc_text,
                    "amount": parsed_amount,
                    "currency": row_cur,
                    "account": account,
                    "source_file": source_file,
                }
            )


    if not rows_out:
        return pd.DataFrame(columns=STANDARD_COLUMNS)

    df_out = pd.DataFrame(rows_out)[STANDARD_COLUMNS]

    if is_cc and not used_split_cols and len(df_out) >= 2:
        pos_ratio = (df_out["amount"] > 0).mean()
        if pos_ratio > 0.65:
            df_out["amount"] = -df_out["amount"]

    return df_out


def load_cleaner_plugins(plugins_dir: Path | None = None) -> tuple[dict[str, CleanerFn], list[tuple[str, CleanerFn]]]:
    """Load custom account cleaners from plugins/cleaners/*.py.

    Returns (exact_account_map, prefix_rules).
    """
    exact_map: dict[str, CleanerFn] = {}
    prefix_rules: list[tuple[str, CleanerFn]] = []
    if plugins_dir is None:
        return exact_map, prefix_rules

    folder = Path(plugins_dir)
    if not folder.exists():
        return exact_map, prefix_rules

    for py_file in sorted(folder.glob("*.py")):
        if py_file.name.startswith("_"):
            continue
        spec = importlib.util.spec_from_file_location(f"mogu_cleaner_{py_file.stem}", py_file)
        if spec is None or spec.loader is None:
            continue
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        target_fn: CleanerFn | None = None
        if hasattr(module, "clean_statement") and callable(module.clean_statement):
            target_fn = module.clean_statement
        else:
            for attr in dir(module):
                if attr.startswith("clean_") and callable(getattr(module, attr)):
                    target_fn = getattr(module, attr)
                    break

        if target_fn is None:
            continue

        account_names = getattr(module, "ACCOUNT_NAMES", None)
        if isinstance(account_names, (list, tuple)):
            for acc in account_names:
                exact_map[str(acc)] = target_fn
        elif hasattr(module, "ACCOUNT_NAME"):
            exact_map[str(getattr(module, "ACCOUNT_NAME"))] = target_fn
        else:
            exact_map[py_file.stem] = target_fn

        account_prefixes = getattr(module, "ACCOUNT_PREFIXES", None)
        if isinstance(account_prefixes, (list, tuple)):
            for pref in account_prefixes:
                prefix_rules.append((str(pref).lower(), target_fn))

    return exact_map, prefix_rules

def _read_page1_text(pdf_path: Path | None) -> str:
    """Safely extract page-1 text from a PDF for content-based cleaner matching."""
    if pdf_path is None or not Path(pdf_path).exists():
        return ""
    try:
        import pypdf

        reader = pypdf.PdfReader(str(pdf_path))
        if not reader.pages:
            return ""
        return re.sub(r"\s+", " ", reader.pages[0].extract_text() or "")
    except Exception:
        return ""


def _detect_builtin_prefix(raw_tables: list[dict], source_file: str, page1_text: str) -> str | None:
    """Identify known institution plugin prefixes from table structure and page-1 header markers."""
    fname = source_file.lower()
    p1_head = page1_text[:1800].lower()
    p1_full = page1_text.lower()
    tbl_text = " ".join(
        str(cell)
        for tbl in raw_tables[:4]
        for cell in list(tbl.get("columns", [])) + [c for r in tbl.get("data", [])[:6] for c in r]
    ).lower()

    if (
        ("收/支" in tbl_text and ("交易对方" in tbl_text or "商品说明" in tbl_text))
        or ("支付宝" in p1_head and ("交易流水" in p1_head or "alipay" in p1_full))
        or "alipay" in fname
    ):
        return "alipay_"

    if (
        ("incoming" in tbl_text and "outgoing" in tbl_text and "description" in tbl_text)
        or "wise.com" in p1_full
        or "transferwise" in p1_full
        or "wise" in re.split(r"[\W_]+", fname)
    ):
        return "wise_"

    if (
        "fidelity.com" in p1_head
        or "fidelity brokerage" in p1_head
        or "fidelity investments" in p1_head
        or ("core fund" in tbl_text and "settlement" in tbl_text)
        or "fidelity" in fname
    ):
        return "fidelity_"

    if (
        "americanexpress.com" in p1_full
        or "american express national bank" in p1_head
        or "american express bank" in p1_head
        or "american express centurion" in p1_head
        or ("american express" in p1_head and any(k in p1_head for k in ("statement", "account summary", "high yield savings", "member since")))
        or ("interest credited this period" in tbl_text and "american express" in p1_full)
        or "amex" in fname
    ):
        return "amex_"

    if (
        "capitalone.com" in p1_full
        or "capital one bank" in p1_head
        or "capital one, n.a." in p1_head
        or "capital one 360" in p1_head
        or ("capital one" in p1_head and any(k in p1_head for k in ("statement", "savor", "quicksilver", "venture", "360 performance")))
        or "capital one" in fname
        or "capitalone" in fname
    ):
        return "capital one_"

    if (
        "chase.com" in p1_full
        or "jpmorgan chase" in p1_head
        or "jpmorganchase" in p1_full
        or any(k in p1_head for k in ("chase sapphire", "chase freedom", "chase total checking", "chase checking"))
        or "chase" in re.split(r"[\W_]+", fname)
    ):
        return "chase_"

    return None

_OPEN_BAL_HINTS = (
    "opening balance",
    "beginning balance",
    "previous balance",
    "balance last statement",
    "prior balance",
    "期初余额",
    "上期余额",
)
_CLOSE_BAL_HINTS = (
    "closing balance",
    "ending balance",
    "new balance",
    "current balance",
    "期末余额",
    "本期余额",
)


def _extract_labeled_balance(raw_tables: list[dict], hints: tuple[str, ...], pick_last: bool = False) -> float | None:
    """Find a balance number associated with a summary label in extracted tables."""
    matches: list[float] = []
    for tbl in raw_tables:
        cols = [str(c).strip() for c in tbl.get("columns", [])]
        # Handle headers where Docling merged balance into column text (e.g. 'BEGINNING BALANCE.$1,234.56')
        for c in cols:
            low = c.lower()
            if any(h in low for h in hints):
                val = parse_amount_float(c.split(".")[-1] if "." in c else c)
                if val is not None:
                    matches.append(val)

        for row in tbl.get("data", []):
            row_strs = [re.sub(r"\s+", " ", str(x)).strip() for x in row]
            for idx, cell in enumerate(row_strs):
                low = cell.lower()
                if any(h in low for h in hints):
                    # Scan cells to the right of the label on the same row
                    for right_cell in row_strs[idx + 1 :]:
                        val = parse_amount_float(right_cell)
                        if val is not None:
                            matches.append(val)
                            break
    if not matches:
        return None
    return matches[-1] if pick_last else matches[0]


def reconcile_statement_tables(
    raw_tables: list[dict],
    df_clean: pd.DataFrame,
    account: str,
    source_file: str,
) -> dict:
    """Compare extracted net transaction sum against Opening/Closing balances when available."""
    rows_count = len(df_clean)
    actual_net = round(float(df_clean["amount"].sum()), 2) if not df_clean.empty else 0.0

    open_bal = _extract_labeled_balance(raw_tables, _OPEN_BAL_HINTS, pick_last=False)
    close_bal = _extract_labeled_balance(raw_tables, _CLOSE_BAL_HINTS, pick_last=True)

    if open_bal is None or close_bal is None:
        return {
            "account": account,
            "source_file": source_file,
            "rows": rows_count,
            "actual_net": actual_net,
            "expected_net": None,
            "diff": None,
            "status": "N/A",
            "detail": "No Opening/Closing balance summary in extracted tables",
        }

    is_cc = _is_credit_card_account(account, source_file, raw_tables)
    # On credit cards, charges are inverted to negative in our ledger:
    # New Balance = Previous Balance + Charges - Payments  =>  Payments - Charges = Previous - New
    expected_net = round(open_bal - close_bal, 2) if is_cc else round(close_bal - open_bal, 2)
    diff = round(actual_net - expected_net, 2)
    balanced = abs(diff) <= 0.02

    return {
        "account": account,
        "source_file": source_file,
        "rows": rows_count,
        "actual_net": actual_net,
        "expected_net": expected_net,
        "diff": diff,
        "status": "Balanced" if balanced else "Mismatch",
        "detail": (
            f"Matched (Open {open_bal:,.2f} -> Close {close_bal:,.2f})"
            if balanced
            else f"Diff {diff:+.2f} (Extracted {actual_net:+,.2f} vs Expected {expected_net:+,.2f})"
        ),
    }

def clean_account_cache(
    cache_dir: Path,
    account_name: str,
    cleaner_fn: CleanerFn | None = None,
    raw_dir: Path | None = None,
    log_fn: LogCallback | None = None,
    reconcile_out: list[dict] | None = None,
    prefix_rules: list[tuple[str, CleanerFn]] | None = None,
) -> pd.DataFrame:
    """Clean cached JSON files for a single account into a standardized DataFrame."""
    acc_cache_dir = Path(cache_dir) / account_name
    if not acc_cache_dir.exists():
        return pd.DataFrame(columns=STANDARD_COLUMNS)

    prefix_lookup = dict(prefix_rules or [])
    frames: list[pd.DataFrame] = []

    for jf in sorted(acc_cache_dir.glob("*.json")):
        source_pdf_name = f"{jf.stem}.pdf"
        expected_pdf = (Path(raw_dir) / account_name / source_pdf_name) if raw_dir is not None else None
        if expected_pdf is not None and not expected_pdf.exists():
            _emit(f"  [SKIP] Orphaned cache {account_name}/{jf.name} (PDF missing in raw/)", log_fn)
            continue

        with open(jf, "r", encoding="utf-8") as f:
            raw_tables = json.load(f)

        file_cleaner = cleaner_fn
        if file_cleaner is None and prefix_lookup:
            page1_text = _read_page1_text(expected_pdf)
            matched_pref = _detect_builtin_prefix(raw_tables, source_pdf_name, page1_text)
            if matched_pref and matched_pref in prefix_lookup:
                file_cleaner = prefix_lookup[matched_pref]
                _emit(
                    f"  [AUTO] Matched '{matched_pref.rstrip('_')}' cleaner for {account_name}/{source_pdf_name}",
                    log_fn,
                )

        active_cleaner = file_cleaner or generic_fallback_cleaner
        df_clean = active_cleaner(raw_tables, source_pdf_name, account_name)
        norm_df = pd.DataFrame(columns=STANDARD_COLUMNS)
        if df_clean is not None and not df_clean.empty:
            df_clean = df_clean.copy()
            df_clean["account"] = account_name
            df_clean["source_file"] = source_pdf_name
            if "month" not in df_clean.columns and "date" in df_clean.columns:
                df_clean["month"] = df_clean["date"].astype(str).str.slice(0, 7)
            norm_df = df_clean[STANDARD_COLUMNS].copy()
            norm_df["amount"] = pd.to_numeric(norm_df["amount"], errors="coerce")
            norm_df = norm_df.dropna(subset=["amount"]).reset_index(drop=True)
            frames.append(norm_df)
            _emit(f"  [CLEAN] {account_name}/{source_pdf_name}: {len(norm_df)} rows", log_fn)
            if df_clean.attrs.get("clean_note"):
                _emit(f"    [INFO] {df_clean.attrs['clean_note']}", log_fn)

        if reconcile_out is not None:
            rec = reconcile_statement_tables(raw_tables, norm_df, account_name, source_pdf_name)
            reconcile_out.append(rec)
            if rec["status"] == "Balanced":
                _emit(f"  [RECON] OK {account_name}/{source_pdf_name}: {rec['detail']}", log_fn)
            elif rec["status"] == "Mismatch":
                _emit(f"  [WARN] Balance mismatch {account_name}/{source_pdf_name}: {rec['detail']}", log_fn)

    if not frames:
        return pd.DataFrame(columns=STANDARD_COLUMNS)

    return pd.concat(frames, ignore_index=True)


def clean_all_accounts_with_report(
    cache_dir: Path,
    plugins_dir: Path | None = None,
    output_dir: Path | None = None,
    raw_dir: Path | None = None,
    log_fn: LogCallback | None = None,
) -> tuple[pd.DataFrame, dict[str, pd.DataFrame], list[dict]]:
    """Clean all cached accounts and return (merged_df, account_frames, reconciliation_report)."""
    cache_path = Path(cache_dir)
    exact_map, prefix_rules = load_cleaner_plugins(plugins_dir)
    account_frames: dict[str, pd.DataFrame] = {}
    all_parts: list[pd.DataFrame] = []
    recon_report: list[dict] = []

    if not cache_path.exists():
        _emit(f"[WARN] Cache folder not found: {cache_path}", log_fn)
        return pd.DataFrame(columns=STANDARD_COLUMNS), account_frames, recon_report

    if output_dir is not None:
        Path(output_dir).mkdir(parents=True, exist_ok=True)

    for acc_dir in sorted(cache_path.iterdir()):
        if not acc_dir.is_dir():
            continue
        account_name = acc_dir.name
        cleaner_fn = exact_map.get(account_name)
        if cleaner_fn is None:
            low_name = account_name.lower()
            for pref, fn in prefix_rules:
                if low_name.startswith(pref):
                    cleaner_fn = fn
                    break
        df_acc = clean_account_cache(
            cache_dir=cache_path,
            account_name=account_name,
            cleaner_fn=cleaner_fn,
            raw_dir=raw_dir,
            log_fn=log_fn,
            prefix_rules=prefix_rules,
            reconcile_out=recon_report,
        )
        account_frames[account_name] = df_acc
        if not df_acc.empty:
            all_parts.append(df_acc)
            if output_dir is not None:
                df_acc.to_csv(Path(output_dir) / f"{account_name}_cleaned.csv", index=False, encoding="utf-8-sig")

    if not all_parts:
        return pd.DataFrame(columns=STANDARD_COLUMNS), account_frames, recon_report

    merged_all = pd.concat(all_parts, ignore_index=True)
    merged_all = merged_all.sort_values(by=["date", "account"], ascending=[False, True]).reset_index(drop=True)

    dup_mask = merged_all.duplicated(subset=["account", "date", "description", "amount"], keep=False)
    if dup_mask.any():
        dup_groups = merged_all[dup_mask].groupby(["account", "date", "description", "amount"], dropna=False)
        cross_file_pairs: dict[tuple[str, str], int] = {}
        for (acc_val, _, _, _), grp in dup_groups:
            if grp["source_file"].nunique() > 1:
                files = ", ".join(sorted(grp["source_file"].astype(str).unique()))
                cross_file_pairs[(acc_val, files)] = cross_file_pairs.get((acc_val, files), 0) + 1
        for (acc_val, files), cnt in cross_file_pairs.items():
            _emit(f"[WARN] {cnt} possible duplicate row(s) in {acc_val} across files: {files}", log_fn)

    if output_dir is not None:
        merged_all.to_csv(Path(output_dir) / "all_transactions_cleaned.csv", index=False, encoding="utf-8-sig")

    _emit(f"[DONE] Cleaned {len(merged_all)} total transactions across {len(all_parts)} accounts.", log_fn)
    return merged_all, account_frames, recon_report


def clean_all_accounts(
    cache_dir: Path,
    plugins_dir: Path | None = None,
    output_dir: Path | None = None,
    raw_dir: Path | None = None,
    log_fn: LogCallback | None = None,
) -> tuple[pd.DataFrame, dict[str, pd.DataFrame]]:
    """Backwards-compatible wrapper returning (merged_df, account_frames)."""
    merged_all, account_frames, _ = clean_all_accounts_with_report(
        cache_dir=cache_dir,
        plugins_dir=plugins_dir,
        output_dir=output_dir,
        raw_dir=raw_dir,
        log_fn=log_fn,
    )
    return merged_all, account_frames