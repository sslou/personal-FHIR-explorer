"""Patient-scoped FHIR query presets and Epic API registration choices."""

from __future__ import annotations

from dataclasses import dataclass
import re
from urllib.parse import urlencode


@dataclass(frozen=True)
class ApiOption:
    label: str
    resource_type: str
    note: str = ""
    is_read: bool = False


# These are Epic API variants, not just FHIR resource types. Most map to a
# resource-level SMART scope; Epic still needs the named API attached to the
# client ID before it will return that data.
API_OPTIONS: dict[str, ApiOption] = {
    "obs_labs": ApiOption("Observation.Search (Labs) (R4)", "Observation"),
    "obs_vitals": ApiOption("Observation.Search (Vital Signs) (R4)", "Observation"),
    "obs_social": ApiOption("Observation.Search (Social History) (R4)", "Observation"),
    "obs_smartdata": ApiOption("Observation.Search (SmartData Elements) (R4)", "Observation", "USCDI v3 API."),
    "obs_assessments": ApiOption("Observation.Search (Assessments) (R4)", "Observation", "USCDI v3 API."),
    "condition_problems": ApiOption("Condition.Search (Problems) (R4)", "Condition"),
    "condition_history": ApiOption("Condition.Search (Medical History) (R4)", "Condition"),
    "condition_diagnoses": ApiOption("Condition.Search (Encounter Diagnosis) (R4)", "Condition", "USCDI v3 API."),
    "encounters": ApiOption("Encounter.Search (Patient Chart) (R4)", "Encounter"),
    "medication_requests": ApiOption("MedicationRequest.Search (Signed Medication Order) (R4)", "MedicationRequest"),
    "medication_dispenses": ApiOption("MedicationDispense.Search (Fill Status) (R4)", "MedicationDispense"),
    "allergies": ApiOption("AllergyIntolerance.Search (Patient Chart) (R4)", "AllergyIntolerance"),
    "document_references": ApiOption("DocumentReference.Search (Clinical Notes) (R4)", "DocumentReference"),
    "document_labs": ApiOption("DocumentReference.Search (Labs) (R4)", "DocumentReference"),
    "document_handoff": ApiOption("DocumentReference.Search (Handoff) (R4)", "DocumentReference"),
    "document_radiology": ApiOption("DocumentReference.Search (Radiology Results) (R4)", "DocumentReference"),
    "binary_notes": ApiOption("Binary.Read (Clinical Notes) (R4)", "Binary", "Used only for an attachment explicitly linked from a patient-scoped DocumentReference.", is_read=True),
    "binary_labs": ApiOption("Binary.Read (Labs) (R4)", "Binary", "For linked lab documents.", is_read=True),
    "binary_radiology_results": ApiOption("Binary.Read (Radiology Results) (R4)", "Binary", "Used only for an attachment explicitly linked from a patient-scoped DocumentReference.", is_read=True),
    "diagnostic_reports": ApiOption("DiagnosticReport.Search (Results) (R4)", "DiagnosticReport"),
    "procedures": ApiOption("Procedure.Search (Surgeries) (R4)", "Procedure"),
    "service_requests": ApiOption("ServiceRequest.Search (Orders) (R4)", "ServiceRequest", "USCDI v3 API; customer setup may affect which orders are returned."),
    "specimens": ApiOption("Specimen.Search (Patient Chart) (R4)", "Specimen", "Epic requires specimen links from loaded results or orders."),
    "immunizations": ApiOption("Immunization.Search (Patient Chart) (R4)", "Immunization"),
    "devices": ApiOption("Device.Search (Implants) (R4)", "Device"),
    "device_lines": ApiOption("Device.Search (Lines, Drains, Airways) (R4)", "Device"),
    "coverage": ApiOption("Coverage.Search (Patient Insurance Information) (R4)", "Coverage", "USCDI v3 API."),
    "care_plans": ApiOption("CarePlan.Search (Longitudinal) (R4)", "CarePlan"),
    "care_teams": ApiOption("CareTeam.Search (Longitudinal CareTeam) (R4)", "CareTeam"),
    "goals": ApiOption("Goal.Search (Patient) (R4)", "Goal"),
    "medication_administrations": ApiOption("MedicationAdministration.Search (R4)", "MedicationAdministration",
        "Epic R4 catalog API; outside the automatic distribution variants in the supplied list.",
    ),
    "scheduled_surgeries": ApiOption("Appointment.Search (Scheduled Surgeries) (R4)", "Appointment",
        "Not on Epic's automatic distribution list. The health system must enable this API for your client ID.",
    ),
    "scheduled_surgeries_read": ApiOption("Appointment.Read (Scheduled Surgeries) (R4)", "Appointment",
        "Read scope for a specific scheduled-surgery Appointment; the explorer currently uses Appointment search.",
        is_read=True,
    ),
    "appointments": ApiOption("Appointment.Search (Appointments) (R4)", "Appointment",
        "Appointments are also outside the automatic distribution list.",
    ),
    "outside_allergies": ApiOption("AllergyIntolerance.Search (Outside Record) (R4)", "AllergyIntolerance", "USCDI v3 outside-record API."),
    "outside_binary_notes": ApiOption("Binary.Read (Outside Record - Clinical Notes) (R4)", "Binary", "Used only for an attachment linked from a patient-scoped outside-record DocumentReference.", is_read=True),
    "outside_care_plans": ApiOption("CarePlan.Search (Outside Record) (R4)", "CarePlan", "USCDI v3 outside-record API."),
    "outside_care_teams": ApiOption("CareTeam.Search (Outside Record) (R4)", "CareTeam", "USCDI v3 outside-record API."),
    "outside_condition_diagnoses": ApiOption("Condition.Search (Outside Record Encounter Diagnosis) (R4)", "Condition", "USCDI v3 outside-record API."),
    "outside_condition_problems": ApiOption("Condition.Search (Outside Record Problems) (R4)", "Condition", "USCDI v3 outside-record API."),
    "outside_condition_health_concerns": ApiOption("Condition.Search (Outside Record Health Concern) (R4)", "Condition", "USCDI v3 outside-record API."),
    "outside_coverage": ApiOption("Coverage.Search (Outside Record) (R4)", "Coverage", "USCDI v3 outside-record API."),
    "outside_devices": ApiOption("Device.Search (Outside Record) (R4)", "Device", "USCDI v3 outside-record API."),
    "outside_diagnostic_reports": ApiOption("DiagnosticReport.Search (Outside Record Results) (R4)", "DiagnosticReport", "USCDI v3 outside-record API."),
    "outside_documents": ApiOption("DocumentReference.Search (Outside Record - Clinical Notes) (R4)", "DocumentReference", "USCDI v3 outside-record API."),
    "outside_encounters": ApiOption("Encounter.Search (Outside Record) (R4)", "Encounter", "USCDI v3 outside-record API."),
    "outside_goals": ApiOption("Goal.Search (Outside Record) (R4)", "Goal", "USCDI v3 outside-record API."),
    "outside_immunizations": ApiOption("Immunization.Search (Outside Record) (R4)", "Immunization", "USCDI v3 outside-record API."),
    "outside_medication_dispenses": ApiOption("MedicationDispense.Search (Outside Record) (R4)", "MedicationDispense", "USCDI v3 outside-record API."),
    "outside_medication_requests": ApiOption("MedicationRequest.Search (Outside Record) (R4)", "MedicationRequest", "USCDI v3 outside-record API."),
    "outside_observations": ApiOption("Observation.Search (Outside Record Results) (R4)", "Observation", "USCDI v3 outside-record API."),
    "outside_vitals": ApiOption("Observation.Search (Outside Record Vital Signs) (R4)", "Observation", "USCDI v3 outside-record API."),
    "outside_social_history": ApiOption("Observation.Search (Outside Record Smoking Status) (R4)", "Observation", "USCDI v3 outside-record API."),
    "outside_assessments": ApiOption("Observation.Search (Outside Record Screening Assessment) (R4)", "Observation", "USCDI v3 outside-record API."),
    "outside_procedures": ApiOption("Procedure.Search (Outside Record) (R4)", "Procedure", "USCDI v3 outside-record API."),
    "outside_specimens": ApiOption("Specimen.Search (Outside Record) (R4)", "Specimen", "USCDI v3 outside-record API."),
}


@dataclass(frozen=True)
class Preset:
    label: str
    resource_type: str
    kind: str
    allowed_parameters: frozenset[str]
    default_parameters: tuple[tuple[str, str], ...] = ()
    patient_parameter: str = "patient"
    patient_value_prefix: bool = False
    api_key: str | None = None
    note: str = ""
    alternate_api_keys: tuple[str, ...] = ()


_OBSERVATION_PARAMETERS = frozenset({"category", "code", "date", "_sort", "_count"})
_COMMON_PARAMETERS = frozenset({"_count"})

PRESETS: dict[str, Preset] = {
    "patient": Preset("Patient demographics", "Patient", "read", frozenset()),
    "all": Preset("All observations", "Observation", "search", _OBSERVATION_PARAMETERS,
                   api_key=None, note="May return only the Observation variants enabled for this Epic client."),
    "labs": Preset("Laboratory observations", "Observation", "search", _OBSERVATION_PARAMETERS,
                   (("category", "laboratory"),), api_key="obs_labs", alternate_api_keys=("outside_observations",)),
    "lab-hgb": Preset("Hemoglobin (LOINC 718-7)", "Observation", "search", _OBSERVATION_PARAMETERS,
                       (("category", "laboratory"), ("code", "http://loinc.org|718-7")), api_key="obs_labs",
                       alternate_api_keys=("outside_observations",)),
    "vitals": Preset("Vital signs", "Observation", "search", _OBSERVATION_PARAMETERS,
                      (("category", "vital-signs"),), api_key="obs_vitals", alternate_api_keys=("outside_vitals",)),
    "social-history": Preset("Smoking and social history", "Observation", "search",
                              _OBSERVATION_PARAMETERS, (("category", "social-history"),), api_key="obs_social",
                              alternate_api_keys=("outside_social_history",)),
    "smartdata": Preset("SmartData Elements", "Observation", "search", _OBSERVATION_PARAMETERS,
                         (("category", "smartdata"),), api_key="obs_smartdata",
                         note="Searches patient-level SmartData Elements."),
    "assessments": Preset("Assessments", "Observation", "search", _OBSERVATION_PARAMETERS,
                          (("category", "survey"),), api_key="obs_assessments",
                          alternate_api_keys=("outside_assessments",)),
    "problems": Preset("Problem list", "Condition", "search", frozenset({"category", "_count"}),
                        (("category", "problem-list-item"),), api_key="condition_problems",
                        alternate_api_keys=("outside_condition_problems", "outside_condition_health_concerns")),
    "medical-history": Preset("Medical history", "Condition", "search",
                               frozenset({"category", "_count"}), (("category", "medical-history"),),
                               api_key="condition_history",
                               note="Uses the patient-scoped Condition search enabled by Epic's Medical History API."),
    "encounter-diagnoses": Preset("Encounter diagnoses", "Condition", "search",
                                   frozenset({"category", "_count"}), (("category", "encounter-diagnosis"),),
                                   api_key="condition_diagnoses", note="USCDI v3 API.",
                                   alternate_api_keys=("outside_condition_diagnoses",)),
    "encounters": Preset("Encounter history", "Encounter", "search", _COMMON_PARAMETERS,
                         api_key="encounters", alternate_api_keys=("outside_encounters",)),
    "medication-requests": Preset("Medication orders", "MedicationRequest", "search",
                                  _COMMON_PARAMETERS, api_key="medication_requests",
                                  alternate_api_keys=("outside_medication_requests",)),
    "medication-dispenses": Preset("Medication dispensing", "MedicationDispense", "search",
                                   _COMMON_PARAMETERS, api_key="medication_dispenses", note="USCDI v3 API.",
                                   alternate_api_keys=("outside_medication_dispenses",)),
    "allergies": Preset("Allergies and intolerances", "AllergyIntolerance", "search",
                         _COMMON_PARAMETERS, api_key="allergies", alternate_api_keys=("outside_allergies",)),
    "documents": Preset("Documents and reports", "DocumentReference", "search",
                         _COMMON_PARAMETERS, api_key="document_references",
                         note="Linked content requires a separate Binary read.",
                         alternate_api_keys=("document_labs", "document_handoff", "document_radiology", "outside_documents")),
    "diagnostic-reports": Preset("Laboratory and diagnostic reports", "DiagnosticReport", "search",
                                 _COMMON_PARAMETERS, api_key="diagnostic_reports",
                                 alternate_api_keys=("outside_diagnostic_reports",)),
    "procedures": Preset("Performed surgeries and procedures", "Procedure", "search",
                         _COMMON_PARAMETERS, api_key="procedures", alternate_api_keys=("outside_procedures",)),
    "service-requests": Preset("Procedure orders (ServiceRequest)", "ServiceRequest", "search",
                               _COMMON_PARAMETERS, api_key="service_requests", note="USCDI v3 API."),
    "specimens": Preset("Specimens", "Specimen", "search", _COMMON_PARAMETERS,
                        patient_parameter="subject", patient_value_prefix=True, api_key="specimens", note="USCDI v3 API.",
                        alternate_api_keys=("outside_specimens",)),
    "immunizations": Preset("Immunizations", "Immunization", "search", _COMMON_PARAMETERS,
                            api_key="immunizations", alternate_api_keys=("outside_immunizations",)),
    "devices": Preset("Devices (implants, lines, drains, airways)", "Device", "search", _COMMON_PARAMETERS, api_key="devices",
                      alternate_api_keys=("device_lines", "outside_devices")),
    "coverage": Preset("Insurance coverage", "Coverage", "search", _COMMON_PARAMETERS,
                       patient_parameter="beneficiary", patient_value_prefix=True, api_key="coverage", note="USCDI v3 API.",
                       alternate_api_keys=("outside_coverage",)),
    "care-plans": Preset("Care plans", "CarePlan", "search", frozenset({"category", "_count"}),
                         (("category", "38717003"),), api_key="care_plans",
                         alternate_api_keys=("outside_care_plans",)),
    "care-teams": Preset("Care teams", "CareTeam", "search", _COMMON_PARAMETERS, api_key="care_teams",
                         alternate_api_keys=("outside_care_teams",)),
    "goals": Preset("Patient goals", "Goal", "search", _COMMON_PARAMETERS, api_key="goals",
                    alternate_api_keys=("outside_goals",)),
    "medication-administrations": Preset("Medication administrations", "MedicationAdministration", "search", _COMMON_PARAMETERS, api_key="medication_administrations"),
    "scheduled-surgeries": Preset("Scheduled surgeries (Appointment)", "Appointment", "search",
                                   frozenset({"service-category", "date", "_sort", "_count"}),
                                   (("service-category", "surgery"),),
                                   api_key="scheduled_surgeries",
                                   note="Not auto-distributed; ask the health system to enable Appointment.Search (Scheduled Surgeries) for this client ID."),
    "appointments": Preset("Upcoming appointments", "Appointment", "search",
                            frozenset({"service-category", "date", "_sort", "_count"}),
                            (("service-category", "appointment"),),
                            api_key="appointments"),
}

DEFAULT_OBSERVATION_PRESET = "all"
DEFAULT_API_OPTIONS = ("obs_labs",)
# See “Selected R4 APIs” in README.md. Patient.Read is automatic.
DEFAULT_SANDBOX_API_OPTIONS = (
    "obs_labs", "obs_vitals", "obs_social", "obs_smartdata", "obs_assessments",
    "condition_problems", "condition_diagnoses", "encounters", "medication_requests",
    "medication_dispenses", "allergies", "document_references", "document_labs", "binary_notes",
    "binary_labs", "diagnostic_reports", "procedures", "service_requests", "specimens",
    "immunizations", "devices", "coverage", "care_plans", "care_teams", "goals",
    "outside_allergies", "outside_binary_notes", "outside_care_plans", "outside_care_teams",
    "outside_condition_diagnoses", "outside_condition_problems",
    "outside_condition_health_concerns", "outside_coverage", "outside_devices",
    "outside_diagnostic_reports", "outside_documents", "outside_encounters", "outside_goals",
    "outside_immunizations", "outside_medication_dispenses", "outside_medication_requests",
    "outside_observations", "outside_vitals", "outside_social_history", "outside_assessments",
    "outside_procedures", "outside_specimens",
)
ALL_SELECTED_PRESET_KEY = "all-selected"
ALL_AUTHORIZED_PRESET_KEY = "all-authorized"
ALL_SELECTED_PRESET_LABEL = "All selected API variants"
MAX_BATCH_ATTACHMENTS = 5
ALL_SELECTED_PRESET_NOTE = (
    "Fetches the first page of each selected search group and shows dated results newest first. "
    "Selected Observation APIs share one search. Page size applies to each search. If a Binary.Read API "
    f"is authorized, the app fetches up to {MAX_BATCH_ATTACHMENTS} linked attachments. Fetch others individually."
)
SANDBOX_ALL_SELECTED_PRESET_NOTE = (
    "Fetches the first page of each selected search, including one search per Observation category. "
    "Server date sort can be tried for Observation and Appointment searches. Those results show Epic's order. "
    "Other dated results are displayed newest first. "
    "Page size applies to each search. With Binary.Read authorization, the app fetches up to "
    f"{MAX_BATCH_ATTACHMENTS} linked attachments. Fetch others individually."
)
SANDBOX_ALL_OBSERVATIONS_NOTE = (
    "Searches each selected Observation category separately. Enter a code to run a single code search."
)
COMPARE_OBSERVATIONS_PRESET_KEY = "compare-observations"
COMPARE_OBSERVATIONS_PRESET_LABEL = "Compare Observation searches"
COMPARE_OBSERVATIONS_PRESET_NOTE = (
    "Compares All observations with the authorized Labs, Vitals, and Social History searches. "
    "Page size applies to each request. Additional pages can be fetched separately."
)
SANDBOX_COMPARE_OBSERVATIONS_PRESET_NOTE = (
    "Compares results from the selected Observation category searches. Counts reflect the pages fetched so far."
)
OBSERVATION_CATEGORY_PRESETS = ("labs", "vitals", "social-history", "smartdata", "assessments")


def api_keys_for_resource(resource_type: str) -> frozenset[str]:
    return frozenset(key for key, option in API_OPTIONS.items()
                     if resource_type == option.resource_type)


def api_keys_for_preset(preset: Preset) -> frozenset[str]:
    if preset.api_key:
        return frozenset((preset.api_key, *preset.alternate_api_keys))
    return api_keys_for_resource(preset.resource_type)


# Mock Observation variants share one broad search. Epic dispatches them
# by category, using the individual search presets.
BATCH_QUERY_GROUPS = tuple(
    (key, api_keys_for_preset(preset))
    for key, preset in PRESETS.items()
    if preset.kind == "search" and (preset.resource_type != "Observation" or key == "all")
)


def observation_category_presets(option_keys: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    return tuple(key for key in OBSERVATION_CATEGORY_PRESETS
                 if api_keys_for_preset(PRESETS[key]).intersection(option_keys))


def selected_query_presets(option_keys: list[str] | tuple[str, ...], *, sandbox: bool = False) -> tuple[str, ...]:
    """Return one FHIR search preset per query group represented by selected APIs."""
    groups = tuple(key for key, api_keys in BATCH_QUERY_GROUPS if api_keys.intersection(option_keys))
    if sandbox and DEFAULT_OBSERVATION_PRESET in groups:
        other_groups = tuple(key for key in groups if key != DEFAULT_OBSERVATION_PRESET)
        return (*observation_category_presets(option_keys), *other_groups)
    return groups


def observation_comparison_presets(option_keys: list[str], *, sandbox: bool = False) -> tuple[str, ...]:
    if sandbox:
        return observation_category_presets(option_keys)
    categories = tuple(key for key in ("labs", "vitals", "social-history")
                       if api_keys_for_preset(PRESETS[key]).intersection(option_keys))
    return (DEFAULT_OBSERVATION_PRESET, *categories) if categories else ()


def preset_is_available(preset_key: str, selected_api_variants: list[str] | tuple[str, ...],
                        *, selection_made: bool = True) -> bool:
    """Whether the current OAuth request included an API variant for a preset."""
    if not selection_made:
        return True
    preset = PRESETS.get(preset_key)
    return bool(preset and api_keys_for_preset(preset).intersection(selected_api_variants))


def resources_for_api_options(option_keys: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """Return stable, deduplicated resource types represented by Epic API variants."""
    return tuple(dict.fromkeys(("Patient", *(option.resource_type for key, option in API_OPTIONS.items()
                                            if key in option_keys))))


def valid_patient_id(patient_id: str) -> bool:
    return patient_id not in {".", ".."} and bool(re.fullmatch(r"[A-Za-z0-9.-]{1,64}", patient_id))


def patient_search_value(preset: Preset, patient_id: str) -> str:
    return f"Patient/{patient_id}" if preset.patient_value_prefix else patient_id


def make_fhir_url(base_url: str, patient_id: str, preset_key: str,
                  parameters: list[tuple[str, str]] | None = None) -> str:
    """Build a patient-bound URL and reject arbitrary resources/parameters."""
    preset = PRESETS.get(preset_key)
    if preset is None:
        raise ValueError("Unknown query preset.")
    if not valid_patient_id(patient_id):
        raise ValueError("Invalid patient context.")

    root = base_url.rstrip("/")
    if preset.kind == "read":
        return f"{root}/Patient/{patient_id}"

    supplied = parameters if parameters is not None else list(preset.default_parameters)
    # Adding paging or sorting must not remove the selector for these Epic APIs.
    if preset.resource_type in {"Appointment", "Condition", "CarePlan"}:
        for selector, value in preset.default_parameters:
            if not any(key == selector for key, _ in supplied):
                supplied = [(selector, value), *supplied]
    patient_value = patient_search_value(preset, patient_id)
    params: list[tuple[str, str]] = [(preset.patient_parameter, patient_value)]
    seen: set[str] = {preset.patient_parameter}
    for key, value in supplied:
        if key not in preset.allowed_parameters:
            raise ValueError(f"Unsupported search parameter: {key}")
        if key in seen and key != "date":
            raise ValueError(f"Duplicate search parameter: {key}")
        if not value or len(value) > 256:
            raise ValueError(f"Invalid value for {key}.")
        if key == "_count":
            if not value.isdigit() or not 1 <= int(value) <= 200:
                raise ValueError("_count must be between 1 and 200.")
        if key == "_sort" and value not in {"date", "-date", "_lastUpdated", "-_lastUpdated"}:
            raise ValueError("Unsupported sort field.")
        if key in {"date", "category", "code"} and any(char in value for char in "\r\n"):
            raise ValueError(f"Invalid value for {key}.")
        seen.add(key)
        params.append((key, value))
    return f"{root}/{preset.resource_type}?{urlencode(params)}"
