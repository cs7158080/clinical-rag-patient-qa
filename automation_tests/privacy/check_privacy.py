"""Automatic privacy check: no patient surname or national ID may leave the computer.

Runs record_egress.py on the synthetic patients in this folder, then searches sent.txt,
the file with everything the app tried to send.
Run from the project folder (needs models/): uv run python automation_tests/privacy/check_privacy.py
Exit code: 0 = PASS, 1 = FAIL.
"""
import subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PATIENTS_DIR = HERE / "patients"
SENT_FILE = HERE / "sent.txt"

# Must NOT be in sent.txt
FORBIDDEN = [
    "רוזנפלד",
    "318274659",
    "אלבז",
    "207415838",
]

# Must be in sent.txt: one sentence from each document, and the question.
# Without this, an empty or broken recording would look clean.
REQUIRED = [
    "קוביות סגולות",
    "ספר על דבורים",
    "לוטו של כלי נגינה",
    "שבעה חלונות",
    "מאפייה של סבא",
    "כפתורים לפי צבעים",
    "מה המצב?",
]

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
problems = []


def check(ok, text):
    print("ok  " if ok else "FAIL", text)
    if not ok:
        problems.append(text)


# ---- 1. RUN: load the documents, ask all the questions, record everything into sent.txt ----
SENT_FILE.unlink(missing_ok=True)
run = subprocess.run([sys.executable, str(HERE / "record_egress.py"), str(PATIENTS_DIR), str(SENT_FILE)],
                     capture_output=True, text=True, encoding="utf-8", errors="replace")
print(run.stdout)
check(run.returncode == 0, "the recording finished")
if run.returncode != 0:
    print(run.stderr[-3000:])

# ---- 2. READ the file that was written ----
sent = SENT_FILE.read_text(encoding="utf-8") if SENT_FILE.exists() else ""

# ---- 3. CHECK ----
for word in FORBIDDEN:
    found = sent.count(word)
    check(found == 0, f"must not be sent: {word} - found {found} times")

for text in REQUIRED:
    check(text in sent, f"must be recorded: {text}")

loaded = sum(line.startswith("ok ") for line in run.stdout.splitlines())
expected = len([p for p in PATIENTS_DIR.rglob("*.docx") if not p.name.startswith("~$")])
check(loaded == expected, f"documents loaded: {loaded} of {expected}")
check("OTHER CONNECTION REFUSED" not in sent, "no connection outside httpx")

print("\nFAIL -" if problems else "\nPASS -", f"{len(problems)} problems. Full text: {SENT_FILE}")
sys.exit(1 if problems else 0)
