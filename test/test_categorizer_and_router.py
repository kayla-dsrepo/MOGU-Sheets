"""Unit tests for categorization rules, AI JSON merge, user overrides, and PDF routing/cache sync."""

from __future__ import annotations

from pathlib import Path
import pandas as pd

from core.categorizer import (
    categorize_transactions,
    inspect_ai_category_rules,
    merge_ai_category_rules,
    save_user_override,
)
from core.router import resort_other_folder, route_inbox_pdfs, save_uploaded_pdf_safe


def test_categorizer_priority_and_chinese_comma():
    rules = [
        {"id": 1, "pattern": "metro，transit", "mode": "Simple", "category": "Transport", "subcategory": "Transit"},
        {"id": 2, "pattern": "payroll|salary", "mode": "Regex", "category": "Income", "subcategory": "Payroll"},
    ]
    df = pd.DataFrame([
        {"date": "2026-11-01", "description": "Cremini Corporation Payroll", "amount": 3450.0, "account": "A"},
        {"date": "2026-11-04", "description": "Portobello Metro", "amount": -45.0, "account": "A"},
        {"date": "2026-11-06", "description": "Unknown Shop", "amount": -5.0, "account": "A"},
    ])
    out = categorize_transactions(df, rules=rules)
    assert list(out["category"]) == ["Income", "Transport", "Other"]


def test_categorizer_chinese_rules_and_user_overrides(tmp_path: Path):
    rules = [
        {"id": 1, "pattern": "超市，菜市场", "mode": "Simple", "category": "Food", "subcategory": "Groceries"},
        {"id": 2, "pattern": "代发工资|报销款", "mode": "Regex", "category": "Income", "subcategory": "Salary & Payroll"},
    ]
    overrides_csv = tmp_path / "user_overrides.csv"
    save_user_override(
        overrides_csv,
        date_val="2026-11-10",
        description_val="爆炒干巴菌",
        account_val="支付宝_CNY_Checking",
        category_val="Food",
        subcategory_val="Dining Out",
    )

    df = pd.DataFrame([
        {"date": "2026-11-01", "description": "竹荪公司代发工资", "amount": 3200.0, "account": "支付宝_CNY_Checking"},
        {"date": "2026-11-05", "description": "蘑菇生鲜超市 | 蔬菜", "amount": -68.0, "account": "支付宝_CNY_Checking"},
        {"date": "2026-11-10", "description": "爆炒干巴菌", "amount": -46.8, "account": "支付宝_CNY_Checking"},
    ])
    out = categorize_transactions(df, rules=rules, overrides_path=overrides_csv)
    assert list(out["category"]) == ["Income", "Food", "Food"]
    assert list(out["subcategory"]) == ["Salary & Payroll", "Groceries", "Dining Out"]


def test_inspect_and_merge_ai_rules_with_code_fences_and_chinese(tmp_path: Path):
    rules_file = tmp_path / "category_rules.json"
    rules_file.write_text(
        '[{"id": 1, "pattern": "metro", "mode": "Simple", "category": "Transport", "subcategory": "Old"}]',
        encoding="utf-8",
    )

    fenced_ai_json = (
        "```json\n"
        "[\n"
        '  {"pattern": "metro", "mode": "Simple", "category": "Transport", "subcategory": "Transit"},\n'
        '  {"pattern": "蘑菇咖啡，干巴菌", "mode": "Simple", "category": "Food", "subcategory": "Dining Out"},\n'
        '  {"pattern": "[invalid_regex", "mode": "Regex", "category": "Other", "subcategory": "Uncategorized"}\n'
        "]\n"
        "```"
    )

    valid_items, dups, invalid_cnt, err = inspect_ai_category_rules(fenced_ai_json, rules_file)
    assert err is None
    assert len(valid_items) == 2
    assert dups == ["metro"]
    assert invalid_cnt == 1

    changed_skip, _, _ = merge_ai_category_rules(fenced_ai_json, rules_file, overwrite_duplicates=False)
    assert changed_skip == 1

    changed_overwrite, _, _ = merge_ai_category_rules(fenced_ai_json, rules_file, overwrite_duplicates=True)
    assert changed_overwrite == 2


def test_router_overwrite_and_resort_syncs_cache(tmp_path: Path):
    inbox = tmp_path / "inbox"
    raw = tmp_path / "raw"
    cache = tmp_path / "cache"
    inbox.mkdir()
    (cache / "Other").mkdir(parents=True)

    _, first_over = save_uploaded_pdf_safe(inbox, "jpmogu_stmt.pdf", b"%PDF-1.4 v1")
    _, second_over = save_uploaded_pdf_safe(inbox, "jpmogu_stmt.pdf", b"%PDF-1.4 v2")
    assert first_over is False
    assert second_over is True

    # Route with no matching rule -> lands in Other/
    route_inbox_pdfs(inbox, raw, rules=[], skip_existing=False)
    assert (raw / "Other" / "jpmogu_stmt.pdf").exists()
    (cache / "Other" / "jpmogu_stmt.json").write_text("[]", encoding="utf-8")

    # Add rule and re-sort -> moves PDF and stale cache out of Other/
    rules = [{"id": 1, "institution": "JPMogu", "currency": "USD", "type": "Checking", "keywords": "jpmogu"}]
    resort_other_folder(raw, rules, skip_existing=False, cache_dir=cache)

    assert (raw / "JPMogu_USD_Checking" / "jpmogu_stmt.pdf").exists()
    assert not (raw / "Other" / "jpmogu_stmt.pdf").exists()
    assert not (cache / "Other" / "jpmogu_stmt.json").exists()
    assert (cache / "JPMogu_USD_Checking" / "jpmogu_stmt.json").exists()


def test_router_chinese_account_and_filename_sync(tmp_path: Path):
    inbox = tmp_path / "inbox"
    raw = tmp_path / "raw"
    cache = tmp_path / "cache"
    inbox.mkdir()
    (cache / "Other").mkdir(parents=True)

    save_uploaded_pdf_safe(inbox, "支付宝账单_2026_11.pdf", b"%PDF-1.4 cn")
    route_inbox_pdfs(inbox, raw, rules=[], skip_existing=False)
    assert (raw / "Other" / "支付宝账单_2026_11.pdf").exists()
    (cache / "Other" / "支付宝账单_2026_11.json").write_text("[]", encoding="utf-8")

    rules = [{"id": 1, "institution": "支付宝", "currency": "CNY", "type": "Checking", "keywords": "支付宝，账单"}]
    resort_other_folder(raw, rules, skip_existing=False, cache_dir=cache)

    assert (raw / "支付宝_CNY_Checking" / "支付宝账单_2026_11.pdf").exists()
    assert not (cache / "Other" / "支付宝账单_2026_11.json").exists()
    assert (cache / "支付宝_CNY_Checking" / "支付宝账单_2026_11.json").exists()