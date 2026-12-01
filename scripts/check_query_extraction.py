"""
check_query_extraction.py — live extraction + routing check for the Track B questions.

Calls ONLY the extraction LLM (one short call per question, ~12 calls); no retrieval,
no generation, no patient data — the questions are generic and the patient id is fake.

    uv run python scripts/check_query_extraction.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_config  # noqa: E402
from app.query.extractor import extract_query_params  # noqa: E402
from app.query.router import route  # noqa: E402

# (question, expected strategy, expected session_order or None to skip)
CASES = [
    ("מה גיל הילד?", "age_sqlite", None),
    ("בן כמה הוא היום?", "age_sqlite", None),
    ("האם הילד השיג את יעדי הטיפול?", "goals_sqlite", None),
    ("איך הוא מתקדם ביעדים של תחביר?", "goals_sqlite", None),
    ("מה היעדים בתוכנית הטיפול?", "pinecone", None),
    ("מה השתנה בין האבחון לסיכום הטיפול?", "compare_documents_sqlite", None),
    ("השווי בין האבחון לבקשה להמשך טיפול", "compare_documents_sqlite", None),
    ("מה עשינו בפגישה הראשונה?", "treatment_sessions_sqlite", "first"),
    ("מה עשינו ב-3 הפגישות הראשונות?", "treatment_sessions_sqlite", "first"),
    ("מה היה כתוב באבחון הראשון?", "family_a_sqlite", "first"),
    ("מה עשינו בפגישה האחרונה?", "treatment_sessions_sqlite", "recent"),
    ("איך הייתה ההתקדמות לאורך הטיפול?", "treatment_sessions_sqlite", None),
]


def main() -> int:
    config = get_config()
    failures = 0
    for question, expected_strategy, expected_order in CASES:
        params = extract_query_params(question, "check-patient", config)
        if params is None:
            print(f"FAIL  {question}  → extraction failed")
            failures += 1
            continue
        strategy = route(params).strategy
        ok = strategy == expected_strategy and (
            expected_order is None or params.session_order == expected_order)
        failures += not ok
        print(f"{'ok  ' if ok else 'FAIL'}  {question}  → intent={params.intent} "
              f"strategy={strategy} count={params.session_limit} order={params.session_order} "
              f"(expected {expected_strategy}{'/' + expected_order if expected_order else ''})")
    print(f"\n{len(CASES) - failures}/{len(CASES)} as expected")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
