"""Opt-in local JSON exports stored outside the repository with private modes."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
from tempfile import TemporaryDirectory
from typing import Any

from .config import MOCK_BASE_URL, PRODUCTION_BASE_URL, SANDBOX_BASE_URL
from .fhir_client import resolve_next_url
from .presets import PRESETS, valid_patient_id
from .queries import linked_attachments, validate_bundle_patient, validate_resource_patient
from .session_store import BrowserSession, QueryResult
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
            "request_count": len(query.request_events), "preset_key": query.preset_key,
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


def saved_exports() -> list[Path]:
    """Find app-generated directories without following links or reading patient records."""
    root = private_data_root()
    if not root.exists():
        return []
    if root.is_symlink():
        raise ValueError("Unexpected export directory.")
    folders = [root]
    for pattern in ("mock|sandbox|production", "[0-9a-f]{16}", "[0-9a-f]{16}", "[0-9a-f]{24}"):
        folders = [child for parent in folders for child in parent.iterdir()
                   if re.fullmatch(pattern, child.name) and not child.is_symlink() and child.is_dir()]
    return sorted(folders, key=lambda folder: folder.stat().st_mtime, reverse=True)


def _read_json(path: Path, limit: int) -> Any:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError("Missing or invalid export file.")
    return json.loads(path.read_text(encoding="utf-8"))


def load_export(export_id: str, session: BrowserSession) -> None:
    """Restore a single snapshot into an empty session. Never follow saved paging links."""
    if not _is_export_id(export_id):
        raise ValueError("Invalid export identifier.")
    path, = [folder for folder in saved_exports() if folder.name == export_id]
    manifest = _read_json(path / "manifest.json", 4 * 1024 * 1024)
    mode = manifest["environment"]
    base = manifest["fhir_base_url"]
    patient_id = manifest["patient_context"]
    sources = {"mock": MOCK_BASE_URL, "sandbox": SANDBOX_BASE_URL, "production": PRODUCTION_BASE_URL}
    if (manifest["schema_version"] != 1 or base != sources[mode] or not valid_patient_id(patient_id)
            or path.parent != _partition(private_data_root(), mode, base, patient_id)):
        raise ValueError("Export source or patient mismatch.")
    datetime.fromisoformat(manifest["exported_at"])
    items = manifest["completeness"]
    count = manifest["response_page_count"]
    events = _read_json(path / "requests.json", 8 * 1024 * 1024)
    if (not isinstance(items, list) or len(items) != manifest["query_count"]
            or not isinstance(events, list) or not 1 <= len(events) <= 500
            or not 1 <= count <= len(events) or (path / "responses").is_symlink()):
        raise ValueError("Invalid snapshot counts.")
    for event in events:
        if (event["method"] != "GET" or not event["url"].startswith(base + "/")
                or type(event["status"]) is not int):
            raise ValueError("Unexpected request metadata.")
    # Export JSON is indented and can be larger than the original HTTP responses.
    remaining = 256 * 1024 * 1024
    pages = []
    for index in range(1, count + 1):
        file = path / "responses" / f"{index:04d}.json"
        pages.append(_read_json(file, remaining))
        remaining -= file.stat().st_size
    patient = pages[0]
    if (patient["resourceType"] != "Patient" or patient["id"] != patient_id or events[0]["status"] != 200
            or events[0]["url"] != f"{base}/Patient/{patient_id}"):
        raise ValueError("Saved patient mismatch.")

    queries = []
    links = {}
    loaded = set()
    page_index = request_index = 1
    for item in items:
        size = item["pages"]
        if type(size) is not int or size < 0 or page_index + size > count:
            raise ValueError("Invalid page count.")
        query_pages = pages[page_index:page_index + size]
        # Original v1 snapshots recorded only page counts. A failed GET can have no page.
        requests = item.get("request_count", max(1, size))
        if ("request_count" not in item and size and item["partial"] and not item["has_next_page"]
                and query_pages[-1].get("resourceType") == "Bundle"
                and request_index + size < len(events)):
            next_event = events[request_index + size]
            if any(link.get("relation") == "next" and link.get("url") == next_event["url"]
                   for link in query_pages[-1].get("link", [])):
                requests += 1
        if (type(requests) is not int
                or not max(1, size) <= requests <= size + 1 or request_index + requests > len(events)):
            raise ValueError("Invalid query counts.")
        label = item["query"]
        url = events[request_index]["url"]
        if url.startswith(base + "/Binary/"):
            key, kind = "binary", "Binary"
        else:
            key = item.get("preset_key") or next((k for k, p in PRESETS.items() if p.label == label), "")
            kind = PRESETS[key].resource_type
            if not url.startswith(f"{base}/{kind}?"):
                raise ValueError("Unexpected search resource.")
        if item["reported_total"] is not None and type(item["reported_total"]) is not int:
            raise ValueError("Invalid resource total.")
        query = QueryResult(str(len(queries)), label, url, resource_type=kind, preset_key=key,
                            pages=query_pages,
                            request_events=events[request_index:request_index + requests],
                            total=item["reported_total"], partial_reason=item["partial_reason"])
        for page in query.pages:
            resource_type = page.get("resourceType")
            if resource_type in (None, "OperationOutcome"):
                continue
            if kind == "Binary" and resource_type == "Binary":
                if (not re.fullmatch(r"[A-Za-z0-9._-]{1,200}", page["id"])
                        or url != f"{base}/Binary/{page['id']}" or url not in links):
                    raise ValueError("Unlinked attachment.")
                validate_resource_patient(page, patient_id, base, linked_binary=True)
                query.attachment_reference = links[url]
                loaded.add(links[url])
            elif resource_type == "Bundle" and kind != "Binary":
                validate_bundle_patient(page, kind, patient_id, base)
            else:
                raise ValueError("Unexpected response type.")
        if kind == "DocumentReference":
            for ref in linked_attachments(query):
                try:
                    resolved = resolve_next_url(base + "/", ref, base, synthetic=mode == "mock")
                except ValueError:
                    continue  # Unsupported links have no local Binary response.
                links[resolved] = ref
        if (query.unique_resource_count != item["unique_resources"]
                or len(query.resources) != item["resources_fetched"]):
            raise ValueError("Incomplete saved response.")
        queries.append(query)
        page_index += size
        request_index += requests
    if page_index != count or request_index != len(events):
        raise ValueError("Export file counts do not match.")
    session.saved_manifest = manifest
    session.patient_id = patient_id
    session.patient = session.patient_response = patient
    session.patient_request = events[0]
    session.queries = queries
    session.loaded_attachments = loaded
    session.request_history = events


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

