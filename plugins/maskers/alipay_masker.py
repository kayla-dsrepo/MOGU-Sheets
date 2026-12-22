"""Custom privacy masking hooks for Alipay (CNY) statement descriptions and order IDs."""

from __future__ import annotations

import re

# Masked emails such as a***@example.com or 138***@example.com (matched before _PAT_ALI_MASKED_ID)
_PAT_ALI_MASKED_EMAIL = re.compile(
    r"[A-Za-z0-9_.\-+]*\*{2,}[A-Za-z0-9_.\-+]*@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"
)

# Masked Chinese mobile numbers such as 138****1234 or 138******34
_PAT_ALI_MASKED_PHONE = re.compile(r"(?<!\d)1[3-9]\d\*{3,}\d{0,4}(?!\d)")

# Masked Chinese names such as *明, **明, 张*, 张**, 张*明, or (*明)
_PAT_ALI_MASKED_CN = re.compile(
    r"(?<![\u4e00-\u9fffA-Za-z0-9*])"
    r"(?:\*+[\u4e00-\u9fff]{1,2}(?![\u4e00-\u9fff])|[\u4e00-\u9fff]{1,2}\*+[\u4e00-\u9fff]{0,2})"
    r"(?!\*)"
)

# Masked Alipay handles/accounts with 2+ asterisks such as tb**8, ****6, user***
_PAT_ALI_MASKED_ID = re.compile(
    r"(?:[A-Za-z0-9_]+\*{2,}[A-Za-z0-9_]*|\*{2,}[A-Za-z0-9_]+)"
)

# Long Alipay/merchant order numbers (12+ chars with >= 2 digits, safe next to CJK characters)
_PAT_ALI_ORDER_NO = re.compile(
    r"(?<![A-Za-z0-9_\-])(?=(?:[A-Za-z_\-]*\d){2,})[A-Za-z0-9_\-]{12,}(?![A-Za-z0-9_\-])"
)

# Trailing 4-digit card hints such as (1234), (尾号9012), or 尾号1234 (skips years like (2025))
_PAT_CN_CARD_TAIL = re.compile(
    r"(?:\(\s*(?:尾号\s*)?(?!19\d{2}\s*\)|20[0-3]\d\s*\))\d{4}\s*\)|尾号\s*\d{4}(?!\d))"
)


def mask_alipay_fields(text: str) -> str:
    """Redact Alipay masked emails, phones, Chinese names, handles, order numbers, and card tails."""
    result = str(text)
    result = _PAT_ALI_MASKED_EMAIL.sub("[EMAIL]", result)
    result = _PAT_ALI_MASKED_PHONE.sub("[PHONE_CN]", result)
    result = _PAT_ALI_MASKED_CN.sub("[NAME_CN]", result)
    result = _PAT_ALI_MASKED_ID.sub("[ALIPAY_ID]", result)
    result = _PAT_ALI_ORDER_NO.sub("[ORDER_NO]", result)
    result = _PAT_CN_CARD_TAIL.sub("[CARD_LAST4]", result)
    return result