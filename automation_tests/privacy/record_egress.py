"""Run the real app on a patients folder and write everything it tries to send to a text file.

Nothing is sent: every provider reply is fake. Search the text file for the surname and the ID.
Usage: uv run python automation_tests/privacy/record_egress.py <patients_dir> <out_file>
"""
import asyncio, json, os, sys, tempfile
from dataclasses import replace

import httpx

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

if len(sys.argv) != 3:
    sys.exit(__doc__)
PATIENTS_DIR, OUT_FILE = sys.argv[1], sys.argv[2]
for key in ("ANTHROPIC_API_KEY", "COHERE_API_KEY", "PINECONE_API_KEY"):
    os.environ[key] = "fake-key"  # the real keys are never used
CONTROL_WORD = "קלמנטינה"
out = open(OUT_FILE, "w", encoding="utf-8")
count = 0
refused = 0
extraction_reply = {}
stored_vectors = {}


# ---- 1. RECORD: every request passes here, just before it leaves the computer ----
def record(request):
    global count
    count += 1
    body = request.read()
    try:
        text = json.dumps(shorten(json.loads(body)), ensure_ascii=False, indent=1).replace("\\n", "\n")
    except ValueError:
        text = body.decode("utf-8", errors="replace")
    out.write(f"\n===== {count}. {request.method} {request.url} =====\n{text}\n")
    out.flush()


def shorten(value):
    """Replace embedding vectors (lists of numbers) with their length; keep all text."""
    if isinstance(value, dict):
        return {k: shorten(v) for k, v in value.items()}
    if isinstance(value, list):
        if len(value) > 50 and all(isinstance(x, (int, float)) for x in value):
            return f"<{len(value)} numbers>"
        return [shorten(x) for x in value]
    return value


# ---- 2. FAKE REPLY: nothing is really sent, so the app needs some answer ----
def fake_reply(request):
    url, data = str(request.url), json.loads(request.read() or b"{}")
    if "anthropic" in url:
        is_extraction = data["max_tokens"] == 256
        text = json.dumps(extraction_reply) if is_extraction else "[[ANSWER]] fake answer"
        reply = {"id": "x", "type": "message", "role": "assistant", "model": "x", "stop_reason": "end_turn",
                 "content": [{"type": "text", "text": text}], "usage": {"input_tokens": 1, "output_tokens": 1}}
    elif "cohere" in url:
        reply = {"id": "x", "response_type": "embeddings_by_type", "texts": data["texts"],
                 "embeddings": {"float": [[0.1] * 1024]}}
    elif url.endswith("/vectors/upsert"):
        stored_vectors.update({v["id"]: v["metadata"] for v in data["vectors"]})
        reply = {"upsertedCount": len(data["vectors"])}
    elif url.endswith("/query"):
        reply = {"namespace": "", "matches": [{"id": i, "score": 0.9, "metadata": m} for i, m in stored_vectors.items()]}
    else:
        reply = {"name": "rag-index", "dimension": 1024, "metric": "cosine", "host": "fake-index.pinecone.io",
                 "status": {"ready": True, "state": "Ready"}, "spec": {"serverless": {"cloud": "aws", "region": "us-east-1"}}}
    return httpx.Response(200, json=reply, request=request)


def handle(self, request):
    record(request)
    return fake_reply(request)


async def handle_async(self, request):
    record(request)
    return fake_reply(request)


httpx.HTTPTransport.handle_request = handle
httpx.AsyncHTTPTransport.handle_async_request = handle_async


# ---- 3. LOCK: any connection that does not go through httpx is refused and written down ----
def refuse_external(address):
    global refused
    if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1", "localhost", "", None):
        refused += 1
        out.write(f"\n===== OTHER CONNECTION REFUSED: {address} =====\n")
        out.flush()
        raise OSError("blocked by record_egress")


def lock(event, args):
    """Python calls this before every regular socket operation."""
    if event in ("socket.connect", "socket.sendto", "socket.sendmsg"):
        refuse_external(args[1])
    elif event == "socket.getaddrinfo":
        refuse_external((args[0], args[1]))


sys.addaudithook(lock)

# Async connections on Windows do not reach the hook above, so they are locked separately
if sys.platform == "win32":
    from asyncio.windows_events import IocpProactor

    real_connect, real_sendto = IocpProactor.connect, IocpProactor.sendto

    def locked_connect(self, conn, address):
        refuse_external(address)
        return real_connect(self, conn, address)

    def locked_sendto(self, conn, buf, flags=0, addr=None):
        refuse_external(addr)
        return real_sendto(self, conn, buf, flags, addr)

    IocpProactor.connect, IocpProactor.sendto = locked_connect, locked_sendto


# ---- 4. RUN THE REAL APP: the same functions the buttons on the screen call ----
from app.config import get_config
from app.deidentification.reid_map import load
from app.generation.qa import run_query
from app.ingestion.pipeline import run_ingestion
from app.storage import db
from app.storage.pinecone_client import init_pinecone

QUESTIONS = [
    ("summarize", {"template_type": "diagnosis"}),
    ("summarize", {"template_type": "clinic_visit_summary"}),
    ("summarize", {"template_type": "treatment_plan"}),
    ("find_specific", {"topic": "שפה"}),
    ("find_specific", {"session_order": "first", "session_count": 1}),
    ("check_domain", {"topic": "זיכרון שמיעתי"}),
    ("compare_progress", {}),
    ("compare_progress", {"date_from": "2026-03-10"}),
    ("goals_progress", {}),
    ("compare_documents", {"template_type": "diagnosis"}),
    ("get_age", {}),
]


async def main(work):
    config = replace(get_config(), patients_roots=[PATIENTS_DIR], data_dir=work)
    db_path, map_path = os.path.join(work, "clinical_rag.db"), os.path.join(work, "reid_map.json")
    db.init_db(db_path)
    index = init_pinecone(config.pinecone_api_key, config.pinecone.index_name)

    out.write("\n########## LOADING THE DOCUMENTS ##########\n")
    for path, result in await run_ingestion([PATIENTS_DIR], config, load(map_path), db_path, index):
        print(result.status, os.path.basename(path), result.message or "")

    for patient in db.get_patient_list(db_path):
        for intent, details in QUESTIONS:
            extraction_reply.clear()
            extraction_reply.update({"intent": intent, **details})
            out.write(f"\n########## QUESTION: {intent} {details} ##########\n")
            await run_query(f"מה המצב? {CONTROL_WORD}", patient["patient_id"], config, db_path, index, map_path)
    print(count, "requests written to", OUT_FILE)
    print(refused, "other connections refused")


with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as work_dir:
    asyncio.run(main(work_dir))
out.close()
