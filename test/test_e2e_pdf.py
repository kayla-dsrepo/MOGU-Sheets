"""End-to-end golden sample test using the synthetic JPMogu Bank PDF."""

from __future__ import annotations

from pathlib import Path
import pandas as pd
import pytest

from core.cleaner import generic_fallback_cleaner, reconcile_statement_tables
from core.extractor import build_docling_converter, extract_tables_from_pdf
from core.router import match_routing_rule

FIXTURES_DIR = Path(__file__).parent / "fixtures"
SAMPLE_PDF = FIXTURES_DIR / "JPMogu_Bank_2026_11.pdf"
EXPECTED_CSV = FIXTURES_DIR / "JPMogu_Bank_2026_11_expected.csv"


@pytest.mark.slow
@pytest.mark.skipif(not SAMPLE_PDF.exists(), reason="Sample PDF fixture not found.")
def test_jpmogu_bank_pdf_end_to_end():
    routing_rules = [
        {"institution": "JPMogu Bank", "currency": "USD", "type": "Checking", "keywords": "jpmogu, checking"}
    ]
    account = match_routing_rule(SAMPLE_PDF, routing_rules)
    assert account == "JPMogu Bank_USD_Checking"

    converter = build_docling_converter(enable_ocr=False)
    raw_tables = extract_tables_from_pdf(SAMPLE_PDF, converter)
    assert len(raw_tables) >= 1

    actual_df = generic_fallback_cleaner(raw_tables, SAMPLE_PDF.name, account)
    recon = reconcile_statement_tables(raw_tables, actual_df, account, SAMPLE_PDF.name)
    assert recon["status"] == "Balanced"
    assert recon["diff"] == 0.0

    expected_df = pd.read_csv(EXPECTED_CSV)
    actual_sorted = actual_df.sort_values(["date", "description"]).reset_index(drop=True)
    expected_sorted = expected_df.sort_values(["date", "description"]).reset_index(drop=True)

    assert len(actual_sorted) == len(expected_sorted)
    assert list(actual_sorted["date"]) == list(expected_sorted["date"])
    assert list(actual_sorted["currency"]) == list(expected_sorted["currency"])
    assert list(actual_sorted["amount"].round(2)) == list(expected_sorted["amount"].round(2))
    for act_desc, exp_desc in zip(actual_sorted["description"], expected_sorted["description"]):
        assert exp_desc in act_desc