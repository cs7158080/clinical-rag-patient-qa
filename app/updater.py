"""
updater.py — Apply a release ZIP over an installed copy of the app (F9). Driven by update.bat.

    python -m app.updater apply [zip]     replace the code from the ZIP (backup first)
    python -m app.updater rollback        restore the latest backup (code only)
    python -m app.updater rollback --auto restore code AND data/ (update.bat, after a failed setup)
    python -m app.updater notify <ok|failed|rolledback|rollback_ok>   Hebrew result box

Decisions (DELIVERY.md, F9-1..F9-7):
- ZIP = build_release.py output (code-only `--update` or full); found from the argument
  (drag-and-drop onto update.bat) or the newest ClinicalQA-*.zip in the install folder.
- Never touched: data/ (DB, reid_map.json), logs/, .venv/, backups/, .env, config.yaml.
  models/ is replaced only when the ZIP contains it.
- Code folders (app/, scripts/, tests/, tamplates/ — and models/ when shipped) are mirrored:
  files missing from the ZIP are removed. Root files are overwritten.
- Before any change: backup of every file that will be overwritten or removed, plus data/,
  under backups/<timestamp>/; a failure while copying restores it at once. Last 3 kept.
- Refuses while the app is running (port 7860 busy).
- Console output stays English (Hebrew breaks on cmd code pages); the final result is a
  short Hebrew message box.
"""

import datetime
import glob
import json
import os
import shutil
import socket
import sys
import zipfile
from dataclasses import dataclass, field
from typing import Optional

import yaml

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOP = "ClinicalQA"
ZIP_PATTERN = f"{TOP}-*.zip"
KEEP_DIRS = ("data", "logs", ".venv", "backups", ".git", ".claude")
KEEP_FILES = ("config.yaml",)
MIRROR_DIRS = ("app", "scripts", "tests", "tamplates")
MODELS_DIR = "models"
BACKUP_DIR = "backups"
MAX_BACKUPS = 3
REQUIRED = ("VERSION", "setup.bat", "update.bat", "pyproject.toml", "uv.lock", "app/desktop.py")
SERVER_HOST = "127.0.0.1"
SERVER_PORT = 7860  # app.main.SERVER_PORT (not imported: app.main pulls in gradio)
NO_DIALOG_ENV = "CLINICALQA_NO_DIALOG"  # test hook: print the result instead of a message box

NOTIFY_MESSAGES = {
    "ok": "העדכון הושלם בהצלחה. אפשר לפתוח את המערכת.",
    "failed": "העדכון לא הושלם. המערכת לא שונתה או שוחזרה לגרסה הקודמת — יש לפנות לתמיכה.",
    "rolledback": "העדכון נכשל והגרסה הקודמת שוחזרה. יש לפנות לתמיכה.",
    "rollback_ok": "הגרסה הקודמת שוחזרה בהצלחה.",
}


class UpdateError(Exception):
    """The update cannot run; the message says what to do (English, console)."""


@dataclass
class UpdatePlan:
    write: list = field(default_factory=list)   # rel paths extracted from the ZIP
    remove: list = field(default_factory=list)  # rel paths deleted from the install


# ---------------------------------------------------------------------------
# Selecting and reading the ZIP
# ---------------------------------------------------------------------------

def find_update_zip(arg: Optional[str], install_dir: str) -> str:
    """The ZIP given on the command line, else the newest ClinicalQA-*.zip in install_dir."""
    if arg:
        if not os.path.isfile(arg):
            raise UpdateError(f"update file not found: {arg}")
        if not arg.lower().endswith(".zip"):
            raise UpdateError(f"not a ZIP file: {arg}")
        return os.path.abspath(arg)
    candidates = glob.glob(os.path.join(install_dir, ZIP_PATTERN))
    if not candidates:
        raise UpdateError(
            f"no update ZIP given and no {ZIP_PATTERN} in {install_dir} - "
            "drag the ZIP onto update.bat or copy it into the install folder"
        )
    return max(candidates, key=os.path.getmtime)


def zip_members(zf: zipfile.ZipFile) -> dict:
    """{rel path: name in ZIP} for every file under ClinicalQA/. Rejects unsafe or incomplete ZIPs."""
    members = {}
    for name in zf.namelist():
        if name.endswith("/"):
            continue
        if not name.startswith(TOP + "/"):
            raise UpdateError(f"unexpected entry outside {TOP}/: {name}")
        rel = name[len(TOP) + 1:]
        parts = rel.split("/")
        if rel.startswith("/") or ":" in rel or ".." in parts or "\\" in rel:
            raise UpdateError(f"unsafe path in ZIP: {name}")
        members[rel] = name
    missing = [r for r in REQUIRED if r not in members]
    if missing:
        raise UpdateError(f"not a ClinicalQA release ZIP, missing: {', '.join(missing)}")
    return members


def is_kept(rel: str) -> bool:
    """True for paths the update never writes or removes (client data and settings)."""
    parts = rel.split("/")
    name = parts[-1]
    if parts[0] in KEEP_DIRS:
        return True
    if len(parts) == 1 and (rel in KEEP_FILES or (name.startswith(".env") and name != ".env.example")):
        return True
    return "__pycache__" in parts


def _existing_files(install_dir: str, top: str) -> list:
    base = os.path.join(install_dir, top)
    found = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        for fn in filenames:
            full = os.path.join(dirpath, fn)
            found.append(os.path.relpath(full, install_dir).replace(os.sep, "/"))
    return found


def plan_update(members, install_dir: str) -> UpdatePlan:
    """What to write and what to remove (mirror the code folders, keep client data)."""
    members = set(members)
    write = sorted(r for r in members if not is_kept(r))
    mirror = list(MIRROR_DIRS)
    if any(r.startswith(MODELS_DIR + "/") for r in members):
        mirror.append(MODELS_DIR)
    remove = sorted(
        rel for top in mirror for rel in _existing_files(install_dir, top)
        if rel not in members and not is_kept(rel)
    )
    return UpdatePlan(write=write, remove=remove)


# ---------------------------------------------------------------------------
# Backup / restore
# ---------------------------------------------------------------------------

def _copy(src: str, dst: str) -> None:
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(src, dst)


def make_backup(install_dir: str, plan: UpdatePlan, stamp: str) -> str:
    """Copy every file the plan overwrites or removes, plus data/, into backups/<stamp>/."""
    backup = os.path.join(install_dir, BACKUP_DIR, stamp)
    if os.path.exists(backup):
        raise UpdateError(f"backup folder already exists: {backup}")
    created = []
    for rel in plan.write + plan.remove:
        src = os.path.join(install_dir, rel)
        if os.path.isfile(src):
            _copy(src, os.path.join(backup, "files", rel))
        elif rel in plan.write:
            created.append(rel)
    data_dir = os.path.join(install_dir, "data")
    if os.path.isdir(data_dir):
        shutil.copytree(data_dir, os.path.join(backup, "data"))
    os.makedirs(backup, exist_ok=True)
    with open(os.path.join(backup, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump({"created": created}, fh, ensure_ascii=False, indent=1)
    return backup


def list_backups(install_dir: str) -> list:
    """Backup folders, oldest first (names are sortable timestamps)."""
    root = os.path.join(install_dir, BACKUP_DIR)
    if not os.path.isdir(root):
        return []
    return [os.path.join(root, d) for d in sorted(os.listdir(root))
            if os.path.isfile(os.path.join(root, d, "manifest.json"))]


def restore_backup(backup: str, install_dir: str, with_data: bool) -> None:
    """Undo an update: remove files it created, copy the saved files back (and data/)."""
    with open(os.path.join(backup, "manifest.json"), encoding="utf-8") as fh:
        manifest = json.load(fh)
    for rel in manifest.get("created", []):
        path = os.path.join(install_dir, rel)
        if os.path.isfile(path):
            os.remove(path)
    files = os.path.join(backup, "files")
    if os.path.isdir(files):
        shutil.copytree(files, install_dir, dirs_exist_ok=True)
    if with_data and os.path.isdir(os.path.join(backup, "data")):
        shutil.copytree(os.path.join(backup, "data"), os.path.join(install_dir, "data"),
                        dirs_exist_ok=True)


def prune_backups(install_dir: str, keep: int = MAX_BACKUPS) -> list:
    """Delete all but the newest *keep* backups; return the removed folders."""
    old = list_backups(install_dir)[:-keep] if keep else list_backups(install_dir)
    for path in old:
        shutil.rmtree(path)
    return old


# ---------------------------------------------------------------------------
# Version / config reporting
# ---------------------------------------------------------------------------

def parse_version(text: str) -> dict:
    """VERSION file (key=value lines) → dict."""
    out = {}
    for line in (text or "").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            out[key.strip()] = value.strip()
    return out


def version_warning(old: dict, new: dict) -> Optional[str]:
    """Warning text when the new release is older than the installed one (ISO dates)."""
    if old.get("date") and new.get("date") and new["date"] < old["date"]:
        return (f"WARNING: the update ({new['date']}) is OLDER than the installed "
                f"version ({old['date']}) - continuing (intentional downgrade?)")
    return None


def _dotted_keys(mapping: dict, prefix: str = "") -> set:
    keys = set()
    for key, value in (mapping or {}).items():
        dotted = f"{prefix}{key}"
        keys.add(dotted)
        if isinstance(value, dict):
            keys |= _dotted_keys(value, dotted + ".")
    return keys


def new_config_keys(new_config_text: str, client_config_path: str) -> list:
    """Keys in the release's config.yaml that the client's config.yaml lacks (F9-4: report only)."""
    new = yaml.safe_load(new_config_text) or {}
    client = {}
    if os.path.isfile(client_config_path):
        with open(client_config_path, encoding="utf-8") as fh:
            client = yaml.safe_load(fh) or {}
    return sorted(_dotted_keys(new) - _dotted_keys(client))


def app_running(host: str = SERVER_HOST, port: int = SERVER_PORT) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        return s.connect_ex((host, port)) == 0


# ---------------------------------------------------------------------------
# Apply
# ---------------------------------------------------------------------------

def apply_update(zip_path: str, install_dir: str, stamp: Optional[str] = None) -> str:
    """Back up, then replace the code from *zip_path*. Returns the backup folder.
    Any failure while changing files restores the backup before re-raising."""
    if os.path.isdir(os.path.join(install_dir, ".git")):
        raise UpdateError(f"{install_dir} is a git checkout - update it with git, not update.bat")
    stamp = stamp or datetime.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    with zipfile.ZipFile(zip_path) as zf:
        members = zip_members(zf)
        plan = plan_update(members, install_dir)
        backup = make_backup(install_dir, plan, stamp)
        try:
            for rel in plan.write:
                dst = os.path.join(install_dir, rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with zf.open(members[rel]) as src, open(dst, "wb") as out:
                    shutil.copyfileobj(src, out)
            for rel in plan.remove:
                os.remove(os.path.join(install_dir, rel))
        except BaseException:
            restore_backup(backup, install_dir, with_data=False)
            raise
    return backup


def cmd_apply(arg: Optional[str], install_dir: str = ROOT_DIR) -> int:
    if app_running():
        raise UpdateError(f"port {SERVER_PORT} is in use - close the application window "
                          "(or the program using that port) and run update.bat again")
    zip_path = find_update_zip(arg, install_dir)
    print(f"Update file: {zip_path}")
    with zipfile.ZipFile(zip_path) as zf:
        members = zip_members(zf)
        new_version = parse_version(zf.read(members["VERSION"]).decode("utf-8"))
        new_config = zf.read(members["config.yaml"]).decode("utf-8") if "config.yaml" in members else ""
    old_version = {}
    version_file = os.path.join(install_dir, "VERSION")
    if os.path.isfile(version_file):
        with open(version_file, encoding="utf-8") as fh:
            old_version = parse_version(fh.read())
    print(f"Installed: {old_version.get('date', '?')} {old_version.get('commit', '?')}  ->  "
          f"new: {new_version.get('date', '?')} {new_version.get('commit', '?')}")
    warning = version_warning(old_version, new_version)
    if warning:
        print(warning)

    backup = apply_update(zip_path, install_dir)
    print(f"Files replaced. Backup: {backup}")
    for path in prune_backups(install_dir):
        print(f"Old backup removed: {path}")
    if new_config:
        missing = new_config_keys(new_config, os.path.join(install_dir, "config.yaml"))
        if missing:
            print("New config.yaml keys (code defaults apply; add them only to change a value): "
                  + ", ".join(missing))
    return 0


def cmd_rollback(auto: bool, install_dir: str = ROOT_DIR) -> int:
    backups = list_backups(install_dir)
    if not backups:
        raise UpdateError("no backup found - nothing to roll back")
    if not auto and app_running():
        raise UpdateError(f"port {SERVER_PORT} is in use - close the application window "
                          "(or the program using that port) and run update.bat /rollback again")
    restore_backup(backups[-1], install_dir, with_data=auto)
    print(f"Restored code from {backups[-1]}")
    if not auto:
        print(f"data/ was NOT changed. Its pre-update copy is in {os.path.join(backups[-1], 'data')}")
    return 0


def cmd_notify(kind: str) -> int:
    message = NOTIFY_MESSAGES.get(kind, NOTIFY_MESSAGES["failed"])
    if os.environ.get(NO_DIALOG_ENV):  # dry runs: no message box
        print(f"{NO_DIALOG_ENV} set - result box not shown ({kind})")
        return 0
    from app.desktop import MB_ICONERROR, MB_ICONINFORMATION, show_message
    show_message(message, MB_ICONINFORMATION if kind in ("ok", "rollback_ok") else MB_ICONERROR)
    return 0


def main(argv: list) -> int:
    command = argv[0] if argv else ""
    try:
        if command == "apply":
            return cmd_apply(argv[1] if len(argv) > 1 and argv[1] else None)
        if command == "rollback":
            return cmd_rollback(auto="--auto" in argv[1:])
        if command == "notify":
            return cmd_notify(argv[1] if len(argv) > 1 else "failed")
        print("Usage: python -m app.updater apply [zip] | rollback [--auto] | notify <kind>")
        return 2
    except UpdateError as e:
        print(f"ERROR: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
