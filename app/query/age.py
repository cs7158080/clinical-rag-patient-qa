"""
age.py — "מה גיל הילד?" answered in code, no LLM (F1, REFERENCE §4 item 28b).

The date of birth is read from patient_metadata (ISO, written at ingestion) and never
leaves the machine.
"""

import calendar
from datetime import date
from typing import Optional

from app.ingestion.dates import format_date
from app.prompts.qa import NO_DATE_OF_BIRTH_MESSAGE


def age_in_months(date_of_birth: date, today: date) -> int:
    """Whole months between date_of_birth and today (a month counts once its day is reached)."""
    months = (today.year - date_of_birth.year) * 12 + (today.month - date_of_birth.month)
    month_end = calendar.monthrange(today.year, today.month)[1]
    if today.day < date_of_birth.day and today.day < month_end:
        months -= 1
    return months


def _years_text(years: int) -> str:
    if years == 1:
        return "שנה"
    if years == 2:
        return "שנתיים"
    return f"{years} שנים"


def _months_text(months: int) -> str:
    if months == 1:
        return "חודש"
    if months == 2:
        return "חודשיים"
    return f"{months} חודשים"


def format_age(date_of_birth: date, today: date) -> str:
    """Hebrew age sentence, e.g. 'הילד בן 3 שנים ו-4 חודשים (תאריך לידה: 20/06/2022)'.

    Under one year → months only; 0 months → no months part.
    """
    years, months = divmod(age_in_months(date_of_birth, today), 12)
    if years == 0:
        age = _months_text(months) if months else "פחות מחודש"
    elif months == 0:
        age = _years_text(years)
    else:
        months_part = _months_text(months)
        joiner = "ו-" if months_part[0].isdigit() else "ו"
        age = f"{_years_text(years)} {joiner}{months_part}"
    return f"הילד בן {age} (תאריך לידה: {format_date(date_of_birth)})"


def age_answer(date_of_birth_iso: Optional[str], today: date) -> str:
    """The full answer for the age question; a fixed message when the DOB is missing or unusable."""
    if not date_of_birth_iso:
        return NO_DATE_OF_BIRTH_MESSAGE
    try:
        dob = date.fromisoformat(date_of_birth_iso)
    except ValueError:
        return NO_DATE_OF_BIRTH_MESSAGE
    if dob > today:
        return NO_DATE_OF_BIRTH_MESSAGE
    return format_age(dob, today)
