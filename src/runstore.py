"""Persist a completed scrape so it can be verified later.

Verification needs the before-HTML, the after-HTML and the set of touched
element ids -- all produced during the POST to `/` and otherwise discarded.
Plain files rather than an in-memory dict, so a run survives across worker
processes.
"""

import json
import os
import shutil
import time
import uuid

from . import BASE_DIR

# Beside app.py rather than inside the package, so the source tree stays
# clean and the .gitignore `runs/` rule keeps matching.
STORAGE_FOLDER = os.path.join(BASE_DIR, "runs")
RETENTION_SECONDS = 3600


def create_session_id():
    return uuid.uuid4().hex


def _resolve_session_dir(session_id):
    """Resolve a run directory, refusing anything that escapes STORAGE_FOLDER."""
    if not session_id or not session_id.isalnum():
        return None
    full_path = os.path.abspath(os.path.join(STORAGE_FOLDER, session_id))
    if os.path.dirname(full_path) != os.path.abspath(STORAGE_FOLDER):
        return None
    return full_path


def persist_session(session_id, initial_html, fixed_html, metadata):
    """Write one run to disk and sweep any stale ones."""
    session_dir = _resolve_session_dir(session_id)
    if session_dir is None:
        raise ValueError(f"invalid session id: {session_id!r}")
    os.makedirs(session_dir, exist_ok=True)

    with open(os.path.join(session_dir, "before.html"), "w", encoding="utf-8") as file_out:
        file_out.write(initial_html)
    with open(os.path.join(session_dir, "after.html"), "w", encoding="utf-8") as file_out:
        file_out.write(fixed_html)

    record = dict(metadata)
    record.setdefault("created_at", time.time())
    record["modified_ids"] = sorted(record.get("modified_ids") or [])
    with open(os.path.join(session_dir, "meta.json"), "w", encoding="utf-8") as file_out:
        json.dump(record, file_out, indent=2)

    cleanup_expired_sessions()


def fetch_session(session_id):
    """Return ``(initial_html, fixed_html, metadata)`` or None if it is gone."""
    session_dir = _resolve_session_dir(session_id)
    if session_dir is None or not os.path.isdir(session_dir):
        return None
    try:
        with open(os.path.join(session_dir, "before.html"), encoding="utf-8") as file_in:
            initial_html = file_in.read()
        with open(os.path.join(session_dir, "after.html"), encoding="utf-8") as file_in:
            fixed_html = file_in.read()
        with open(os.path.join(session_dir, "meta.json"), encoding="utf-8") as file_in:
            metadata = json.load(file_in)
    except (OSError, ValueError):
        return None
    return initial_html, fixed_html, metadata


def cleanup_expired_sessions(max_ttl=RETENTION_SECONDS):
    """Delete runs older than `max_ttl` seconds so `runs/` stays bounded."""
    if not os.path.isdir(STORAGE_FOLDER):
        return
    expiration_time = time.time() - max_ttl
    for folder_name in os.listdir(STORAGE_FOLDER):
        folder_path = os.path.join(STORAGE_FOLDER, folder_name)
        if not os.path.isdir(folder_path):
            continue
        try:
            if os.path.getmtime(folder_path) < expiration_time:
                shutil.rmtree(folder_path, ignore_errors=True)
        except OSError:
            pass