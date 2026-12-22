"""Format-preserving redaction for cached statement tables and safe AI prompt exports."""

from __future__ import annotations

import importlib.util
import json
import random
import re
from pathlib import Path
from typing import Callable

import pandas as pd

from core.categorizer import DEFAULT_CATEGORY_SCHEMA

PAT_HAS_CN = re.compile(r"[\u4e00-\u9fff]")
PAT_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:[\s\-]?[A-Z0-9]{2,4}){3,7}\b(?!\S)")
PAT_NAME_CN_LABEL = re.compile(
    r"((?:户名|姓名|持卡人|收款人|付款人|对方户名|开户名|客户姓名)\s*[:：]\s*)[\u4e00-\u9fff·]{2,5}"
)
PAT_ADDR_CN = re.compile(
    r"(?:[\u4e00-\u9fff]{2,6}(?:省|自治区|市|州|盟))?"
    r"(?:[\u4e00-\u9fff]{2,6}(?:市|区|县|旗|镇|乡))?"
    r"[\u4e00-\u9fffA-Za-z0-9\-]{2,20}(?:路|街|大道|巷|弄|胡同|村|社区|园区|小区|花园|大厦|广场|中心)"
    r"(?:[\u4e00-\u9fffA-Za-z0-9\-\s]{0,12}(?:号|栋|幢|座|楼|单元|室|层|期|弄))+"
)
PAT_ID_CN = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
PAT_PHONE_CN = re.compile(r"(?<!\d)1[3-9]\d[\s\-]?\d{4}[\s\-]?\d{4}(?!\d)")
PAT_PHONE_NA = re.compile(r"(?<!\d)(?:\+?1[\s.\-]?)?(?:\(\d{3}\)|\d{3})[\s.\-]\d{3}[\s.\-]\d{4}(?!\d)")
PAT_SSN_US = re.compile(r"(?<!\d)(?!000|666|9\d{2})\d{3}[\s\-](?!00)\d{2}[\s\-](?!0000)\d{4}(?!\d)")
PAT_SIN_CA = re.compile(r"(?<!\d)\d{3}[\s\-]\d{3}[\s\-]\d{3}(?!\d)")
PAT_POSTAL_CA = re.compile(r"\b[ABCEGHJ-NPRSTVXY]\d[ABCEGHJ-NPRSTV-Z][\s\-]\d[ABCEGHJ-NPRSTV-Z]\d\b", re.IGNORECASE)
PAT_ACCT_HYPHEN = re.compile(r"(?<!\d)(?!19\d{2}[\-]|20\d{2}[\-])\d{4,6}[\-]\d{3,6}(?:[\-]\d{3,6})?(?!\d)")
PAT_ADDR_NA = re.compile(
    r"\b\d{1,5}\s+(?:[A-Za-z0-9.]+\s+){1,4}"
    r"(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Drive|Dr|Lane|Ln|Court|Ct|Way|Place|Pl|Crescent|Cres|Terrace|Ter)\b\.?"
    r"(?:\s+(?:N|S|E|W|NE|NW|SE|SW|Apt|Suite|Ste|Unit)\s*[A-Za-z0-9\-]*)?",
    re.IGNORECASE,
)
PAT_MASKED_CARD = re.compile(r"(?<!\d)\d{4,6}\*{3,}\d{4}(?!\d)")
PAT_CARD_LAST4 = re.compile(r"(?:#|x{4}|\*{4}|尾号\s*)\s*\d{4}(?!\d)", re.IGNORECASE)
PAT_STORE_CODE = re.compile(r"(?:#\s*|\bNo\.?\s*)\d{2,4}(?!\d)", re.IGNORECASE)
PAT_4DIGIT_CODE = re.compile(r"(?<![\d.])(?!19\d{2}(?!\d)|20[0-3]\d(?!\d))\d{4}(?!\d)")
PAT_LONG_NUM = re.compile(r"(?<![\d.])\d{5,}(?!\d)")

_CUR_SYM = r"(?:S\$|US\$|HK\$|A\$|C\$|CA\$|CAD|RMB|CNY|USD|EUR|GBP|[$€£¥￥])"
_NUM_DOT = r"(?:\d{1,3}(?:,\d{3})+|\d+)"
_NUM_COMMA_DEC = r"(?:\d{1,3}(?:\.\d{3})+|\d+)"

PAT_EMBEDDED_AMOUNT = re.compile(
    rf"(?:{_CUR_SYM}\s*[+\-]?\s*(?:{_NUM_COMMA_DEC},\d{{2}}|{_NUM_DOT}(?:\.\d{{1,2}})?)(?!\d)|"
    rf"[+\-]?\s*(?:{_NUM_COMMA_DEC},\d{{2}}|{_NUM_DOT}\.\d{{2}})(?![\d.])|"
    rf"[+\-]?\s*(?:{_NUM_COMMA_DEC},\d{{2}}|{_NUM_DOT}(?:\.\d{{1,2}})?)\s*(?:{_CUR_SYM}|元)|"
    rf"(?<!\d)\d+(?:\.\d{{1,2}})?\s*(?:USD|EUR|CNY|RMB|GBP|CAD|HKD)\b)",
    re.IGNORECASE,
)
PAT_ALPHANUM_CODE = re.compile(
    r"(?<![A-Za-z0-9_\-])(?=(?:[A-Za-z_\-]*\d){2,})(?=[A-Za-z0-9_\-]*[A-Za-z])[A-Za-z0-9_\-]{6,}(?![A-Za-z0-9_\-])"
)
PAT_DATE = re.compile(
    r"^(?:"
    r"[A-Za-z]{3,9}\.?\s+\d{1,2}(?:,?\s+\d{2,4})?|"
    r"\d{1,2}[\s/\-\.][A-Za-z]{3,9}(?:[\s/\-\.]\d{2,4})?|"
    r"\d{4}[\-/\.年]\d{1,2}[\-/\.月]\d{1,2}日?(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?|"
    r"\d{1,2}[\-/月]\d{1,2}日?(?:[\-/]\d{2,4})?|"
    r"\d{1,2}\.\d{1,2}\.\d{2,4}|"
    r"(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])"
    r")$",
    re.IGNORECASE,
)
PAT_AMOUNT = re.compile(
    rf"^[+\-]?\s*(?:{_CUR_SYM}\s*)?"
    rf"(?:{_NUM_DOT}\.\d{{1,4}}|{_NUM_COMMA_DEC},\d{{2}})"
    rf"(?:\s*(?:{_CUR_SYM}|CR|DR))?$",
    re.IGNORECASE,
)

TRANSFER_HINTS = (
    "transfer to",
    "transfer from",
    "transferred to",
    "paid to",
    "sent to",
    "received from",
    "received money from",
    "zelle to",
    "zelle from",
    "venmo to",
    "venmo from",
    "paypal to",
    "e-transfer",
    "转账",
    "红包",
    "汇款",
    "aa收款",
    "群收款",
    "亲情卡",
    "二维码收款",
)

DEFAULT_EXACT_HEADERS = {
    "date",
    "posting date",
    "transaction date",
    "description",
    "merchant",
    "amount",
    "debit",
    "credit",
    "balance",
    "total",
    "日期",
    "交易日期",
    "交易时间",
    "摘要",
    "收/支",
    "交易收支",
    "交易对方",
    "商品说明",
    "交易说明",
    "收/付款方式",
    "付款方式",
    "支付方式",
    "金额",
    "借方",
    "贷方",
    "余额",
    "交易类型",
    "当前状态",
    "交易订单号",
    "商家订单号",
    "交易单号",
    "商户单号",
}

MaskPluginFn = Callable[[str], str]


def load_masking_config(config_path: Path | None = None) -> dict:
    """Load masking configuration from JSON, falling back to safe defaults."""
    defaults = {
        "names_to_hide": [],
        "keep_headers": sorted(DEFAULT_EXACT_HEADERS),
        "extra_regex": [],
        "mask_amount": True,
        "keep_chars_en": 3,
        "keep_chars_cn": 2,
        "head_rows": 6,
        "tail_rows": 3,
        "samples_per_account": 2,
    }
    if config_path is None:
        return defaults
    path = Path(config_path)
    if not path.exists():
        return defaults
    try:
        with open(path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        merged = defaults.copy()
        if isinstance(loaded, dict):
            merged.update(loaded)
        return merged
    except Exception:
        return defaults


def save_masking_config(config: dict, config_path: Path) -> None:
    """Persist masking configuration to JSON."""
    path = Path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)


def load_masker_plugins(plugins_dir: Path | None = None) -> list[MaskPluginFn]:
    """Load optional custom masking functions from plugins/maskers/*.py."""
    if plugins_dir is None:
        return []
    folder = Path(plugins_dir)
    if not folder.exists():
        return []

    hooks: list[MaskPluginFn] = []
    for py_file in sorted(folder.glob("*.py")):
        if py_file.name.startswith("_"):
            continue
        spec = importlib.util.spec_from_file_location(f"mogu_masker_{py_file.stem}", py_file)
        if spec is None or spec.loader is None:
            continue
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for attr_name in dir(module):
            if attr_name.startswith("mask_") and callable(getattr(module, attr_name)):
                hooks.append(getattr(module, attr_name))
    return hooks


def _scramble_digits_keep_zero(text: str) -> str:
    """Replace non-zero decimal amounts with random digits while preserving format."""
    def _replace_match(match: re.Match) -> str:
        token = match.group(0)
        if re.fullmatch(r"0+[.,]0+", token):
            return token
        return re.sub(r"\d", lambda _: str(random.randint(1, 9)), token)

    return re.sub(
        r"(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{1,4}|(?:\d{1,3}(?:\.\d{3})+|\d+),\d{2}",
        _replace_match,
        text,
    )


def basic_pii_mask(
    text: str,
    names_to_hide: list[str] | None = None,
    extra_regex: list[str] | None = None,
    plugin_hooks: list[MaskPluginFn] | None = None,
) -> str:
    """Redact personal identifiers while keeping general merchant/layout tokens readable."""
    result = str(text)

    for name in names_to_hide or []:
        clean_name = str(name).strip()
        if clean_name:
            placeholder = "[NAME_CN]" if PAT_HAS_CN.search(clean_name) else "[NAME_EN]"
            result = re.sub(re.escape(clean_name), placeholder, result, flags=re.IGNORECASE)

    for hook in plugin_hooks or []:
        try:
            result = hook(result)
        except Exception:
            continue

    result = PAT_NAME_CN_LABEL.sub(r"\1[NAME_CN]", result)
    result = PAT_IBAN.sub("[IBAN]", result)
    result = PAT_ID_CN.sub("[ID_CN]", result)
    result = PAT_PHONE_CN.sub("[PHONE_CN]", result)
    result = PAT_PHONE_NA.sub("[PHONE_NA]", result)
    result = PAT_SSN_US.sub("[SSN_US]", result)
    result = PAT_SIN_CA.sub("[SIN_CA]", result)
    result = PAT_MASKED_CARD.sub("[CARD_MASKED]", result)
    result = PAT_CARD_LAST4.sub("[CARD_LAST4]", result)
    result = re.sub(r"[\w.\-+%]+@[\w.\-]+\.\w+", "[EMAIL]", result)
    result = PAT_ADDR_CN.sub("[ADDR_CN]", result)
    result = PAT_ADDR_NA.sub("[ADDR_NA]", result)
    result = PAT_POSTAL_CA.sub("[POSTAL_CA]", result)
    result = PAT_ACCT_HYPHEN.sub("[ACCT_NO]", result)
    result = PAT_LONG_NUM.sub("999999", result)

    for pattern in extra_regex or []:
        pat_str = str(pattern).strip()
        if not pat_str:
            continue
        try:
            result = re.sub(pat_str, "[CUSTOM_MASKED]", result, flags=re.IGNORECASE)
        except re.error:
            continue

    return result


def mask_cell(
    value: object,
    config: dict | None = None,
    plugin_hooks: list[MaskPluginFn] | None = None,
    mode: str = "strict",
) -> str:
    """Redact a cell value.

    mode='strict': masks PII and truncates words ('SUP___102') for table structure previews.
    mode='semantic': masks PII, embedded amounts, and reference codes while keeping merchant words.
    """
    cfg = config or load_masking_config()
    normalized = re.sub(r"\s+", " ", str(value)).strip()
    if not normalized or normalized.lower() == "nan":
        return normalized

    if PAT_DATE.match(normalized):
        return normalized

    if PAT_AMOUNT.match(normalized):
        if mode == "semantic":
            return "[AMOUNT]"
        if cfg.get("mask_amount", True):
            return _scramble_digits_keep_zero(normalized)
        return normalized

    exact_headers = {str(h).strip().lower() for h in cfg.get("keep_headers", []) if str(h).strip()}
    if normalized.lower() in exact_headers:
        return normalized

    masked = basic_pii_mask(
        normalized,
        names_to_hide=cfg.get("names_to_hide", []),
        extra_regex=cfg.get("extra_regex", []),
        plugin_hooks=plugin_hooks,
    )

    if mode == "semantic":
        semantic_text = PAT_EMBEDDED_AMOUNT.sub("[AMOUNT]", masked)
        semantic_text = PAT_ALPHANUM_CODE.sub("[CODE]", semantic_text)
        semantic_text = PAT_STORE_CODE.sub("#***", semantic_text)
        semantic_text = PAT_4DIGIT_CODE.sub("****", semantic_text)
        return semantic_text

    if masked.startswith("[") and masked.endswith("]"):
        return masked

    has_cn = bool(PAT_HAS_CN.search(masked))
    keep_n = int(cfg.get("keep_chars_cn", 2) if has_cn else cfg.get("keep_chars_en", 3))

    if len(masked) > keep_n * 2:
        return masked[:keep_n] + ("_" * (len(masked) - keep_n * 2)) + masked[-keep_n:]
    if has_cn and len(masked) == 2:
        return masked[0] + "_"
    return masked


def table_to_masked_md(
    columns: list[str],
    data: list[list[object]],
    head_rows: int = 6,
    tail_rows: int = 3,
    config: dict | None = None,
    plugin_hooks: list[MaskPluginFn] | None = None,
) -> str:
    """Convert a cached table into a sampled, privacy-masked Markdown table."""
    cfg = config or load_masking_config()
    masked_cols = [
        mask_cell(col, config=cfg, plugin_hooks=plugin_hooks, mode="strict").replace("|", "\\|")
        for col in columns
    ]
    num_cols = max(len(masked_cols), 1)

    if len(data) > head_rows + tail_rows:
        sampled = list(data[:head_rows]) + [["..."] * num_cols] + list(data[-tail_rows:])
    else:
        sampled = list(data)

    header_line = "| " + " | ".join(masked_cols) + " |"
    divider_line = "| " + " | ".join(["---"] * num_cols) + " |"
    body_lines: list[str] = []

    for row in sampled:
        if all(str(cell) == "..." for cell in row):
            cells = ["..."] * num_cols
        else:
            cells = [
                mask_cell(cell, config=cfg, plugin_hooks=plugin_hooks, mode="strict").replace("|", "\\|")
                for cell in row
            ]
        body_lines.append("| " + " | ".join(cells) + " |")

    return "\n".join([header_line, divider_line, *body_lines])


def build_account_sample_md(
    account_name: str,
    file_name: str,
    raw_tables: list[dict],
    head_rows: int = 6,
    tail_rows: int = 3,
    config: dict | None = None,
    plugin_hooks: list[MaskPluginFn] | None = None,
) -> str:
    """Build a Markdown section for all tables inside one cached statement file."""
    cfg = config or load_masking_config()
    blocks: list[str] = [f"\n## Account: `{account_name}` | File: `{file_name}`\n"]

    if not raw_tables:
        blocks.append("_No tables extracted in this file._\n")
        return "\n".join(blocks)

    for idx, table in enumerate(raw_tables):
        rows_data = table.get("data", [])
        cols_data = table.get("columns", [])
        blocks.append(f"### Table {idx} (`{len(rows_data)} rows x {len(cols_data)} cols`)\n")
        blocks.append(
            table_to_masked_md(
                columns=cols_data,
                data=rows_data,
                head_rows=head_rows,
                tail_rows=tail_rows,
                config=cfg,
                plugin_hooks=plugin_hooks,
            )
        )
        blocks.append("")

    return "\n".join(blocks)


def export_masked_samples(
    cache_dir: Path,
    output_md: Path,
    account_filter: str | None = None,
    samples_per_account: int = 2,
    head_rows: int = 6,
    tail_rows: int = 3,
    seed: int | None = 42,
    config: dict | None = None,
    plugins_dir: Path | None = None,
) -> tuple[int, str]:
    """Sample cached JSON files per account, redact them, and write a Markdown bundle."""
    cfg = config or load_masking_config()
    hooks = load_masker_plugins(plugins_dir)
    cache_path = Path(cache_dir)
    out_path = Path(output_md)

    if seed is not None:
        random.seed(seed)

    if not cache_path.exists():
        return 0, "# Safe Masked Samples\n\n_Cache folder not found._\n"

    if account_filter and account_filter != "All Accounts":
        target_dirs = [cache_path / account_filter] if (cache_path / account_filter).is_dir() else []
    else:
        target_dirs = sorted(p for p in cache_path.iterdir() if p.is_dir())

    sections: list[str] = ["# Safe Masked Statement Samples\n"]
    exported_count = 0

    for acc_dir in target_dirs:
        json_files = sorted(acc_dir.glob("*.json"))
        if not json_files:
            continue

        pick_n = min(max(samples_per_account, 1), len(json_files))
        chosen_files = sorted(random.sample(json_files, pick_n))

        for jf in chosen_files:
            with open(jf, "r", encoding="utf-8") as f:
                raw_tables = json.load(f)
            sections.append(
                build_account_sample_md(
                    account_name=acc_dir.name,
                    file_name=jf.name,
                    raw_tables=raw_tables,
                    head_rows=head_rows,
                    tail_rows=tail_rows,
                    config=cfg,
                    plugin_hooks=hooks,
                )
            )
            sections.append("---\n")
            exported_count += 1

    markdown_text = "\n".join(sections)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(markdown_text, encoding="utf-8")
    return exported_count, markdown_text


def _is_transfer_description(text: str) -> bool:
    """Match transfer keywords using word boundaries for ASCII and substring for CJK."""
    low = text.lower()
    for kw in TRANSFER_HINTS:
        if re.search(r"[\u4e00-\u9fff]", kw):
            if kw in low:
                return True
        elif re.search(rf"\b{re.escape(kw)}\b", low):
            return True
    return False


def extract_uncategorized_merchants_with_stats(
    csv_path: Path,
    config: dict | None = None,
    exclude_transfers: bool = True,
    limit: int = 80,
    plugins_dir: Path | None = None,
) -> tuple[list[str], dict]:
    """Extract deduplicated, semantically masked descriptions and return filtering stats."""
    path = Path(csv_path)
    stats = {
        "total_rows": 0,
        "already_categorized": 0,
        "excluded_transfers": 0,
        "duplicates_collapsed": 0,
        "used_all_fallback": False,
        "extracted": 0,
    }
    if not path.exists():
        return [], stats

    df = pd.read_csv(path, encoding="utf-8-sig").fillna("")
    stats["total_rows"] = len(df)
    if df.empty or "description" not in df.columns:
        return [], stats

    working = df.copy()
    if exclude_transfers and "category" in working.columns:
        is_tr_cat = working["category"].astype(str).str.strip().str.lower() == "transfers"
        stats["excluded_transfers"] += int(is_tr_cat.sum())
        working = working[~is_tr_cat]

    if "category" in working.columns:
        uncat_mask = working["category"].astype(str).str.strip().isin(["", "Other", "Uncategorized"])
        target = working[uncat_mask]
        if target.empty:
            target = working
            stats["used_all_fallback"] = True
        else:
            stats["already_categorized"] = int((~uncat_mask).sum())
    else:
        target = working

    cfg = config or load_masking_config()
    hooks = load_masker_plugins(plugins_dir)
    seen: set[str] = set()
    results: list[str] = []

    for desc in target["description"].astype(str):
        raw_desc = desc.strip()
        if not raw_desc:
            continue
        if exclude_transfers and _is_transfer_description(raw_desc):
            stats["excluded_transfers"] += 1
            continue
        masked_desc = mask_cell(raw_desc, config=cfg, plugin_hooks=hooks, mode="semantic")
        if not masked_desc:
            continue
        if masked_desc in seen:
            stats["duplicates_collapsed"] += 1
            continue
        seen.add(masked_desc)
        results.append(masked_desc)
        if len(results) >= limit:
            break

    stats["extracted"] = len(results)
    return results, stats


def extract_uncategorized_merchants(
    csv_path: Path,
    config: dict | None = None,
    exclude_transfers: bool = True,
    limit: int = 80,
    plugins_dir: Path | None = None,
) -> list[str]:
    """Extract deduplicated, semantically masked descriptions for AI rule generation."""
    results, _ = extract_uncategorized_merchants_with_stats(
        csv_path=csv_path,
        config=config,
        exclude_transfers=exclude_transfers,
        limit=limit,
        plugins_dir=plugins_dir,
    )
    return results


def export_cleaned_budget_md(
    csv_path: Path,
    config: dict | None = None,
    mask_amount: bool = True,
    max_rows: int = 120,
    plugins_dir: Path | None = None,
) -> str:
    """Export a privacy-safe Markdown summary of cleaned transactions for AI budgeting."""
    path = Path(csv_path)
    if not path.exists():
        return "_No cleaned ledger found yet. Run Start Tidying on Page 2 first._"

    df = pd.read_csv(path, encoding="utf-8-sig").fillna("")
    if df.empty:
        return "_Cleaned ledger is empty._"

    cfg = dict(config or load_masking_config())
    cfg["mask_amount"] = mask_amount
    hooks = load_masker_plugins(plugins_dir)

    account_alias_map: dict[str, str] = {}
    if "account" in df.columns:
        for idx, acc in enumerate(sorted(df["account"].astype(str).unique()), start=1):
            account_alias_map[acc] = f"Account_{idx}"

    subset = df.head(max_rows)
    headers = ["Date", "Description (Masked)", "Amount", "Currency", "Category", "Subcategory", "Account"]
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]

    for _, row in subset.iterrows():
        date_val = str(row.get("date", ""))
        desc_val = mask_cell(
            row.get("description", ""),
            config=cfg,
            plugin_hooks=hooks,
            mode="semantic",
        ).replace("|", "\\|")
        amt_raw = str(row.get("amount", ""))
        amt_val = _scramble_digits_keep_zero(amt_raw) if mask_amount else amt_raw
        cur_val = str(row.get("currency", ""))
        cat_val = str(row.get("category", "Other"))
        sub_val = str(row.get("subcategory", "Uncategorized"))
        acc_val = account_alias_map.get(str(row.get("account", "")), "Account")
        lines.append(f"| {date_val} | {desc_val} | {amt_val} | {cur_val} | {cat_val} | {sub_val} | {acc_val} |")

    if len(df) > max_rows:
        lines.append(f"\n_Showing first {max_rows} of {len(df)} rows._")
    return "\n".join(lines)


def build_ai_rule_prompt(merchants_text: str) -> str:
    """Build a privacy-safe prompt instructing an external AI to return JSON rules."""
    schema_lines = "\n".join(
        f"- {cat}: {', '.join(subs)}" for cat, subs in DEFAULT_CATEGORY_SCHEMA.items()
    )
    return (
        "Below is a list of privacy-masked transaction descriptions. Placeholders such as "
        "[AMOUNT], [CODE], [NAME_EN], [NAME_CN], [ALIPAY_ID], [ORDER_NO], [CARD_LAST4], "
        "[CARD_MASKED], [EMAIL], [IBAN], [ID_CN], [PHONE_CN], [PHONE_NA], [ADDR_CN], [ADDR_NA], "
        "[POSTAL_CA], [SSN_US], [SIN_CA], [ACCT_NO], [CUSTOM_MASKED], #***, ****, or 999999 "
        "replace private details.\n\n"
        "Instructions:\n"
        "1. For each recognizable merchant or service, extract a clean, reusable keyword "
        "(use lowercase for English; keep Chinese characters as-is).\n"
        "2. DO NOT include placeholders ([...], 999999, ****, #***), store numbers, "
        "field separators ('|'), or generic payment methods (e.g. 花呗, 余额宝, 信用卡, 借记卡) in 'pattern'.\n"
        "3. Pick the best matching category and subcategory from this schema:\n"
        f"{schema_lines}\n"
        "4. Return ONLY a valid JSON array matching this schema (no extra commentary):\n"
        '[{"pattern": "...", "mode": "Simple", "category": "...", "subcategory": "..."}]\n\n'
        "Descriptions:\n"
        f"{merchants_text.strip()}"
    )