"""Categorize cleaned transactions using Simple/Regex rules and user overrides."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Callable

import pandas as pd

DEFAULT_CATEGORY_SCHEMA: dict[str, list[str]] = {
    "Food": ["Groceries", "Dining Out", "Coffee & Snacks", "Delivery"],
    "Housing": ["Rent & Mortgage", "Utilities & Internet", "Home & Daily"],
    "Transport": ["Public Transit", "Rideshare & Taxi", "Flights & Hotels", "Gas & Parking"],
    "Shopping": ["Electronics & Goods", "Clothing", "Subscriptions", "Entertainment"],
    "Health": ["Medical & Pharmacy", "Insurance & Social Security", "Fitness"],
    "Income": ["Salary & Payroll", "Interest & Dividends", "Cashback & Refunds", "Other Income"],
    "Transfers": ["Credit Card Payment", "Account Transfer", "Investment"],
    "Other": ["Uncategorized"],
}

DEFAULT_CATEGORY_RULES: list[dict] = [
    {
        "id": 1,
        "pattern": "supermarket, grocery, market, 超市",
        "mode": "Simple",
        "category": "Food",
        "subcategory": "Groceries",
    },
    {
        "id": 2,
        "pattern": "metro, transit, rail, flight",
        "mode": "Simple",
        "category": "Transport",
        "subcategory": "Public Transit",
    },
    {
        "id": 3,
        "pattern": "payroll|salary|代发工资",
        "mode": "Regex",
        "category": "Income",
        "subcategory": "Salary & Payroll",
    },
]

SmartCategorizerFn = Callable[[str, str, float], tuple[str | None, str | None]]


def load_category_rules(rules_path: Path | None = None) -> list[dict]:
    """Load category rules from JSON, falling back to safe default rules."""
    if rules_path is None:
        return [dict(r) for r in DEFAULT_CATEGORY_RULES]
    path = Path(rules_path)
    if not path.exists():
        return [dict(r) for r in DEFAULT_CATEGORY_RULES]
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else [dict(r) for r in DEFAULT_CATEGORY_RULES]
    except Exception:
        return [dict(r) for r in DEFAULT_CATEGORY_RULES]


def save_category_rules(rules: list[dict], rules_path: Path) -> None:
    """Persist category rules to JSON."""
    path = Path(rules_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(rules, f, ensure_ascii=False, indent=2)


def inspect_ai_category_rules(
    raw_json_text: str,
    rules_path: Path,
) -> tuple[list[dict], list[str], int, str | None]:
    """Parse AI-generated JSON rules and identify patterns that already exist.

    Returns (valid_items, duplicate_patterns, invalid_count, error_message).
    """
    cleaned = raw_json_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)

    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as err:
        return [], [], 0, f"Invalid JSON format: {err.msg} (line {err.lineno})"

    if not isinstance(parsed, list):
        return [], [], 0, "Expected a JSON list of rule objects, e.g. [{\"pattern\": ...}]."

    existing = load_category_rules(rules_path)
    existing_patterns = {str(r.get("pattern", "")).strip().lower() for r in existing}

    valid_items: list[dict] = []
    duplicate_patterns: list[str] = []
    invalid_count = 0

    for item in parsed:
        if not isinstance(item, dict):
            invalid_count += 1
            continue
        pattern = str(item.get("pattern", "")).strip().replace("，", ",")
        category = str(item.get("category", "")).strip()
        subcategory = str(item.get("subcategory", "Uncategorized")).strip() or "Uncategorized"
        mode = str(item.get("mode", "Simple")).strip()
        if mode not in {"Simple", "Regex"}:
            mode = "Simple"

        if not pattern or not category:
            invalid_count += 1
            continue
        if mode == "Regex":
            try:
                re.compile(pattern)
            except re.error:
                invalid_count += 1
                continue

        if pattern.lower() in existing_patterns:
            duplicate_patterns.append(pattern)

        valid_items.append({
            "pattern": pattern,
            "mode": mode,
            "category": category,
            "subcategory": subcategory,
        })

    return valid_items, duplicate_patterns, invalid_count, None


def merge_ai_category_rules(
    raw_json_text: str,
    rules_path: Path,
    overwrite_duplicates: bool = False,
) -> tuple[int, int, str]:
    """Validate and merge AI-generated JSON category rules into category_rules.json."""
    valid_items, _, invalid_count, err_msg = inspect_ai_category_rules(raw_json_text, rules_path)
    if err_msg is not None:
        return 0, 0, err_msg

    existing = load_category_rules(rules_path)
    by_pattern = {str(r.get("pattern", "")).strip().lower(): r for r in existing}
    next_id = max((int(r.get("id", 0)) for r in existing), default=0) + 1

    added = 0
    overwritten = 0
    skipped = invalid_count

    for item in valid_items:
        key = item["pattern"].lower()
        if key in by_pattern:
            if overwrite_duplicates:
                by_pattern[key].update(
                    pattern=item["pattern"],
                    mode=item["mode"],
                    category=item["category"],
                    subcategory=item["subcategory"],
                )
                overwritten += 1
            else:
                skipped += 1
            continue

        new_rule = {"id": next_id, **item}
        existing.append(new_rule)
        by_pattern[key] = new_rule
        next_id += 1
        added += 1

    if added > 0 or overwritten > 0:
        save_category_rules(existing, rules_path)

    return (
        added + overwritten,
        skipped,
        f"Imported {added} new, updated {overwritten} existing ({skipped} skipped).",
    )

def match_rule(text: str, pattern: str, mode: str = "Simple") -> bool:
    """Return True if text matches a 'Simple' (comma-separated) or 'Regex' rule."""
    if not text or not pattern:
        return False

    clean_pattern = str(pattern).strip()
    if not clean_pattern:
        return False

    if str(mode).strip().lower() == "regex":
        try:
            return bool(re.search(clean_pattern, str(text), flags=re.IGNORECASE))
        except re.error:
            return False

    keywords = [kw.strip().lower() for kw in clean_pattern.replace("，", ",").split(",") if kw.strip()]
    if not keywords:
        return False
    lower_text = str(text).lower()
    return any(kw in lower_text for kw in keywords)


def classify_description(
    description: str,
    rules: list[dict],
    amount: float = 0.0,
    smart_fn: SmartCategorizerFn | None = None,
) -> tuple[str, str]:
    """Classify a single description top-to-bottom; return (category, subcategory)."""
    desc_str = str(description or "")
    for rule in rules:
        if match_rule(desc_str, rule.get("pattern", ""), rule.get("mode", "Simple")):
            cat = str(rule.get("category") or "Other").strip()
            subcat = str(rule.get("subcategory") or "Uncategorized").strip()
            return cat, subcat

    if smart_fn is not None:
        try:
            s_cat, s_sub = smart_fn(desc_str, "", float(amount))
            if s_cat:
                return str(s_cat).strip(), str(s_sub or "Uncategorized").strip()
        except Exception:
            pass

    return "Other", "Uncategorized"


def load_user_overrides(overrides_path: Path | None) -> dict[tuple[str, str, str], tuple[str, str]]:
    """Load manual edits keyed by (date, description, account) -> (category, subcategory)."""
    if overrides_path is None:
        return {}
    path = Path(overrides_path)
    if not path.exists():
        return {}

    df = pd.read_csv(path, encoding="utf-8-sig")
    required = {"date", "description", "account", "category", "subcategory"}
    if not required.issubset(df.columns):
        return {}

    overrides: dict[tuple[str, str, str], tuple[str, str]] = {}
    for _, row in df.iterrows():
        key = (
            str(row["date"]).strip(),
            str(row["description"]).strip(),
            str(row["account"]).strip(),
        )
        overrides[key] = (
            str(row["category"]).strip(),
            str(row["subcategory"]).strip(),
        )
    return overrides


def save_user_override(
    overrides_path: Path,
    date_val: str,
    description_val: str,
    account_val: str,
    category_val: str,
    subcategory_val: str,
) -> None:
    """Insert or update a single user category edit in user_overrides.csv."""
    path = Path(overrides_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = ["date", "description", "account", "category", "subcategory"]

    if path.exists():
        df = pd.read_csv(path, encoding="utf-8-sig")
        for col in cols:
            if col not in df.columns:
                df[col] = ""
        df = df[cols]
    else:
        df = pd.DataFrame(columns=cols)

    mask = (
        (df["date"].astype(str).str.strip() == str(date_val).strip())
        & (df["description"].astype(str).str.strip() == str(description_val).strip())
        & (df["account"].astype(str).str.strip() == str(account_val).strip())
    )
    df = df[~mask]

    new_row = pd.DataFrame(
        [
            {
                "date": str(date_val).strip(),
                "description": str(description_val).strip(),
                "account": str(account_val).strip(),
                "category": str(category_val).strip(),
                "subcategory": str(subcategory_val).strip(),
            }
        ]
    )
    updated = pd.concat([df, new_row], ignore_index=True)
    updated.to_csv(path, index=False, encoding="utf-8-sig")


def categorize_transactions(
    df: pd.DataFrame,
    rules: list[dict] | None = None,
    overrides_path: Path | None = None,
    smart_fn: SmartCategorizerFn | None = None,
) -> pd.DataFrame:
    """Apply rules and manual user overrides to add 'category' and 'subcategory' columns."""
    if df.empty:
        out = df.copy()
        if "category" not in out.columns:
            out["category"] = pd.Series(dtype="str")
        if "subcategory" not in out.columns:
            out["subcategory"] = pd.Series(dtype="str")
        return out

    active_rules = rules if rules is not None else load_category_rules()
    overrides = load_user_overrides(overrides_path)
    result = df.copy()

    categories: list[str] = []
    subcategories: list[str] = []

    for _, row in result.iterrows():
        desc = str(row.get("description", ""))
        amt = float(row.get("amount", 0.0) or 0.0)
        key = (
            str(row.get("date", "")).strip(),
            desc.strip(),
            str(row.get("account", "")).strip(),
        )

        if key in overrides:
            cat, subcat = overrides[key]
        else:
            cat, subcat = classify_description(
                description=desc,
                rules=active_rules,
                amount=amt,
                smart_fn=smart_fn,
            )

        categories.append(cat)
        subcategories.append(subcat)

    result["category"] = categories
    result["subcategory"] = subcategories
    return result