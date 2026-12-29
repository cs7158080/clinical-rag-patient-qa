"""FastAPI app: the JSON API plus the built React UI (app/ui/web), on localhost only."""
import logging
import mimetypes
import os
import secrets
import threading
from typing import Literal, Optional

import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.api import actions
from app.api.actions import ActionContext

logger = logging.getLogger(__name__)

WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui", "web")
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]
# Answers hold patient data: the page may not contact any other address.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "font-src 'self' data:; frame-ancestors 'none'; form-action 'none'; base-uri 'none'"
)

UI_FILE_TYPES = (("text/javascript", ".js"), ("text/css", ".css"), ("font/woff2", ".woff2"))


class Patient(BaseModel):
    id: str
    name: str


class FileList(BaseModel):
    files: list[str]
    message: str


class OpenFileRequest(BaseModel):
    file: str


class ActionReply(BaseModel):
    ok: bool
    message: str


class QuestionRequest(BaseModel):
    patient_id: str
    question: str


class AnswerReply(BaseModel):
    ok: bool
    answer: str


class LoadItem(BaseModel):
    name: str
    status: Literal["ok", "skipped", "ignored", "blocked", "error"]
    message: str
    warnings: list[str]
    can_retry: bool


class LoadRequest(BaseModel):
    retry_blocked: bool = False


class LoadProgress(BaseModel):
    current: int
    total: int
    name: str


class LoadReply(BaseModel):
    ok: bool
    summary: str
    items: list[LoadItem]
    notice: str


class LoadState(BaseModel):
    at: Optional[str]
    progress: Optional[LoadProgress]


def create_api(ctx: ActionContext, token: str, web_dir: str = WEB_DIR) -> FastAPI:
    """*token* is new on every start and known only to the app's own page."""
    # The Windows registry can map .js to text/plain, and browsers then refuse to run the UI.
    # Set here and not at import: other libraries may reset the mimetypes table.
    for mime_type, extension in UI_FILE_TYPES:
        mimetypes.add_type(mime_type, extension)

    # No /docs page: it loads its scripts from a public CDN.
    api = FastAPI(title="Clinical Q&A", docs_url=None, redoc_url=None, openapi_url=None)

    @api.middleware("http")
    async def guard_requests(request: Request, call_next):
        # Another website open in a browser must not be able to trigger actions here.
        origin = request.headers.get("origin")
        if origin and origin != f"http://{request.headers.get('host')}":
            return JSONResponse({"detail": "forbidden origin"}, status_code=403)
        # Origin is missing on some requests and on every other program's; the token is not.
        is_api = request.url.path.startswith("/api/")
        sent = request.headers.get("x-app-token", "")
        if is_api and not secrets.compare_digest(sent.encode(), token.encode()):
            return JSONResponse({"detail": "missing or wrong token"}, status_code=403)
        response = await call_next(request)
        if is_api or request.url.path == "/":
            response.headers["Cache-Control"] = "no-store"  # patient data; and new UI after an update
        response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    api.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)

    @api.get("/api/patients")
    def get_patients() -> list[Patient]:
        return actions.list_patients(ctx)

    @api.get("/api/patients/{patient_id}/files")
    def get_files(patient_id: str) -> FileList:
        return actions.list_files(ctx, patient_id)

    @api.post("/api/patients/{patient_id}/files/open")
    def post_open_file(patient_id: str, body: OpenFileRequest) -> ActionReply:
        return actions.open_file(ctx, patient_id, body.file)

    @api.post("/api/questions")
    async def post_question(body: QuestionRequest) -> AnswerReply:
        return await actions.ask(ctx, body.patient_id, body.question)

    @api.get("/api/load")
    def get_load_state() -> LoadState:
        return {"at": actions.last_load(ctx), "progress": actions.load_progress()}

    @api.post("/api/load")
    async def post_load(body: LoadRequest = LoadRequest()) -> LoadReply:
        return await actions.load_files(ctx, body.retry_blocked)

    api.mount("/", StaticFiles(directory=web_dir, html=True), name="web")
    return api


class ApiServer:
    """Runs the API, in the calling thread or in the background."""

    def __init__(self, api: FastAPI):
        self.api = api
        self._server: Optional[uvicorn.Server] = None
        self._thread: Optional[threading.Thread] = None

    def launch(self, host: str, port: int, background: bool = False) -> None:
        # log_config=None: uvicorn's own config needs a console, which pythonw.exe lacks.
        self._server = uvicorn.Server(uvicorn.Config(
            self.api, host=host, port=port, log_config=None, access_log=False
        ))
        if not background:
            self._server.run()
            return
        self._thread = threading.Thread(target=self._server.run, name="api-server", daemon=True)
        self._thread.start()

    def close(self, timeout_s: float = 5) -> None:
        if self._server:
            self._server.should_exit = True
        if self._thread:
            self._thread.join(timeout_s)
