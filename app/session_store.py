"""Short-lived in-memory browser sessions and redacted educational events."""

from __future__ import annotations

from asyncio import Lock
from dataclasses import dataclass, field
import secrets
import time
from typing import Any

from .config import AppConfig
from .presets import (ALL_SELECTED_PRESET_KEY, API_OPTIONS, DEFAULT_OBSERVATION_PRESET,
                      PRESETS, api_keys_for_preset)
from .smart_auth import observation_category_grants, patient_scope_allows


@dataclass
class PendingAuthorization:
    state: str
    verifier: str
    challenge: str
    redirect_uri: str
    requested_scope: str
    token_endpoint: str
    created_at: float = field(default_factory=time.time)
    expected_patient_id: str | None = None

    @property
    def expired(self) -> bool:
        return time.time() - self.created_at > 600


@dataclass
class QueryResult:
    query_id: str
    label: str
    request_url: str
    resource_type: str = "Observation"
    preset_key: str = "all"
    pages: list[dict[str, Any]] = field(default_factory=list)
    request_events: list[dict[str, Any]] = field(default_factory=list)
    next_url: str | None = None
    partial_reason: str | None = None
    total: int | None = None
    newest_first: bool = False
    attachment_reference: str | None = None

    @property
    def resources(self) -> list[dict[str, Any]]:
        resources: list[dict[str, Any]] = []
        for page in self.pages:
            if page.get("resourceType") == "Bundle":
                entries = page.get("entry", [])
                if isinstance(entries, list):
                    resources.extend(entry for entry in entries if isinstance(entry, dict)
                                     and isinstance(entry.get("resource"), dict)
                                     and entry["resource"].get("resourceType") != "OperationOutcome")
            elif page.get("resourceType") not in {None, "OperationOutcome"}:
                resources.append({"resource": page})
        return resources

    @property
    def unique_resource_count(self) -> int:
        keys = set()
        unidentified = 0
        for entry in self.resources:
            resource = entry["resource"]
            if not resource.get("id"):
                unidentified += 1
                continue
            keys.add((resource.get("resourceType", ""), resource["id"]))
        return len(keys) + unidentified

    @property
    def issues(self) -> list[dict[str, Any]]:
        """Include OperationOutcomes embedded in successful search Bundles."""
        issues = []
        for page in self.pages:
            if page.get("resourceType") == "Bundle":
                outcomes = (entry["resource"] for entry in page.get("entry", []))
            else:
                outcomes = (page,)
            for outcome in outcomes:
                if outcome.get("resourceType") != "OperationOutcome":
                    continue
                items = outcome.get("issue")
                if isinstance(items, list):
                    issues.extend(item for item in items if isinstance(item, dict))
        return issues

    @property
    def results_limited(self) -> bool:
        return any(issue.get("code") in {"suppressed", "forbidden", "security"}
                   or issue.get("severity") in {"error", "fatal"} for issue in self.issues)

    @property
    def total_conflict(self) -> bool:
        """Epic can report a page-sized total even when it offers another page."""
        if self.total is None:
            return False
        count = self.unique_resource_count
        return (count > self.total or (count == self.total and bool(self.next_url))
                or any(page.get("total", self.total) != self.total for page in self.pages))

    @property
    def incomplete_reason(self) -> str | None:
        if self.partial_reason:
            return self.partial_reason
        if self.next_url:
            return "More pages available."
        if self.total_conflict:
            return "Server totals conflict with retrieved data."
        if self.total is not None and self.unique_resource_count < self.total:
            return "Fewer records than reported. No next link."
        if self.results_limited:
            return "Server reported exclusions or errors. Review OperationOutcome."
        return None


@dataclass
class RetrievalProgress:
    groups: int
    run_id: str = field(default_factory=lambda: secrets.token_hex(12))
    started: float = field(default_factory=time.monotonic)
    current: str = ""
    processed: int = 0
    pages: int = 0
    stopping: bool = False


@dataclass
class BrowserSession:
    session_id: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    created_at: float = field(default_factory=time.time)
    csrf_token: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    pending: PendingAuthorization | None = None
    access_token: str | None = None
    token_type: str | None = None
    token_expires_at: float | None = None
    granted_scope: str = ""
    patient_id: str | None = None
    selected_sandbox_test_patient_id: str | None = None
    patient: dict[str, Any] | None = None
    patient_confirmed: bool = False
    patient_response: Any = None
    patient_request: dict[str, Any] | None = None
    discovery: Any = None
    discovery_request: dict[str, Any] | None = None
    requested_scope: str = ""
    selected_api_variants: list[str] = field(default_factory=list)
    api_selection_made: bool = False
    api_choices_configured: bool = False
    selected_preset_key: str = ALL_SELECTED_PRESET_KEY
    last_authorization_request: dict[str, Any] | None = None
    last_token_request: dict[str, Any] | None = None
    last_token_response: dict[str, Any] | None = None
    request_history: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    queries: list[QueryResult] = field(default_factory=list)
    loaded_attachments: set[str] = field(default_factory=set)
    observation_comparison: list[QueryResult] = field(default_factory=list)
    mode: str | None = None
    production_config: AppConfig | None = None
    saved_manifest: dict[str, Any] | None = None
    response_bytes: int = 0
    response_count: int = 0
    retrieval: RetrievalProgress | None = None

    mutation_lock: Lock = field(default_factory=Lock, repr=False, compare=False)

    @property
    def restricted_observations(self) -> dict[str, str]:
        if self.mode == "mock" or patient_scope_allows(self.granted_scope, "Observation", read=False):
            return {}
        return observation_category_grants(self.granted_scope)

    def has_search_scope(self, preset_key: str) -> bool:
        """Check the token grant separately from the API checklist."""
        resource = PRESETS[preset_key].resource_type
        if resource == "Observation" and (grants := self.restricted_observations):
            # The sandbox expands "all" into the enabled categories before sending.
            return preset_key == DEFAULT_OBSERVATION_PRESET or preset_key in grants
        return patient_scope_allows(self.granted_scope, resource, read=False)

    @property
    def enabled_api_variants(self) -> list[str]:
        granted_keys = set()
        for preset_key in self.restricted_observations:
            granted_keys.update(api_keys_for_preset(PRESETS[preset_key]))
        return [key for key in self.selected_api_variants
                if key in granted_keys or patient_scope_allows(
                    self.granted_scope, API_OPTIONS[key].resource_type, read=API_OPTIONS[key].is_read)]

    def clear_token(self) -> None:
        self.access_token = None
        self.token_expires_at = None

    def record_request(self, event: dict[str, Any]) -> None:
        self.response_count += 1
        self.response_bytes += event["bytes"]
        self.request_history.append(event)
        del self.request_history[:-100]

    def clear_connection(self) -> None:
        self.saved_manifest = None
        self.pending = None
        self.clear_token()
        self.token_type = None
        self.granted_scope = ""
        self.patient_id = None
        self.selected_sandbox_test_patient_id = None
        self.patient = None
        self.patient_confirmed = False
        self.patient_response = None
        self.patient_request = None
        self.requested_scope = ""
        self.api_selection_made = False
        self.selected_preset_key = ALL_SELECTED_PRESET_KEY
        self.last_authorization_request = None
        self.last_token_request = None
        self.last_token_response = None
        self.request_history.clear()
        self.response_bytes = 0
        self.response_count = 0
        self.queries.clear()
        self.loaded_attachments.clear()
        self.observation_comparison.clear()

    def add_event(self, name: str, detail: str, **metadata: Any) -> None:
        self.events.append({"time": time.strftime("%H:%M:%S"), "name": name,
                            "detail": detail, **metadata})
        self.events = self.events[-100:]


class SessionStore:
    """Process-memory-only session store; tokens never go to browser storage."""

    def __init__(self) -> None:
        self._sessions: dict[str, BrowserSession] = {}

    def get(self, session_id: str | None) -> BrowserSession | None:
        if not session_id:
            return None
        session = self._sessions.get(session_id)
        if session and time.time() - session.created_at > 3600:
            self.delete(session_id)
            return None
        return session

    def create(self, *, mode: str | None = None) -> BrowserSession:
        now = time.time()
        expired = [key for key, value in self._sessions.items() if now - value.created_at > 3600]
        for key in expired:
            self.delete(key)
        if len(self._sessions) >= 10:
            oldest = min(self._sessions, key=lambda key: self._sessions[key].created_at)
            self.delete(oldest)
        session = BrowserSession(mode=mode)
        self._sessions[session.session_id] = session
        return session

    def delete(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)

    def clear(self) -> None:
        self._sessions.clear()
