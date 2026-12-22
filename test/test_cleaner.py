"""Unit tests for date/amount parsing, fallback cleaner, Alipay cleaner, and reconciliation."""

from __future__ import annotations

import pandas as pd

from core.cleaner import (
    generic_fallback_cleaner,
    parse_amount_float,
    parse_date_str,
    reconcile_statement_tables,
)
from plugins.cleaners.alipay_cleaner import clean_statement as clean_alipay_statement


def test_parse_dates_across_formats_and_cross_year():
    assert parse_date_str("11/09/2026") == "2026-11-09"
    assert parse_date_str("12/31/24*") == "2024-12-31"
    assert parse_date_str("16 Feb 2026") == "2026-02-16"
    assert parse_date_str("Dec 29", fallback_year=2026, statement_month=1) == "2025-12-29"
    assert parse_date_str("2026年11月09日") == "2026-11-09"
    assert parse_date_str("2026-11-09 09:30:00") == "2026-11-09"
    assert parse_date_str("11月9日", fallback_year=2026) == "2026-11-09"


def test_parse_amounts_us_eu_cn_and_dual_fx():
    assert parse_amount_float("$3,450.00") == 3450.0
    assert parse_amount_float("-$94.20") == -94.2
    assert parse_amount_float("€1.234,56") == 1234.56
    assert parse_amount_float("($42.00)") == -42.0
    assert parse_amount_float("€92.15 ($100.00)") == 92.15
    assert parse_amount_float("￥1,234.50") == 1234.5
    assert parse_amount_float("-¥38.40") == -38.4
    assert parse_amount_float("RMB 88.00") == 88.0


def test_mandate_payment_row_does_not_drop_preceding_rows():
    fake_tables = [{
        "columns": ["Date", "Description", "Money out", "Money in", "Balance"],
        "data": [
            ["Feb 16, 2026", "SEPA Mandate Payment Demo", "€12.50", "", "€987.50"],
            ["Feb 25, 2026", "Salary Top-up", "", "€500.00", "€1,487.50"],
        ],
    }]
    df = generic_fallback_cleaner(fake_tables, "eu_stmt.pdf", "Other")
    assert len(df) == 2
    assert list(df["currency"]) == ["EUR", "EUR"]
    assert list(df["amount"]) == [-12.5, 500.0]


def test_chinese_generic_table_and_reconciliation():
    raw_tables = [{
        "columns": ["交易日期", "摘要", "支出", "收入", "余额"],
        "data": [
            ["2026-11-01", "期初余额", "", "", "¥1,000.00"],
            ["2026-11-05", "爆炒干巴菌", "46.80", "", "¥953.20"],
            ["2026-11-15", "竹荪公司代发工资", "", "3,200.00", "¥4,153.20"],
            ["2026-11-30", "期末余额", "", "", "¥4,153.20"],
        ],
    }]
    df = generic_fallback_cleaner(raw_tables, "cn_bank_2026_11.pdf", "BankC_CNY_Debit")
    assert len(df) == 2
    assert list(df["currency"]) == ["CNY", "CNY"]
    assert list(df["amount"]) == [-46.8, 3200.0]

    rec = reconcile_statement_tables(raw_tables, df, "BankC_CNY_Debit", "cn_bank_2026_11.pdf")
    assert rec["status"] == "Balanced"
    assert rec["diff"] == 0.0


def test_alipay_cleaner_parses_income_expense_and_internal_transfers():
    raw_tables = [{
        "columns": ["收/支", "交易对方", "商品说明", "收/付款方式", "金额", "交易状态", "交易订单号", "交易时间"],
        "data": [
            ["支出", "蘑菇咖啡", "美式咖啡", "花呗", "28.50", "交易成功", "20260601000011112222", "2026-06-01 09:15:00"],
            ["收入", "竹荪公司", "报销款", "账户余额", "150.00", "交易成功", "20260602000033334444", "2026-06-02 14:20:00"],
            ["不计收支", "余额宝", "余额宝-自动转入", "账户余额", "500.00", "交易成功", "20260603000055556666", "2026-06-03 10:00:00"],
            ["不计收支", "余额宝", "余额宝-2026-06-03收益发放", "余额宝", "1.25", "交易成功", "20260604000077778888", "2026-06-04 08:00:00"],
            ["不计收支", "干巴菌店铺", "退款-订单退回", "花呗", "19.90", "交易成功", "20260605000099990000", "2026-06-05 11:00:00"],
        ],
    }]

    df = clean_alipay_statement(raw_tables, "alipay_demo.pdf", "支付宝_CNY_Checking")
    assert len(df) == 4
    assert list(df["currency"]) == ["CNY", "CNY", "CNY", "CNY"]
    assert list(df["amount"]) == [-28.5, 150.0, 1.25, 19.9]
    assert "Skipped 1 internal" in df.attrs.get("clean_note", "")


def test_alipay_cleaner_recovers_headerless_continuation_table():
    raw_tables = [{
        "columns": ["支出", "干巴菌餐厅", "午餐", "余额宝", "46.80", "交易成功", "20260610000011119999", "2026-06-10 12:30:00"],
        "data": [
            ["支出", "蘑菇便利店", "矿泉水", "花呗", "3.00", "交易成功", "20260610000022228888", "2026-06-10 18:00:00"],
        ],
    }]

    df = clean_alipay_statement(raw_tables, "alipay_demo.pdf", "支付宝_CNY_Checking")
    assert len(df) == 2
    assert df.iloc[0]["amount"] == -46.8
    assert "干巴菌餐厅" in df.iloc[0]["description"]


def test_reconcile_balanced_mismatch_and_na():
    raw_tables = [{
        "columns": ["Date", "Description", "Amount", "Balance"],
        "data": [
            ["11/01/2026", "Opening Balance", "", "$100.00"],
            ["11/05/2026", "Coffee", "-$10.00", "$90.00"],
            ["11/30/2026", "Ending Balance", "", "$90.00"],
        ],
    }]
    ok_df = pd.DataFrame([{"amount": -10.0}])
    bad_df = pd.DataFrame([{"amount": -5.0}])

    rec_ok = reconcile_statement_tables(raw_tables, ok_df, "BankA_USD_Checking", "a.pdf")
    rec_bad = reconcile_statement_tables(raw_tables, bad_df, "BankA_USD_Checking", "a.pdf")
    rec_na = reconcile_statement_tables(
        [{"columns": ["Date", "Description", "Amount"], "data": []}],
        ok_df,
        "BankA_USD_Checking",
        "a.pdf",
    )

    assert rec_ok["status"] == "Balanced"
    assert rec_ok["diff"] == 0.0
    assert rec_bad["status"] == "Mismatch"
    assert rec_bad["diff"] == 5.0
    assert rec_na["status"] == "N/A"