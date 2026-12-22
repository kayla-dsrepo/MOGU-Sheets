"""Unit tests for PII redaction, North American & Chinese patterns, and safe AI exports."""

from __future__ import annotations

from pathlib import Path
import pandas as pd

from core.masker import (
    basic_pii_mask,
    build_ai_rule_prompt,
    export_cleaned_budget_md,
    extract_uncategorized_merchants_with_stats,
    mask_cell,
)
from core.settings import MASKERS_DIR
from plugins.maskers.alipay_masker import mask_alipay_fields


def test_north_american_pii_redaction():
    raw = (
        "Bobbie Bolete | Phone (416) 555-0199 | Alt 416-555-0188 | "
        "SSN 123-45-6789 | SIN 123-456-789 | 456 Boletus Rd | "
        "Postal M5V 3L9 | Transit 12345-003 | bobbie@example.com"
    )
    masked = basic_pii_mask(raw, names_to_hide=["Bobbie Bolete"])

    for secret in (
        "Bobbie Bolete",
        "416",
        "555-0199",
        "555-0188",
        "123-45-6789",
        "123-456-789",
        "456 Boletus Rd",
        "M5V 3L9",
        "12345-003",
        "bobbie@example.com",
    ):
        assert secret not in masked


def test_chinese_pii_and_names_redaction():
    raw = (
        "姓名: 张三 | 户名: 李四 | 身份证 110101199001011234 | "
        "手机 13812345678 | 地址 上海市浦东新区世纪大道100号1号楼201室 | "
        "邮箱 zhangsan@example.com"
    )
    masked = basic_pii_mask(raw, names_to_hide=["张三"])

    for secret in (
        "张三",
        "李四",
        "110101199001011234",
        "13812345678",
        "世纪大道100号",
        "zhangsan@example.com",
    ):
        assert secret not in masked


def test_alipay_masker_handles_cn_patterns_and_avoids_false_positives():
    assert mask_alipay_fields("*明") == "[NAME_CN]"
    assert mask_alipay_fields("张*") == "[NAME_CN]"
    assert mask_alipay_fields("张*明") == "[NAME_CN]"
    assert mask_alipay_fields("欧阳**") == "[NAME_CN]"
    assert mask_alipay_fields("买家(*晴)") == "买家([NAME_CN])"

    assert mask_alipay_fields("a***@example.com") == "[EMAIL]"
    assert mask_alipay_fields("138****1234") == "[PHONE_CN]"
    assert mask_alipay_fields("tb**8") == "[ALIPAY_ID]"
    assert mask_alipay_fields("订单号T202605011234567890") == "订单号[ORDER_NO]"

    assert mask_alipay_fields("招商银行信用卡(1234)") == "招商银行信用卡[CARD_LAST4]"
    assert mask_alipay_fields("中国银行借记卡(尾号9012)") == "中国银行借记卡[CARD_LAST4]"
    assert mask_alipay_fields("会员年费(2025)") == "会员年费(2025)"
    assert mask_alipay_fields("SQ*BLUEBOTTLE") == "SQ*BLUEBOTTLE"
    assert mask_alipay_fields("PAYPAL *STEAM") == "PAYPAL *STEAM"


def test_semantic_mode_keeps_merchant_but_strips_codes_and_amounts():
    cfg = {"names_to_hide": ["Bobbie Bolete"], "keep_headers": []}
    raw = "Morel Market & Groceries #2345 Paid $94.20 Ref TXN889911"
    masked = mask_cell(raw, config=cfg, mode="semantic")

    assert "Morel Market & Groceries" in masked
    assert "#2345" not in masked
    assert "94.20" not in masked
    assert "TXN889911" not in masked


def test_semantic_mode_with_cjk_boundaries_and_alipay_plugin():
    cfg = {"names_to_hide": ["张三"], "keep_headers": ["商品说明"], "mask_amount": True}
    raw = "张三 | 门店8848号 消费50元 订单T123456 订单号2026050112345678 | 招商银行(1234)"
    masked = mask_cell(raw, config=cfg, plugin_hooks=[mask_alipay_fields], mode="semantic")

    assert "张三" not in masked
    assert "[NAME_CN]" in masked
    assert "8848" not in masked
    assert "50元" not in masked
    assert "[AMOUNT]" in masked
    assert "T123456" not in masked
    assert "[CODE]" in masked
    assert "2026050112345678" not in masked
    assert "[ORDER_NO]" in masked
    assert "1234" not in masked
    assert "[CARD_LAST4]" in masked


def test_transfer_filtering_avoids_false_positives(tmp_path: Path):
    csv_path = tmp_path / "cleaned.csv"
    pd.DataFrame([
        {"description": "Transfer to Bobbie Bolete", "category": "Other"},
        {"description": "Paid to John Doe", "category": "Other"},
        {"description": "PAYPAL *STEAM GAMES", "category": "Other"},
        {"description": "Coach Outlet #102", "category": "Other"},
        {"description": "Total Wireless Monthly", "category": "Other"},
        {"description": "Portobello Metro", "category": "Transport"},
    ]).to_csv(csv_path, index=False)

    items, stats = extract_uncategorized_merchants_with_stats(csv_path, exclude_transfers=True)
    joined = "\n".join(items)

    assert "Bobbie" not in joined
    assert "John Doe" not in joined
    assert "PAYPAL *STEAM GAMES" in joined
    assert "Coach Outlet" in joined
    assert "Total Wireless Monthly" in joined
    assert stats["already_categorized"] == 1
    assert stats["excluded_transfers"] == 2


def test_extract_cn_merchants_excludes_transfers_dedups_and_builds_prompt(tmp_path: Path):
    csv_path = tmp_path / "cleaned_cn.csv"
    pd.DataFrame([
        {"description": "蘑菇咖啡 | 拿铁 订单号202606010000123456 | 招商银行(1234)", "category": "Other"},
        {"description": "蘑菇咖啡 | 拿铁 订单号202606020000654321 | 招商银行(5678)", "category": "Other"},
        {"description": "*明 | 微信转账 | 零钱", "category": "Other"},
        {"description": "*晴 | 群收款 | 账户余额", "category": "Other"},
        {"description": "某生鲜超市 | 日用品", "category": "Food"},
    ]).to_csv(csv_path, index=False, encoding="utf-8-sig")

    items, stats = extract_uncategorized_merchants_with_stats(
        csv_path,
        exclude_transfers=True,
        plugins_dir=MASKERS_DIR,
    )

    assert len(items) == 1
    assert "蘑菇咖啡" in items[0]
    assert "[ORDER_NO]" in items[0]
    assert "[CARD_LAST4]" in items[0]
    assert stats["excluded_transfers"] == 2
    assert stats["duplicates_collapsed"] == 1
    assert stats["already_categorized"] == 1

    prompt = build_ai_rule_prompt("\n".join(items))
    assert "Groceries" in prompt
    assert "[ORDER_NO]" in prompt


def test_budget_export_masks_amounts_by_default(tmp_path: Path):
    csv_path = tmp_path / "cleaned.csv"
    pd.DataFrame([
        {
            "date": "2026-11-14",
            "description": "Stir-fried Oyster Mushroom",
            "amount": "-38.40",
            "currency": "USD",
            "category": "Food",
            "subcategory": "Dining Out",
            "account": "JPMogu_USD_Checking",
        }
    ]).to_csv(csv_path, index=False)

    md = export_cleaned_budget_md(csv_path)
    assert "38.40" not in md