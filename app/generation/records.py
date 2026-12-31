"""
records.py — frame each dated record sent to the LLM, so its text, date and period stay together.
"""

import re

_LABEL_RE = re.compile(r"\A\[(?P<kind>[^\]\n]*?) מתאריך (?P<date>[^\]\n]+)\]\n")
_PERIOD_HEADER_RE = re.compile(r"\A=== (?P<period>תקופה \d+):")
_SESSION_KIND = "טיפול"


def frame_records(chunks: list[str], period: str = "") -> list[str]:
    """Wrap every dated chunk in <record> tags that state its date at both ends.

    Sessions also state their *period*; a "=== תקופה n: ===" chunk sets it for the sessions after it.
    Goals and plan fields get no period: they are context, not something that happened in it.
    """
    framed = []
    for chunk in chunks:
        header = _PERIOD_HEADER_RE.match(chunk)
        if header:
            period = header["period"]
        label = _LABEL_RE.match(chunk)
        if label:
            kind, date = label["kind"].replace('"', "״"), label["date"]
            in_period = f' period="{period}"' if period and kind == _SESSION_KIND else ""
            chunk = (
                f'<record type="{kind}" date="{date}"{in_period}>\n'
                f"{chunk[label.end():].strip()}\n"
                f"</record> (end of the record of {date})"
            )
        framed.append(chunk)
    return framed
