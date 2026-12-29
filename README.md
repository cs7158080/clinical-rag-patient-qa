# Clinical RAG — Patient Q&A System

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![LlamaIndex](https://img.shields.io/badge/LlamaIndex-RAG-0088CC)
![Claude](https://img.shields.io/badge/LLM-Claude%20Haiku%204.5-D97757?logo=anthropic&logoColor=white)
![Cohere](https://img.shields.io/badge/Embeddings-Cohere-39594D)
![Pinecone](https://img.shields.io/badge/Vector%20DB-Pinecone-000000?logo=pinecone&logoColor=white)
![FastAPI](https://img.shields.io/badge/API-FastAPI-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/UI-React-0F6276?logo=react&logoColor=white)

A retrieval-augmented generation system for a speech-language pathology clinic. The system allows the clinician to ask natural-language questions in Hebrew about patient records and receive grounded answers drawn directly from the patient files.

## Why I built this

A speech-language clinic I work with was managing patient records as a folder of `.docx` files per patient — diagnosis reports, visit summaries, treatment plans — searched by hand whenever a clinician needed to answer a question like "what treatment approach did we agree on in March?" or "which sessions covered articulation exercises?". I built this as a real tool for that clinic: a Hebrew-language Q&A system that retrieves and grounds its answers strictly in the patient's own documents, with a hard requirement that no real patient data ever leaves the local machine in identifiable form — everything is de-identified before indexing and re-identified only when displaying the final answer back to the clinician.

## Purpose

Patient data is stored as `.docx` files organized in a folder per patient. The system ingests those files, de-identifies them, stores structured metadata in a local SQLite database, and indexes treatment-plan content in Pinecone for semantic search. Queries are answered by Claude Haiku 4.5, strictly from retrieved context.

Supported document types: diagnosis reports, clinic visit summaries, treatment plans.

All patient data is de-identified before leaving the local machine. Real names and identifiers are stored in a local re-identification map and are re-applied to answers after generation.

## Demo

> Screenshots below use fully synthetic patient data created for demonstration purposes — no real patient information appears in this repository.

**Ask a question in Hebrew, get an answer grounded in the patient's documents:**
![Generate summary tab](docs/screenshots/demo-summary-tab.png)

**Generate a clinic visit summary document from a date range:**

![Q&A tab](docs/screenshots/demo-qa-tab.png)

## Setup (first run)

1. Copy `.env.example` to `.env` and fill in your API keys:
   ```
   COHERE_API_KEY=...
   ANTHROPIC_API_KEY=...
   PINECONE_API_KEY=...
   ```

2. Edit `config.yaml` to set `patients_root` to the path of your patient files folder — a single path, or a YAML list of paths to scan several folders. A patient folder with the same name in more than one root is treated as the same patient.

3. Double-click `setup.bat`. It installs Python and the dependencies, checks the NER model,
   initializes the database, opens `.env` in Notepad if it is missing, creates a
   **"מערכת שאלות ותשובות"** shortcut on the desktop and in the Start menu, and schedules the
   daily load reminder (Task Scheduler task "ClinicalQA Load Reminder", Sun–Thu at
   `load_reminder.time` in `config.yaml`, default 08:30; a missed time pops up after the next
   logon). The reminder appears only if no load ran that day (`data/last_load.json`).

   The shortcut points to the folder `setup.bat` was run from — if the project folder is
   moved, run `setup.bat` again.

## Daily use

Double-click the **מערכת שאלות ותשובות** icon (desktop or Start menu). The app opens in its
own window — no console, no browser. Closing the window shuts everything down. Opening it
again while it is already running just brings the existing window to the front.

If something goes wrong at startup (missing `.env`, port in use, no connection to Pinecone…)
a Hebrew message explains what to do; details are in `logs/desktop.log`.

## Installing at a client

The client has no Git, so the app ships as a ZIP built from the merged code plus the NER model.

1. **Build** — on the developer machine, from the main project folder (the one that has `models/`):
   ```
   uv run python scripts/build_release.py
   ```
   Output: `dist/ClinicalQA-<date>-<commit>.zip` (~390 MB). It packages `origin/main` and refuses
   to produce a ZIP that lacks the model or contains `.env`, `data/`, `logs/` or `.venv/`.
2. **Before the session** — the client opens her own Anthropic, Cohere and Pinecone accounts
   (billed to the clinic). See the Hebrew guide, section 1.
   **NetFree:** the client PC is filtered. Ask NetFree to allow `api.cohere.com`,
   `api.anthropic.com` and the Pinecone hosts (`*.pinecone.io`) — the app always needs them.
   For the install itself also `astral.sh`, `github.com` (uv and its Python), `pypi.org` and
   `files.pythonhosted.org`; updates need only the two PyPI hosts. A blocked call shows a Hebrew
   message naming the host to open.
3. **At the client** (in person or remote desktop):
   1. Extract the ZIP with the destination set to `C:\` → `C:\ClinicalQA` (short path, no Hebrew).
   2. Edit `C:\ClinicalQA\config.yaml` and set `patients_root` to the clinic's patient folder(s).
   3. Double-click `setup.bat`. When Notepad opens `.env`, paste the three keys from the
      client's dashboards, save and close.
   4. Set a monthly spending limit in the Anthropic Console (and in the others where available).
   5. Open the app from the desktop icon, load the files (tab "טעינת קבצים") and ask one test
      question.
   6. Show the client the Hebrew user guide, `User-Guide.html`, in the install folder.

## Updating a client install

1. **Build** the code-only ZIP (no model, a few MB):
   ```
   uv run python scripts/build_release.py --update
   ```
   Output: `dist/ClinicalQA-update-<date>-<commit>.zip`. A full release ZIP works too.
2. **At the client** (remote desktop): close the app, copy the ZIP into `C:\ClinicalQA` and
   drag it onto `update.bat` (with no ZIP given it takes the newest `ClinicalQA-*.zip` there).
   It refuses while the app is running, shows installed → new version, backs up the code it
   replaces plus `data/` to `backups/<timestamp>/` (last 3 kept), replaces the code
   (`app/`, `scripts/`, `tests/`, `tamplates/` are mirrored; `data/`, `.env`, `config.yaml`,
   `logs/` and `models/` are kept — `models/` is replaced only if the ZIP has it), lists new
   `config.yaml` keys (code defaults apply), then runs `setup.bat /quiet`. If setup fails, the
   previous code and `data/` are restored automatically.
   **Install older than this mechanism** (no `update.bat` / `app\updater.py` yet): copy those two
   files from the ZIP into `C:\ClinicalQA` first, then drag the ZIP onto `update.bat` as above.
   Keep the ZIP's built name (no `%`, `&` or `^` in the path). Release ZIPs built before
   `update.bat` existed cannot be applied with it — go back past this version with
   `/rollback` or a manual extract.
3. **Roll back** by hand: `update.bat /rollback` restores the code from the last backup (not
   `data/` — its pre-update copy stays in the backup folder).

**Developers:** `start.bat` still runs the app with a console; open `http://localhost:7860`.

### User interface

`app/api/` is a FastAPI layer over the engine; `frontend/` is the React source. The built UI is
committed in `app/ui/web`, because client machines have no Node. After changing `frontend/`:

```
cd frontend
npm ci
npm run dev      # live reload on http://localhost:5173, needs the app running on port 7860
npm test
npm run build    # writes app/ui/web - commit it together with the source
```

The previous Gradio UI is kept as a fallback: set `ui: "gradio"` in `config.yaml` and restart.

- Tab 1 (Q&A): select a patient, type a question in Hebrew, click Submit.
- Tab 2 (Generate summary): select a patient and a session date, click Generate to create a clinic visit summary `.docx` in the patient folder.

## Directory structure

```
.
├── app/                    # Application source code
│   ├── ingestion/          # Document parsers (Family A and B adapters)
│   ├── deidentification/   # De-id pass 1, NER, validation pass 2, re-id map
│   ├── storage/            # SQLite schema/CRUD and Pinecone client
│   ├── query/              # LLM extraction, intent routing, retrieval
│   ├── generation/         # Q&A workflow and generate-summary workflow
│   ├── prompts/            # All prompt templates (centralized)
│   ├── api/                # FastAPI layer served to the React UI
│   └── ui/                 # Built React UI (web/), file listing, fallback Gradio UI
├── frontend/               # React source (not shipped to the client)
├── evaluation/             # LLM-as-judge evaluation runner
├── tests/                  # Unit and E2E tests (synthetic data only)
├── scripts/                # Dev tools: release ZIP build, ingestion dry run, egress audit
├── models/                 # ONNX NER model (`python -m app.setup ner`), gitignored; shipped in the release ZIP
├── data/                   # Runtime data (SQLite DB, re-id map) — gitignored
├── logs/                   # Rotating log files — gitignored
├── config.yaml             # Non-secret configuration
├── .env.example            # API key template
├── pyproject.toml          # Project dependencies (uv)
├── setup.bat               # First-time setup script (shortcuts, daily reminder); `/quiet` for update.bat
├── update.bat              # Apply a release ZIP to an installed copy (backup + rollback)
├── create_shortcut.ps1     # Desktop + Start menu shortcut (called by setup.bat)
├── start.bat               # Developer launch script (with console)
└── User-Guide.html         # Hebrew end-user guide for the clinic
```

## Requirements

- Python 3.11+
- [uv](https://github.com/astral-sh/uv) package manager
- Cohere API key (embeddings)
- Anthropic API key (Claude Haiku)
- Pinecone API key (vector store)
