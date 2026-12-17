"""Opt-in local JSON exports stored outside the repository with private modes."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
from tempfile import TemporaryDirectory
from typing import Any

from .config import PRODUCTION_BASE_URL
from .queries import linked_attachments
from .session_store import BrowserSession
from .smart_auth import SENSITIVE_KEYS



def private_data_root() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    elif os.uname().sysname == "Darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / "PersonalFHIRExplorer" / "exports"


def _without_secrets(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _without_secrets(item) for key, item in value.items()
                if key.lower() not in SENSITIVE_KEYS}
    if isinstance(value, list):
        return [_without_secrets(item) for item in value]
    return value


def _write_json(path: Path, value: Any) -> None:
    with path.open("x", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    path.chmod(0o600)


def _partition(root: Path, mode: str, base_url: str, patient_id: str) -> Path:
    server_key = hashlib.sha256(base_url.encode("utf-8")).hexdigest()[:16]
    patient_key = hashlib.sha256(f"{base_url}\0{patient_id}".encode("utf-8")).hexdigest()[:16]
    return root / mode / server_key / patient_key


def write_export(session: BrowserSession, mode: str, base_url: str,
                 root: Path | None = None) -> Path:
    """Publish a complete export only after all files have been written."""
    if not session.patient_id or not session.patient or not session.patient_confirmed:
        raise ValueError("Confirm patient identity before exporting.")
    if mode not in {"mock", "sandbox", "production"} or (session.mode and session.mode != mode):
        raise ValueError("Export environment mismatch.")
    if mode == "production" and (session.mode != mode or base_url != PRODUCTION_BASE_URL
                                 or session.patient.get("id") != session.patient_id):
        raise ValueError("Production export patient or server mismatch.")

    root = root or private_data_root()
    partition = _partition(root, mode, base_url, session.patient_id)
    for directory in (root, root / mode, partition.parent, partition):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory.chmod(0o700)

    destination = partition / secrets.token_hex(12)
    with TemporaryDirectory(prefix=".export-", dir=partition) as staging:
        path = Path(staging)
        _write_export_files(path, session, mode, base_url)
        path.rename(destination)
    return destination


def _write_export_files(destination: Path, session: BrowserSession, mode: str, base_url: str) -> None:
    (destination / "responses").mkdir(mode=0o700)
    page_index = 1
    if session.patient_response is not None:
        _write_json(destination / "responses" / f"{page_index:04d}.json", session.patient_response)
        page_index += 1
    for query in session.queries:
        for page in query.pages:
            # Preserve clinical fields such as "code" and "state" in the FHIR JSON.
            _write_json(destination / "responses" / f"{page_index:04d}.json", page)
            page_index += 1
    completeness = []
    for query in session.queries:
        reason = query.incomplete_reason
        item = {
            "query": query.label, "pages": len(query.pages),
            "resources_fetched": len(query.resources), "unique_resources": query.unique_resource_count,
            "reported_total": query.total, "total_conflict": query.total_conflict,
            "has_next_page": bool(query.next_url), "results_limited": query.results_limited,
            "partial": bool(reason), "partial_reason": reason,
        }
        if query.resource_type == "DocumentReference":
            links = linked_attachments(query)
            item["attachment_links"] = len(links)
            item["attachments_loaded"] = len(session.loaded_attachments.intersection(links))
        completeness.append(item)
    manifest = {
        "schema_version": 1,
        "environment": mode,
        "fhir_base_url": base_url,
        "patient_context": session.patient_id,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "query_count": len(session.queries),
        "response_page_count": page_index - 1,
        "completeness": completeness,
        "note": "FHIR responses may contain sensitive health information. Store and delete carefully.",
    }
    _write_json(destination / "manifest.json", manifest)
    request_events = ([session.patient_request] if session.patient_request else [])
    request_events.extend(event for query in session.queries for event in query.request_events)
    _write_json(destination / "requests.json", _without_secrets(request_events))


def list_exports(root: Path | None = None, mode: str = "mock", base_url: str = "",
                 patient_id: str = "") -> list[Path]:
    root = root or private_data_root()
    if not patient_id or mode not in {"mock", "sandbox", "production"}:
        return []
    partition = _partition(root, mode, base_url, patient_id)
    if not partition.exists():
        return []
    return sorted((path for path in partition.iterdir()
                   if _is_export_id(path.name) and not path.is_symlink() and path.is_dir()),
                  key=lambda path: path.stat().st_mtime, reverse=True)


def _is_export_id(value: str) -> bool:
    return len(value) == 24 and all(char in "0123456789abcdef" for char in value)


def delete_export(export_id: str, root: Path | None = None, mode: str = "mock",
                  base_url: str = "", patient_id: str = "") -> bool:
    """Delete only a generated export directly inside the app's export directory."""
    if not _is_export_id(export_id):
        raise ValueError("Invalid export identifier.")
    root = root or private_data_root()
    if not patient_id or mode not in {"mock", "sandbox", "production"}:
        return False
    partition = _partition(root, mode, base_url, patient_id)
    target = partition / export_id
    if target.is_symlink() or not target.is_dir():
        return False
    shutil.rmtree(target)
    return True

