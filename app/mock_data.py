"""Entirely synthetic SMART server and FHIR R4 examples for local learning."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit
import base64
import json
import secrets
import time
from typing import Any

from .config import MOCK_BASE_URL
from .fhir_client import DiscoveryResponse, SMART_CONFIGURATION_PATH, validate_fhir_url
from .presets import API_OPTIONS, PRESETS
from .session_store import PendingAuthorization
from .smart_auth import pkce_challenge


SYNTHETIC_PATIENT_ID = "synthetic-patient-001"
SYNTHETIC_TOKEN = "synthetic-access-token-never-a-real-credential"
MOCK_TOKEN_ENDPOINT = f"{MOCK_BASE_URL}/oauth/token"

_SCOPE_NAMES = ["launch/patient"]
for _resource_type in ("Patient", *dict.fromkeys(
        option.resource_type for option in API_OPTIONS.values())):
    suffix = ".r" if _resource_type in {"Patient", "Binary"} else ".s"
    _SCOPE_NAMES.append(f"patient/{_resource_type}{suffix}")
_SCOPE_NAMES.extend(("patient/Appointment.r", "patient/Appointment.rs"))

SMART_CONFIGURATION = {
    "issuer": MOCK_BASE_URL,
    "authorization_endpoint": "http://localhost:8765/mock/authorize",
    "token_endpoint": MOCK_TOKEN_ENDPOINT,
    "capabilities": ["launch-standalone", "client-public"],
    "grant_types_supported": ["authorization_code"],
    "code_challenge_methods_supported": ["S256"],
    "scopes_supported": _SCOPE_NAMES,
    "response_types_supported": ["code"],
    "token_endpoint_auth_methods_supported": ["none"],
}

PATIENT: dict[str, Any] = {
    "resourceType": "Patient",
    "id": SYNTHETIC_PATIENT_ID,
    "meta": {"profile": ["http://hl7.org/fhir/us/core/StructureDefinition/us-core-patient"]},
    "identifier": [{"system": "urn:example:synthetic", "value": "SYNTHETIC-001"}],
    "name": [{"use": "official", "family": "Example", "given": ["Casey"]}],
    "gender": "unknown",
    "birthDate": "1980-01-01",
}


def _patient_ref(field: str = "subject") -> dict[str, dict[str, str]]:
    return {field: {"reference": f"Patient/{SYNTHETIC_PATIENT_ID}"}}


def _category(code: str, display: str) -> list[dict[str, Any]]:
    return [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category",
                          "code": code, "display": display}]}]


OBSERVATIONS: list[dict[str, Any]] = [
    {
        "resourceType": "Observation", "id": "synthetic-observation-001", "status": "final",
        "category": _category("laboratory", "Laboratory"),
        "code": {"coding": [{"system": "http://loinc.org", "code": "718-7",
                               "display": "Hemoglobin [Mass/volume] in Blood"}], "text": "Hemoglobin"},
        **_patient_ref(), "effectiveDateTime": "2024-01-10T09:00:00-06:00",
        "valueQuantity": {"value": 13.8, "unit": "g/dL", "system": "http://unitsofmeasure.org", "code": "g/dL"},
    },
    {
        "resourceType": "Observation", "id": "synthetic-observation-002", "status": "final",
        "category": _category("laboratory", "Laboratory"),
        "code": {"coding": [{"system": "http://loinc.org", "code": "718-7",
                               "display": "Hemoglobin [Mass/volume] in Blood"}], "text": "Hemoglobin"},
        **_patient_ref(), "effectiveDateTime": "2024-05-10T09:00:00-05:00",
        "valueQuantity": {"value": 14.1, "unit": "g/dL", "system": "http://unitsofmeasure.org", "code": "g/dL"},
        "extension": [{"url": "https://example.invalid/synthetic-extension", "valueString": "Preserved in raw JSON"}],
    },
    {
        "resourceType": "Observation", "id": "synthetic-observation-003", "status": "final",
        "category": _category("vital-signs", "Vital Signs"),
        "code": {"coding": [{"system": "http://loinc.org", "code": "8302-2", "display": "Body height"}]},
        **_patient_ref(), "effectiveDateTime": "2024-05-10T09:00:00-05:00",
        "valueQuantity": {"value": 170, "unit": "cm", "system": "http://unitsofmeasure.org", "code": "cm"},
    },
    {
        "resourceType": "Observation", "id": "synthetic-observation-004", "status": "final",
        "category": _category("social-history", "Social History"),
        "code": {"coding": [{"system": "http://loinc.org", "code": "72166-2", "display": "Tobacco smoking status"}]},
        **_patient_ref(), "effectiveDateTime": "2024-05-10", "valueCodeableConcept": {"text": "Never smoker"},
    },
    {
        "resourceType": "Observation", "id": "synthetic-observation-005", "status": "final",
        "category": _category("survey", "Assessment"),
        "code": {"coding": [{"system": "http://loinc.org", "code": "44250-9", "display": "PHQ-9 total score"}]},
        **_patient_ref(), "effectiveDateTime": "2024-05-10", "valueInteger": 2,
    },
    {
        "resourceType": "Observation", "id": "synthetic-observation-006", "status": "final",
        "category": [{"coding": [{
            "system": "http://open.epic.com/FHIR/StructureDefinition/observation-category",
            "code": "smartdata", "display": "SmartData Elements",
        }]}],
        "code": {"coding": [{"system": "urn:example:smartdata", "code": "SYN-SMARTDATA-1", "display": "Synthetic SmartData example"}]},
        **_patient_ref(), "effectiveDateTime": "2024-06-01", "valueQuantity": {"value": 5.4, "unit": "%"},
        "extension": [{"url": "https://example.invalid/synthetic-smartdata", "valueString": "Synthetic SmartData example"}],
    },
]


def _future_date(days: int) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


CONDITIONS: list[dict[str, Any]] = [
    {"resourceType": "Condition", "id": "synthetic-condition-problem", "clinicalStatus": {"coding": [{"code": "active"}]},
     "category": [{"coding": [{"code": "problem-list-item", "display": "Problem List Item"}]}],
     "code": {"coding": [{"system": "http://snomed.info/sct", "code": "162626009", "display": "Healthy adult"}]},
     **_patient_ref(), "recordedDate": "2023-06-12"},
    {"resourceType": "Condition", "id": "synthetic-condition-diagnosis", "clinicalStatus": {"coding": [{"code": "resolved"}]},
     "category": [{"coding": [{"code": "encounter-diagnosis", "display": "Encounter Diagnosis"}]}],
     "code": {"coding": [{"system": "http://snomed.info/sct", "code": "185349003", "display": "Encounter for check up"}]},
     **_patient_ref(), "recordedDate": "2024-05-10"},
    {"resourceType": "Condition", "id": "synthetic-condition-history",
     "category": [{"coding": [{"code": "medical-history"}]}],
     "clinicalStatus": {"coding": [{"code": "resolved"}]},
     "code": {"text": "Synthetic resolved condition"}, **_patient_ref(), "recordedDate": "2022-01-12"},
]

APPOINTMENTS: list[dict[str, Any]] = [
    {"resourceType": "Appointment", "id": "synthetic-scheduled-surgery", "status": "booked",
     "serviceCategory": [{"coding": [{"code": "surgery"}]}],
     "serviceType": [{"text": "General surgery"}], "description": "Synthetic scheduled laparoscopic procedure",
     "start": f"{_future_date(45)}T08:00:00-06:00", "end": f"{_future_date(45)}T10:00:00-06:00",
     "participant": [{"actor": {"reference": f"Patient/{SYNTHETIC_PATIENT_ID}"}, "status": "accepted"},
                     {"actor": {"display": "Synthetic surgical team"}, "status": "accepted"}]},
    {"resourceType": "Appointment", "id": "synthetic-upcoming-appointment", "status": "booked",
     "serviceCategory": [{"coding": [{"code": "appointment"}]}],
     "serviceType": [{"text": "Primary care"}], "description": "Synthetic follow-up visit",
     "start": f"{_future_date(14)}T13:30:00-06:00", "end": f"{_future_date(14)}T14:00:00-06:00",
     "participant": [{"actor": {"reference": f"Patient/{SYNTHETIC_PATIENT_ID}"}, "status": "accepted"}]},
]

_NOTE_TEXT = "Synthetic operative planning note. No real patient information is present."
_NOTE_HTML = "<html><body><h1>Synthetic operative planning note</h1><p>No real patient information is present.</p></body></html>"
_NOTE_RTF = r"{\rtf1\ansi\deff0 Synthetic operative planning note.\par No real patient information is present.}"


def _binary_resource(resource_id: str, content_type: str, content: str) -> dict[str, Any]:
    return {"resourceType": "Binary", "id": resource_id, "contentType": content_type,
            "securityContext": {"reference": f"Patient/{SYNTHETIC_PATIENT_ID}"},
            "data": base64.b64encode(content.encode()).decode()}


BINARY_RESOURCES = {
    "synthetic-binary-001": _binary_resource("synthetic-binary-001", "text/plain", _NOTE_TEXT),
    "synthetic-binary-html-001": _binary_resource("synthetic-binary-html-001", "text/html", _NOTE_HTML),
    "synthetic-binary-rtf-001": _binary_resource("synthetic-binary-rtf-001", "text/rtf", _NOTE_RTF),
}
# Keep the original plain-text fixture name for small examples and compatibility.
BINARY_RESOURCE = BINARY_RESOURCES["synthetic-binary-001"]

RESOURCE_FIXTURES: dict[str, list[dict[str, Any]]] = {
    "Observation": OBSERVATIONS,
    "Condition": CONDITIONS,
    "Encounter": [{"resourceType": "Encounter", "id": "synthetic-encounter-001", "status": "finished",
                   "class": {"system": "http://terminology.hl7.org/CodeSystem/v3-ActCode", "code": "AMB", "display": "ambulatory"},
                   "type": [{"text": "Synthetic office visit"}], **_patient_ref("subject"),
                   "period": {"start": "2024-05-10T09:00:00-05:00", "end": "2024-05-10T09:30:00-05:00"}}],
    "MedicationRequest": [{"resourceType": "MedicationRequest", "id": "synthetic-medication-request-001", "status": "active",
                           "intent": "order", "medicationCodeableConcept": {"text": "Synthetic example medication"},
                           **_patient_ref(), "authoredOn": "2024-04-02", "dosageInstruction": [{"text": "One tablet by mouth daily (synthetic)"}]}],
    "MedicationDispense": [{"resourceType": "MedicationDispense", "id": "synthetic-medication-dispense-001", "status": "completed",
                            "medicationCodeableConcept": {"text": "Synthetic example medication"},
                            **_patient_ref(), "whenHandedOver": "2024-04-04"}],
    "AllergyIntolerance": [{"resourceType": "AllergyIntolerance", "id": "synthetic-allergy-001", "clinicalStatus": {"coding": [{"code": "active"}]},
                            "code": {"coding": [{"system": "http://snomed.info/sct", "code": "256349002", "display": "Latex"}]},
                            **_patient_ref("patient"), "reaction": [{"manifestation": [{"text": "Synthetic example rash"}]}]}],
    "DocumentReference": [{"resourceType": "DocumentReference", "id": "synthetic-note-001", "status": "current", "docStatus": "preliminary",
                           "type": {"text": "Synthetic surgical planning note"}, **_patient_ref(), "date": "2024-05-09T12:00:00Z",
                           "content": [
                               {"attachment": {"contentType": "text/plain", "url": "Binary/synthetic-binary-001",
                                               "title": "Plain-text synthetic note"}},
                               {"attachment": {"contentType": "text/html", "url": "Binary/synthetic-binary-html-001",
                                               "title": "HTML synthetic note"}},
                               {"attachment": {"contentType": "text/rtf", "url": "Binary/synthetic-binary-rtf-001",
                                               "title": "RTF synthetic note"}},
                           ]}],
    "DiagnosticReport": [{"resourceType": "DiagnosticReport", "id": "synthetic-diagnostic-report-001", "status": "final",
                          "category": [{"coding": [{"code": "LAB", "display": "Laboratory"}]}],
                          "code": {"text": "Synthetic chemistry panel"}, **_patient_ref(), "effectiveDateTime": "2024-05-10",
                          "result": [{"reference": "Observation/synthetic-observation-001"}]}],
    "Procedure": [{"resourceType": "Procedure", "id": "synthetic-procedure-001", "status": "completed",
                   "category": {"coding": [{"system": "http://snomed.info/ct", "code": "387713003", "display": "Surgical procedure"}]},
                   "code": {"coding": [{"system": "http://snomed.info/sct", "code": "80146002", "display": "Appendectomy"}]},
                   **_patient_ref(), "performedDateTime": "2022-03-15"}],
    "ServiceRequest": [{"resourceType": "ServiceRequest", "id": "synthetic-service-request-001", "status": "active", "intent": "order",
                        "category": [{"text": "Surgical case request"}], "code": {"text": "Synthetic preoperative evaluation"},
                        **_patient_ref(), "authoredOn": "2024-05-01", "occurrenceDateTime": f"{_future_date(45)}T08:00:00-06:00"}],
    "Specimen": [{"resourceType": "Specimen", "id": "synthetic-specimen-001", "status": "available",
                  "type": {"text": "Synthetic blood specimen"}, **_patient_ref("subject"), "collection": {"collectedDateTime": "2024-05-10T09:00:00-05:00"}}],
    "Immunization": [{"resourceType": "Immunization", "id": "synthetic-immunization-001", "status": "completed",
                      "vaccineCode": {"text": "Synthetic example vaccine"}, **_patient_ref("patient"),
                      "occurrenceDateTime": "2023-10-10"}],
    "Device": [{"resourceType": "Device", "id": "synthetic-device-001", "status": "active",
                "type": {"text": "Synthetic implanted device"}, **_patient_ref("patient"), "manufactureDate": "2021-08-01"}],
    "Coverage": [{"resourceType": "Coverage", "id": "synthetic-coverage-001", "status": "active",
                  "type": {"text": "Synthetic example plan"}, "beneficiary": {"reference": f"Patient/{SYNTHETIC_PATIENT_ID}"},
                  "period": {"start": "2024-01-01"}, "payor": [{"display": "Synthetic payer"}]}],
    "CarePlan": [{"resourceType": "CarePlan", "id": "synthetic-care-plan-001", "status": "active", "intent": "plan",
                  "title": "Synthetic wellness plan", **_patient_ref(), "created": "2024-04-01"}],
    "CareTeam": [{"resourceType": "CareTeam", "id": "synthetic-care-team-001", "status": "active",
                  "name": "Synthetic care team", **_patient_ref(), "participant": [{"member": {"display": "Synthetic clinician"}}]}],
    "Goal": [{"resourceType": "Goal", "id": "synthetic-goal-001", "lifecycleStatus": "active",
              "description": {"text": "Synthetic example health goal"}, **_patient_ref(), "startDate": "2024-01-01"}],
    "MedicationAdministration": [{"resourceType": "MedicationAdministration", "id": "synthetic-medication-administration-001",
                                   "status": "completed", "medicationCodeableConcept": {"text": "Synthetic example medication"},
                                   **_patient_ref(), "effectiveDateTime": "2024-04-04T08:00:00-05:00"}],
}
RESOURCE_FIXTURES["Appointment"] = APPOINTMENTS


def _outside_record_copy(resource: dict[str, Any], resource_type: str) -> dict[str, Any]:
    outside = deepcopy(resource)
    outside["id"] = f"synthetic-outside-{resource_type.lower()}"
    meta = outside.setdefault("meta", {})
    meta.setdefault("tag", []).append({"system": "urn:example:data-origin", "code": "outside-record",
                                       "display": "Synthetic outside record"})
    outside.setdefault("extension", []).append({"url": "urn:example:source-organization",
                                                  "valueString": "Synthetic external health system"})
    return outside


# A few resource types include external-record examples so the Outside Record
# API variants can be explored without confusing this with the normal chart.
for _outside_type in ("Observation", "Condition", "Encounter", "MedicationRequest",
                      "MedicationDispense", "AllergyIntolerance", "DocumentReference",
                      "DiagnosticReport", "Procedure", "Specimen", "Immunization",
                      "Device", "Coverage", "CarePlan", "CareTeam", "Goal"):
    RESOURCE_FIXTURES[_outside_type].append(
        _outside_record_copy(RESOURCE_FIXTURES[_outside_type][0], _outside_type)
    )

def _token_matches(codings: list[dict[str, Any]], requested: str) -> bool:
    """Match the small code/system forms used by the local search examples."""
    system, separator, code = requested.partition("|")
    for coding in codings:
        actual_code = str(coding.get("code", ""))
        if separator:
            if actual_code == code and (not system or coding.get("system") == system):
                return True
        elif actual_code == requested:
            return True
    return False


def _codings(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, dict):
        entries = value.get("coding", [])
        return [entry for entry in entries if isinstance(entry, dict)] if isinstance(entries, list) else []
    if isinstance(value, list):
        output: list[dict[str, Any]] = []
        for item in value:
            output.extend(_codings(item))
        return output
    return []


def _resource_date(resource: dict[str, Any]) -> date | None:
    for key in ("effectiveDateTime", "issued", "date", "start", "authoredOn", "recordedDate", "whenHandedOver"):
        value = resource.get(key)
        if isinstance(value, str):
            try:
                return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
            except ValueError:
                try:
                    return date.fromisoformat(value)
                except ValueError:
                    continue
    return None


def _fhir_date_filters(values: list[str]) -> list[tuple[str, date]]:
    filters: list[tuple[str, date]] = []
    for value in values:
        prefix, raw_date = value[:2], value[2:]
        if prefix not in {"ge", "le"}:
            raise ValueError("The synthetic server supports date prefixes ge and le.")
        try:
            filters.append((prefix, date.fromisoformat(raw_date)))
        except ValueError as exc:
            raise ValueError("The synthetic server expects date filters in YYYY-MM-DD form.") from exc
    return filters


def _operation_outcome(message: str) -> dict[str, Any]:
    return {"resourceType": "OperationOutcome", "issue": [{
        "severity": "error", "code": "invalid", "diagnostics": message,
    }]}


def _patient_search_value(reference_parameter: str, patient_id: str) -> str:
    return f"Patient/{patient_id}" if reference_parameter in {"subject", "beneficiary"} else patient_id


def _is_outside_record(resource: dict[str, Any]) -> bool:
    tags = resource.get("meta", {}).get("tag", [])
    return any(isinstance(tag, dict) and tag.get("code") == "outside-record" for tag in tags)


def _outside_api_keys(resource: dict[str, Any], resource_type: str) -> tuple[str, ...]:
    if resource_type == "Observation":
        codes = {coding.get("code") for coding in _codings(resource.get("code"))}
        if "72166-2" in codes:
            return ("outside_social_history",)
        if "44250-9" in codes:
            return ("outside_assessments",)
        if "8302-2" in codes:
            return ("outside_vitals",)
        return ("outside_observations",)
    if resource_type == "Condition":
        category_codes = {coding.get("code") for coding in _codings(resource.get("category"))}
        if "encounter-diagnosis" in category_codes:
            return ("outside_condition_diagnoses",)
        return ("outside_condition_problems", "outside_condition_health_concerns")
    return {
        "AllergyIntolerance": ("outside_allergies",),
        "CarePlan": ("outside_care_plans",),
        "CareTeam": ("outside_care_teams",),
        "Coverage": ("outside_coverage",),
        "Device": ("outside_devices",),
        "DiagnosticReport": ("outside_diagnostic_reports",),
        "DocumentReference": ("outside_documents",),
        "Encounter": ("outside_encounters",),
        "Goal": ("outside_goals",),
        "Immunization": ("outside_immunizations",),
        "MedicationDispense": ("outside_medication_dispenses",),
        "MedicationRequest": ("outside_medication_requests",),
        "Procedure": ("outside_procedures",),
        "Specimen": ("outside_specimens",),
    }.get(resource_type, ())


def _standard_api_key(resource: dict[str, Any], resource_type: str,
                      preset_key: str | None) -> str | None:
    if resource_type == "Observation":
        codes = {coding.get("code") for coding in _codings(resource.get("code"))}
        category_codes = {coding.get("code") for coding in _codings(resource.get("category"))}
        if "72166-2" in codes or "social-history" in category_codes:
            return "obs_social"
        if "44250-9" in codes:
            return "obs_assessments"
        if "SYN-SMARTDATA-1" in codes:
            return "obs_smartdata"
        if "8302-2" in codes or "vital-signs" in category_codes:
            return "obs_vitals"
        return "obs_labs"
    if resource_type == "Condition":
        if resource["id"] == "synthetic-condition-history":
            return "condition_history"
        categories = {coding.get("code") for coding in _codings(resource.get("category"))}
        return "condition_diagnoses" if "encounter-diagnosis" in categories else "condition_problems"
    if resource_type == "Appointment":
        categories = {coding.get("code") for coding in _codings(resource.get("serviceCategory"))}
        return "scheduled_surgeries" if "surgery" in categories else "appointments"
    preset = PRESETS.get(preset_key or "")
    return preset.api_key if preset and preset.resource_type == resource_type else None


def _filter_by_api_variants(resources: list[dict[str, Any]], resource_type: str,
                            preset_key: str | None,
                            selected_api_variants: tuple[str, ...] | None) -> list[dict[str, Any]]:
    # Direct mock-gateway calls without a simulated registration expose the
    # standard synthetic chart for unit tests. The interactive app passes its
    # selected API variants, so the demo can show registration-dependent data.
    if selected_api_variants is None:
        return [resource for resource in resources if not _is_outside_record(resource)]

    selected = set(selected_api_variants)
    return [resource for resource in resources if (
        any(key in selected for key in _outside_api_keys(resource, resource_type))
        if _is_outside_record(resource)
        else _standard_api_key(resource, resource_type, preset_key) in selected
    )]


@dataclass(frozen=True)
class _MockGrant:
    scope: str
    redirect_uri: str
    challenge: str
    client_id: str
    expires_at: float


class MockGateway:
    """Fake transport that exercises the flow without network calls."""

    def __init__(self, origin: str = "http://localhost:8765") -> None:
        self.authorization_endpoint = f"{origin}/mock/authorize"
        self._grants: dict[str, _MockGrant] = {}

    def approve(self, pending: PendingAuthorization, client_id: str) -> str:
        now = time.time()
        self._grants = {code: grant for code, grant in self._grants.items()
                        if grant.expires_at > now}
        code = secrets.token_urlsafe(24)
        self._grants[code] = _MockGrant(pending.requested_scope, pending.redirect_uri,
                                       pending.challenge, client_id, now + 600)
        parsed = urlsplit(pending.redirect_uri)
        query = urlencode({"code": code, "state": pending.state})
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, query, ""))

    async def discover(self, base_url: str) -> DiscoveryResponse:
        metadata = deepcopy(SMART_CONFIGURATION)
        metadata["issuer"] = base_url
        metadata["authorization_endpoint"] = self.authorization_endpoint
        return DiscoveryResponse(f"{base_url.rstrip('/')}/{SMART_CONFIGURATION_PATH}",
                                 200, metadata, {"content-type": "application/json"})

    async def exchange_code(self, token_endpoint: str, form: dict[str, str]) -> tuple[int, dict[str, Any], dict[str, str]]:
        grant = self._grants.pop(form.get("code", ""), None)
        verifier = form.get("code_verifier", "")
        headers = {"content-type": "application/json"}
        if (grant is None or grant.expires_at <= time.time() or not verifier
                or token_endpoint != MOCK_TOKEN_ENDPOINT
                or form.get("grant_type") != "authorization_code"
                or form.get("client_id") != grant.client_id
                or form.get("redirect_uri") != grant.redirect_uri
                or pkce_challenge(verifier) != grant.challenge):
            return 400, {"error": "invalid_grant"}, headers
        return 200, {
            "access_token": SYNTHETIC_TOKEN,
            "token_type": "Bearer",
            "expires_in": 3600,
            "scope": grant.scope,
            "patient": SYNTHETIC_PATIENT_ID,
        }, headers

    async def get(self, url: str, access_token: str, base_url: str, *,
                  preset_key: str | None = None,
                  selected_api_variants: tuple[str, ...] | None = None
                  ) -> tuple[int, Any, dict[str, Any], int, float]:
        started = time.perf_counter()
        if access_token != SYNTHETIC_TOKEN:
            body = _operation_outcome("Mock bearer token was not accepted.")
            return 401, body, {"content-type": "application/fhir+json"}, len(json.dumps(body).encode()), (time.perf_counter() - started) * 1000

        parsed = urlsplit(validate_fhir_url(url, base_url, synthetic=True))
        base_path = urlsplit(base_url).path.rstrip("/")
        relative = parsed.path[len(base_path):].lstrip("/") if parsed.path.startswith(base_path) else ""
        if relative == f"Patient/{SYNTHETIC_PATIENT_ID}":
            body: Any = deepcopy(PATIENT)
            return self._success(body, started)
        if relative.startswith("Binary/"):
            binary = BINARY_RESOURCES.get(relative.removeprefix("Binary/"))
            if binary:
                return self._success(deepcopy(binary), started)

        resource_type = relative
        if resource_type not in RESOURCE_FIXTURES:
            body = {"resourceType": "OperationOutcome", "issue": [{"severity": "error", "code": "not-found",
                     "diagnostics": "This synthetic endpoint is not implemented."}]}
            return 404, body, {"content-type": "application/fhir+json"}, len(json.dumps(body).encode()), (time.perf_counter() - started) * 1000

        query = parse_qs(parsed.query, keep_blank_values=True)
        try:
            matches = self._filter_resources(resource_type, query, preset_key, selected_api_variants)
            count_values = query.get("_count", ["50"])
            if len(count_values) != 1 or not count_values[0].isdigit() or not 1 <= int(count_values[0]) <= 200:
                raise ValueError("The synthetic server expects one _count value from 1 to 200.")
            count = int(count_values[0])
            page_values = query.get("page", ["1"])
            if len(page_values) != 1 or not page_values[0].isdigit() or int(page_values[0]) < 1:
                raise ValueError("The synthetic page number must be a positive integer.")
            page = int(page_values[0])
        except ValueError as exc:
            body = _operation_outcome(str(exc))
            return 400, body, {"content-type": "application/fhir+json"}, len(json.dumps(body).encode()), (time.perf_counter() - started) * 1000

        total = len(matches)
        offset = (page - 1) * count
        page_matches = matches[offset:offset + count]
        links = [{"relation": "self", "url": url}]
        if offset + count < total:
            next_parameters = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True) if key != "page"]
            next_parameters.append(("page", str(page + 1)))
            next_url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(next_parameters), ""))
            links.append({"relation": "next", "url": next_url})
        body = {"resourceType": "Bundle", "type": "searchset", "total": total, "link": links,
                "entry": [{"fullUrl": f"{base_url.rstrip('/')}/{resource_type}/{item['id']}",
                           "search": {"mode": "match"}, "resource": deepcopy(item)} for item in page_matches]}
        return self._success(body, started)

    def _filter_resources(self, resource_type: str, query: dict[str, list[str]],
                          preset_key: str | None = None,
                          selected_api_variants: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
        patient_key = next((key for key in ("patient", "subject", "beneficiary") if key in query), "patient")
        requested_patients = query.get(patient_key, [])
        expected = _patient_search_value(patient_key, SYNTHETIC_PATIENT_ID)
        matches = RESOURCE_FIXTURES[resource_type] if requested_patients == [expected] else []
        matches = _filter_by_api_variants(matches, resource_type, preset_key, selected_api_variants)

        if resource_type == "Appointment" and query.get("service-category"):
            matches = [item for item in matches if any(
                _token_matches(_codings(item.get("serviceCategory")), requested)
                for requested in query["service-category"]
            )]

        if resource_type in {"Observation", "Condition"} and query.get("category"):
            matches = [item for item in matches if any(
                _token_matches(_codings(item.get("category")), requested)
                for requested in query["category"]
            )]
        if query.get("code"):
            matches = [item for item in matches if any(
                _token_matches(_codings(item.get(key)), requested)
                for key in ("code", "vaccineCode", "type") for requested in query["code"]
            )]

        date_filters = _fhir_date_filters(query.get("date", []))
        if date_filters:
            def in_date_range(item: dict[str, Any]) -> bool:
                actual = _resource_date(item)
                return actual is not None and all(
                    actual >= boundary if prefix == "ge" else actual <= boundary
                    for prefix, boundary in date_filters
                )
            matches = [item for item in matches if in_date_range(item)]

        sort_values = query.get("_sort", [])
        if len(sort_values) > 1 or (sort_values and sort_values[0] not in {"date", "-date"}):
            raise ValueError("The synthetic server supports _sort=date and _sort=-date.")
        if sort_values:
            matches.sort(key=lambda item: (_resource_date(item) or date.min, item.get("id", "")),
                         reverse=sort_values[0] == "-date")
        return matches

    @staticmethod
    def _success(body: Any, started: float) -> tuple[int, Any, dict[str, Any], int, float]:
        size = len(json.dumps(body).encode())
        return 200, body, {"content-type": "application/fhir+json", "content-length": str(size)}, size, (time.perf_counter() - started) * 1000

