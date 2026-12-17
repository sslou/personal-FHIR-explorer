"""Patient-scoped searches, linked attachment reads, and response inspection."""

from __future__ import annotations

import re
import secrets
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from .config import AppConfig
from .fhir_client import RetrievalLimitError, capture_get, resolve_next_url, validate_fhir_url
from .mock_data import MockGateway
from .presets import PRESETS, Preset, make_fhir_url, patient_search_value, valid_patient_id
from .session_store import BrowserSession, QueryResult


_PATIENT_REFERENCE_FIELDS = {
    "Observation": "subject", "Condition": "subject", "Encounter": "subject",
    "MedicationRequest": "subject", "MedicationDispense": "subject",
    "MedicationAdministration": "subject", "CarePlan": "subject",
    "CareTeam": "subject", "Goal": "subject", "AllergyIntolerance": "patient",
    "DocumentReference": "subject", "DiagnosticReport": "subject", "Procedure": "subject",
    "ServiceRequest": "subject", "Specimen": "subject", "Immunization": "patient",
    "Device": "patient", "Coverage": "beneficiary",
}


def _reference(value: Any) -> Any:
    return value.get("reference") if isinstance(value, dict) else None


def _matches_patient(reference: Any, patient_id: str, base: str) -> bool:
    relative = f"Patient/{patient_id}"
    if reference == relative:
        return True
    if not isinstance(reference, str):
        return False
    try:
        validate_fhir_url(reference, base, synthetic=urlsplit(base).scheme == "http")
        parsed = urlsplit(reference)
        return parsed.path == f"{urlsplit(base).path.rstrip('/')}/{relative}" and not parsed.query
    except ValueError:
        return False


def validate_resource_patient(resource: dict[str, Any], patient_id: str, base: str,
                              *, linked_binary: bool = False) -> None:
    resource_type = resource.get("resourceType")
    if resource_type == "Appointment":
        participants = resource.get("participant", [])
        if isinstance(participants, list) and any(
            _matches_patient(_reference(participant.get("actor")), patient_id, base)
            for participant in participants if isinstance(participant, dict)
        ):
            return
        raise ValueError("Appointment did not include the authorized patient as a participant.")
    if resource_type == "Binary":
        context = resource.get("securityContext")
        if (context is None and linked_binary) or _matches_patient(_reference(context), patient_id, base):
            return
        raise ValueError("Binary securityContext did not match the authorized patient.")
    field = _PATIENT_REFERENCE_FIELDS.get(resource_type)
    if field is None or not _matches_patient(_reference(resource.get(field)), patient_id, base):
        raise ValueError(f"{resource_type} did not include a verifiable reference to the authorized patient.")


def validate_bundle_patient(bundle: dict[str, Any], resource_type: str,
                            patient_id: str, base: str) -> None:
    entries = bundle.get("entry", [])
    if not isinstance(entries, list):
        raise ValueError("Bundle.entry was not a list.")
    for entry in entries:
        resource = entry.get("resource") if isinstance(entry, dict) else None
        if not isinstance(resource, dict):
            raise ValueError("Bundle entry did not contain a FHIR resource.")
        search = entry.get("search")
        if (isinstance(search, dict) and search.get("mode") == "outcome"
                and resource.get("resourceType") == "OperationOutcome"):
            continue
        if resource.get("resourceType") != resource_type:
            raise ValueError(f"Search result contained an unexpected resource type. Expected {resource_type}.")
        validate_resource_patient(resource, patient_id, base)


def linked_specimen_ids(session: BrowserSession, base: str) -> list[str]:
    """Collect distinct specimen links from patient-validated search results."""
    ids: dict[str, None] = {}
    for result in session.queries:
        if result.resource_type not in {"Observation", "ServiceRequest", "DiagnosticReport"}:
            continue
        for entry in result.resources:
            resource = entry["resource"]
            if not _matches_patient(_reference(resource.get("subject")), session.patient_id or "", base):
                continue
            links = resource.get("specimen", [])
            for link in links if isinstance(links, list) else [links]:
                reference = _reference(link)
                if not isinstance(reference, str):
                    continue
                relative = reference.removeprefix(base.rstrip("/") + "/")
                kind, _, identifier = relative.partition("/")
                if kind == "Specimen" and valid_patient_id(identifier):
                    ids[identifier] = None
    return list(ids)


def document_attachments(resource: dict[str, Any]) -> list[tuple[str, str]]:
    content = resource.get("content")
    if resource.get("resourceType") != "DocumentReference" or not isinstance(content, list):
        return []
    links = []
    for item in content:
        attachment = item.get("attachment") if isinstance(item, dict) else None
        if isinstance(attachment, dict):
            url = attachment.get("url")
            if isinstance(url, str) and url:
                label = attachment.get("title") or attachment.get("contentType") or "Binary attachment"
                links.append((url, str(label)))
    return links


def linked_attachments(result: QueryResult) -> dict[str, str]:
    links: dict[str, str] = {}
    for entry in result.resources:
        for url, label in document_attachments(entry["resource"]):
            links.setdefault(url, label)
    return links


def _request_failure(status: int, headers: dict[str, str]) -> str:
    if status == 429:
        retry_after = headers.get("retry-after", "not supplied")
        return f"The server rate limited this request (HTTP 429). Retry-After: {retry_after}"
    return {
        0: "FHIR request failed before an HTTP response was received.",
        400: "The server rejected the query (HTTP 400). Inspect the OperationOutcome and adjust the parameters.",
        401: "Authorization expired. Reconnect to continue.",
        403: "The app is not authorized for this API (HTTP 403). Check the granted scope, named API on the client ID, patient consent, and health-system enablement.",
        404: "The requested FHIR resource or endpoint was not found (HTTP 404).",
    }.get(status, f"FHIR server returned HTTP {status}.")


def _next_link(body: dict[str, Any]) -> str | None:
    links = body.get("link", [])
    if not isinstance(links, list):
        raise ValueError("Bundle.link was not a list.")
    for link in links:
        if isinstance(link, dict) and link.get("relation") == "next":
            url = link.get("url")
            if not isinstance(url, str) or not url:
                raise ValueError("Invalid Bundle next link.")
            return url
    return None


class FhirQueries:
    def __init__(self, config: AppConfig, gateway: Any) -> None:
        self.config = config
        self.gateway = gateway
        self.base = config.active.fhir_base_url

    async def search(self, session: BrowserSession, preset_key: str,
                     params: list[tuple[str, str]], *, newest_first: bool = False) -> QueryResult:
        preset = PRESETS[preset_key]
        if preset.resource_type == "Observation" and (grants := session.restricted_observations):
            if preset_key not in grants or any(key == "code" for key, _ in params):
                raise ValueError("Epic granted specific Observation categories only.")
            params = [(key, value) for key, value in params if key != "category"]
            params.insert(0, ("category", grants[preset_key]))
        if (not self.config.is_mock and preset.resource_type == "Observation"
                and any(key == "code" for key, _ in params)):
            # Epic's Labs and Assessments searches accept category or code as
            # the native search selector. Prefer the explicit code when present.
            params = [(key, value) for key, value in params if key != "category"]
        if not self.config.is_mock and preset_key == "specimens":
            ids = linked_specimen_ids(session, self.base)
            if not ids:
                raise ValueError("Load results or orders with specimen links before searching for specimens.")
            query = urlencode({"_id": ",".join(ids), "_count": dict(params)["_count"]})
            url = f"{self.base.rstrip('/')}/Specimen?{query}"
        else:
            url = make_fhir_url(self.base, session.patient_id or "", preset_key, params)
        result = QueryResult(secrets.token_hex(6), preset.label, url,
                             resource_type=preset.resource_type, preset_key=preset_key,
                             newest_first=newest_first)
        await self._fetch(session, result, url, preset)
        session.queries.append(result)
        return result

    async def next_page(self, session: BrowserSession, result: QueryResult) -> None:
        if result.next_url:
            await self._fetch(session, result, result.next_url, PRESETS[result.preset_key])

    async def read_binary(self, session: BrowserSession, reference: str, label: str) -> QueryResult:
        if len(reference) > 2048:
            raise ValueError("Binary attachment reference was too long.")
        url = resolve_next_url(self.base + "/", reference, self.base, synthetic=self.config.is_mock)
        parsed = urlsplit(url)
        path = f"{urlsplit(self.base).path.rstrip('/')}/Binary/"
        binary_id = parsed.path.removeprefix(path)
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,200}", binary_id) or parsed.query:
            raise ValueError("Only a same-server Binary/{id} attachment reference is supported.")

        result = QueryResult(secrets.token_hex(6), f"{label} (Binary)", url,
                             resource_type="Binary", preset_key="binary", attachment_reference=reference)
        await self._fetch(session, result, url, binary_id=binary_id)
        if result.resources:
            session.loaded_attachments.add(reference)
        session.queries.append(result)
        return result

    async def _fetch(self, session: BrowserSession, result: QueryResult, url: str,
                     preset: Preset | None = None, *, binary_id: str | None = None) -> None:
        validate_fhir_url(url, self.base, synthetic=self.config.is_mock)
        if session.response_count >= 500:
            raise RetrievalLimitError("Session reached 500 FHIR requests. Export or review loaded records before reconnecting.")
        token = session.access_token or ""
        try:
            if self.config.is_mock and isinstance(self.gateway, MockGateway):
                selection = tuple(session.enabled_api_variants) if session.api_selection_made else None
                response = await self.gateway.get(url, token, self.base, preset_key=result.preset_key,
                                                  selected_api_variants=selection)
            else:
                response = await self.gateway.get(url, token, self.base)
        except httpx.RequestError:
            response = 0, {"transportError": "FHIR request failed before an HTTP response was received."}, {}, 0, 0.0

        status, body, headers, size, elapsed = response
        if session.response_bytes + size > 48 * 1024 * 1024:
            raise RetrievalLimitError("Session exceeded 48 MiB of FHIR responses. Review loaded records before reconnecting.")
        result.next_url = None
        result.partial_reason = None
        event = capture_get(url, response)
        result.request_events.append(event)
        session.record_request(event)
        session.add_event(f"FHIR GET {result.preset_key}",
                          f"Patient-scoped request returned HTTP {status} ({size} bytes, {elapsed:.1f} ms).",
                          status=status)
        if status != 200:
            if isinstance(body, dict) and body.get("resourceType") in (None, "OperationOutcome"):
                result.pages.append(body)
            result.partial_reason = _request_failure(status, headers)
            if status == 401:
                session.clear_token()
                session.add_event("Reauthorization required", "The FHIR server returned 401. The access token was cleared.")
            return

        expected = "Bundle" if preset else "Binary"
        if not isinstance(body, dict) or body.get("resourceType") != expected:
            if isinstance(body, dict) and body.get("resourceType") in (None, "OperationOutcome"):
                result.pages.append(body)
            result.partial_reason = f"Expected a FHIR {expected} response."
            return

        patient_id = session.patient_id or ""
        try:
            if preset:
                validate_bundle_patient(body, preset.resource_type, patient_id, self.base)
                if not self.config.is_mock and preset.resource_type == "Specimen":
                    requested = parse_qs(urlsplit(result.request_url).query)["_id"][0].split(",")
                    for entry in body.get("entry", []):
                        resource = entry["resource"]
                        if resource["resourceType"] == "Specimen" and resource.get("id") not in requested:
                            raise ValueError("The server returned an unrequested specimen.")
            elif body.get("id") != binary_id:
                raise ValueError("Binary resource ID did not match the requested attachment.")
            else:
                validate_resource_patient(body, patient_id, self.base, linked_binary=True)
        except ValueError as exc:
            result.pages.append({"resourceType": "OperationOutcome", "issue": [{
                "severity": "error", "code": "security",
                "diagnostics": "The FHIR response was not displayed because its patient context could not be verified.",
            }]})
            result.partial_reason = f"Patient context check failed: {exc}"
            session.add_event("Patient context check failed", "The FHIR response was discarded.")
            return

        result.pages.append(body)
        if not preset:
            return
        total = body.get("total")
        if result.total is None and type(total) is int and total >= 0:
            result.total = total
        self._set_continuation(session, result, url, body, preset, patient_id)

    def _set_continuation(self, session: BrowserSession, result: QueryResult, url: str,
                          body: dict[str, Any], preset: Preset, patient_id: str) -> None:
        resource_count = len(result.resources)
        if resource_count > self.config.max_records:
            result.partial_reason = f"The server returned more than the configured {self.config.max_records}-record limit in this response."
            session.add_event("Record limit reached", result.partial_reason)
            return
        try:
            href = _next_link(body)
            if href is None:
                return
            next_url = resolve_next_url(url, href, self.base, synthetic=self.config.is_mock)
            parsed = urlsplit(next_url)
            if parsed.path.rstrip("/") != urlsplit(result.request_url).path.rstrip("/"):
                raise ValueError("Bundle next link changed resource type or FHIR path.")
            params = parse_qs(parsed.query, keep_blank_values=True)
            if preset.resource_type == "Observation" and (grants := session.restricted_observations):
                category = grants.get(result.preset_key)
                if not category or "code" in params or params.get("category", [category]) != [category]:
                    raise ValueError("Bundle next link changed the authorized Observation category.")
            if (preset.patient_parameter in params
                    and params[preset.patient_parameter] != [patient_search_value(preset, patient_id)]):
                raise ValueError("Bundle next link changed the authorized patient context.")
        except ValueError as exc:
            result.partial_reason = f"Unsafe or invalid Bundle next link was not followed: {exc}"
            session.add_event("Pagination stopped", result.partial_reason)
            return

        if any(event["url"] == next_url for event in result.request_events):
            result.partial_reason = "Pagination stopped because the server repeated a Bundle next link."
        elif len(result.pages) >= self.config.max_pages:
            result.partial_reason = f"Pagination stopped at the configured {self.config.max_pages}-page limit."
        elif resource_count >= self.config.max_records:
            result.partial_reason = f"Pagination stopped at the configured {self.config.max_records}-record limit."
        else:
            result.next_url = next_url
