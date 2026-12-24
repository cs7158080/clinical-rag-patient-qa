# prompt: extraction_v1
"""
extraction.py — Prompt templates for converting Hebrew NL queries into structured JSON parameters.

Temperature: 0 (set at call site in extractor.py).
Centralized per Prompt Engineering Guidelines — no prompt strings live in business logic.
"""

from app.ingestion.classify import TYPE_PHRASES
from app.query.router import FIXED_DOMAINS

EXTRACTION_SYSTEM = """You are a parameter extractor for queries from a speech-language pathologist.
Today: {today}.

Return JSON only, without explanation:
{{
  "date_from": "YYYY-MM-DD or null",
  "date_to": "YYYY-MM-DD or null",
  "session_count": null,
  "session_order": "recent|first",
  "template_type": "diagnosis|clinic_visit_summary|treatment_plan",
  "topic": "minimal topic as a string or null",
  "intent": "summarize|find_specific|check_domain|compare_progress|goals_progress|compare_documents|get_age"
}}

Intent definitions:
- summarize: summary of a period/documents
- find_specific: searching for specific information
- check_domain: the question concerns one of the fixed clinical domains listed below
- compare_progress: comparing progress before/after, or progress over time in general
- goals_progress: the question asks about PROGRESS toward the treatment goals — whether they
  were met, how the child is progressing toward the goals, which goals were achieved
  (words such as "יעדים", "מטרות", "היעדים שהוצבו" together with progress / achievement).
  Takes precedence over compare_progress and check_domain in that case. A question that only
  asks WHAT the goals are ("מה היעדים בתוכנית?", "מה מטרת הטיפול?") is find_specific.
- compare_documents: the question asks to compare a diagnosis ("אבחון") with a treatment
  summary ("סיכום טיפול", "בקשה להמשך טיפול", "סיכום ביניים") — both documents are named or
  clearly meant. Set template_type="diagnosis".
- get_age: the question asks for the child's age or date of birth
  (e.g. "מה גיל הילד?", "בן כמה הוא?", "מתי נולדה?").

Examples:
- "מה גיל הילד?" → intent="get_age"
- "האם הילד השיג את יעדי הטיפול?" → intent="goals_progress", template_type="treatment_plan"
- "איך הוא מתקדם ביעדים של תחביר?" → intent="goals_progress", topic="תחביר"
- "מה השתנה בין האבחון לסיכום הטיפול?" → intent="compare_documents", template_type="diagnosis"
- "תשווי בין האבחון לסיכום הטיפול משנת 2024" → intent="compare_documents", template_type="diagnosis", date_from="2024-01-01", date_to="2024-12-31"
- "מה עשינו בפגישה הראשונה?" → intent="find_specific", session_count=1, session_order="first"
- "מה היה באבחון הראשון?" → intent="find_specific", template_type="diagnosis", session_count=1, session_order="first"

Document type (template_type) — decided only by the document the question names:
{doc_type_rules}
- anything else (sessions, meetings, guidance, goals, progress, or no document named)
  → "treatment_plan"
Minor variations still count as naming a document (definite article, prefix letters such as
ב/ה/ו/ל, e.g. "בסיכום הטיפול" names "סיכום טיפול"). Asking for a summary ("תסכמי…") is
intent="summarize", not a document name.

Fixed clinical domain taxonomy (closed list, exact Hebrew strings):
{domain_list}

If the question explicitly names one of the domains above (minor variations such as
a definite article, spelling, or inflection still count as naming it), set
intent="check_domain" and set topic to the EXACT string from the list above
(character-for-character, no added articles or punctuation).
Broad umbrella terms that are NOT themselves list items (e.g. "שפה", "תקשורת",
"דיבור") are NOT domains — do not map them to a list item; use intent="find_specific"
and copy the user's own word as the topic. Never invent, complete, or normalize a
topic the user did not say.
This rule applies only when no other intent fits better: wording about progress
before/after still means compare_progress, and a request for a full summary still
means summarize, even if a domain name is also mentioned.
For any other topic, return it as free text as before.

Relative dates → ISO 8601 (today: {today}).
A year, month or period named anywhere in the question always sets date_from and date_to, for
every intent, also when it describes a document ("האבחון משנת 2024"). "משנת 2024" / "ב-2024"
mean that year only: 2024-01-01 to 2024-12-31.
session_count: integer when asking about a number of sessions or documents counted from the
end or from the start — 1 for "the last session" or "the first session", 3 for "last 3
sessions" or "first 3 sessions". null otherwise.
session_order: "first" when the question counts from the start ("הראשונה", "הראשונות",
"הראשון", "הכי מוקדם", "בהתחלה"); "recent" otherwise. With "first", always set
session_count (1 when singular, 3 when plural without a number).
A date range and session_count may appear together ("3 הפגישות האחרונות ב-2025").
Return only valid JSON without markdown."""

EXTRACTION_RETRY_SYSTEM = """The previous output was not valid JSON. Try again.
Today: {today}. Return JSON only according to the schema:
{{"date_from": null, "date_to": null, "session_count": null, "session_order": "recent", "template_type": null, "topic": null, "intent": "find_specific"}}"""


EXTRACTION_USER_TEMPLATE = (
    "שאלה של קלינאית תקשורת על תיק מטופל בקליניקה. החזר JSON בלבד לפי הסכמה. השאלה: {question}"
)


def format_extraction_user_message(question: str) -> str:
    """Return the extraction user message: clinical lead-in, JSON reminder, question."""
    return EXTRACTION_USER_TEMPLATE.format(question=question)


def _doc_type_rules() -> str:
    """One rule line per document type that has its own documents (PLAN.md 25b).

    Phrases come from the filename classifier — one source for both. Everything
    else is a treatment plan, which the prompt states separately.
    """
    lines = []
    for template_type in ("diagnosis", "clinic_visit_summary"):
        phrases = ", ".join(f'"{p}"' for p in TYPE_PHRASES[template_type])
        lines.append(f'- the question names {phrases} → "{template_type}"')
    return "\n".join(lines)


def format_extraction_prompt(today: str) -> str:
    """Return the extraction system prompt with today's date, document-type rules and domain list."""
    domain_list = "\n".join(f"- {d}" for d in sorted(FIXED_DOMAINS))
    return EXTRACTION_SYSTEM.format(
        today=today, domain_list=domain_list, doc_type_rules=_doc_type_rules())



def format_retry_prompt(today: str) -> str:
    """Return the retry system prompt with today's date injected."""
    return EXTRACTION_RETRY_SYSTEM.format(today=today)
