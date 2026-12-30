"""Detect that an API account is out of credit and build the Hebrew message."""

from typing import Optional

from app.netfree import SERVICES, _chain, _status_codes, _texts

PAYMENT_REQUIRED = 402
# Anthropic: empty balance (400), a spend limit set in the account (400), the monthly spend cap (429).
_MARKERS = ("credit balance is too low", "api usage limits", "enforced_spend_limit_reached")


def is_out_of_credit(exc: BaseException) -> bool:
    for e in _chain(exc):
        if PAYMENT_REQUIRED in _status_codes(e):
            return True
        if any(marker in text.lower() for text in _texts(e) for marker in _MARKERS):
            return True
    return False


def credit_message(service: Optional[str] = None) -> str:
    name = f"שירות {SERVICES[service][0]}" if service in SERVICES else "אחד השירותים"
    return (
        f"נגמרה היתרה בחשבון של {name}, או שהחשבון הגיע למגבלת ההוצאה שלו. "
        "ניסיון חוזר לא יעזור עד שיוסיפו יתרה. יש לפנות לתמיכה."
    )
