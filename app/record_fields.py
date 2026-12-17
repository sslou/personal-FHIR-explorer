"""Shared patient, result and attachment text for both views. Escape at rendering time."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from html.parser import HTMLParser
import re
from typing import Any

from striprtf.striprtf import rtf_to_text


def patient_name(patient: dict[str, Any] | None) -> str:
    if not patient:
        return "Not connected"
    names = patient.get("name") or []
    if not isinstance(names, list) or not names:
        return "Name not supplied"
    name = names[0]
    given_names = name.get("given", []) if isinstance(name, dict) else []
    if isinstance(given_names, str):
        given_names = [given_names]
    given = " ".join(str(item) for item in given_names) if isinstance(given_names, list) else ""
    family = str(name.get("family", "")) if isinstance(name, dict) else ""
    return (given + " " + family).strip() or "Name not supplied"


_RESOURCE_DATE_FIELDS = (
    "effectiveDateTime", "effectiveInstant", "effectivePeriod.start", "issued", "authoredOn",
    "occurrenceDateTime", "occurrencePeriod.start", "whenHandedOver", "whenPrepared",
    "performedDateTime", "performedPeriod.start", "date", "start", "recordedDate",
    "period.start", "onsetDateTime", "onsetPeriod.start", "context.period.start",
    "collection.collectedDateTime", "collection.collectedPeriod.start", "receivedTime",
    "created", "startDate", "manufactureDate",
)


def date_order(value: str) -> datetime:
    if re.fullmatch(r"[0-9]{4}", value):
        value += "-01-01"
    elif re.fullmatch(r"[0-9]{4}-[0-9]{2}", value):
        value += "-01"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def resource_summary(resource: dict[str, Any]) -> tuple[str, str, str, str]:
    rid = str(resource.get("id", "—"))
    date = next((value for path in _RESOURCE_DATE_FIELDS
                 if isinstance(value := _path_value(resource, path), str) and value), "—")
    display = ""
    for key in ("code", "medicationCodeableConcept", "medicationReference", "vaccineCode",
                "type", "serviceType", "category", "title", "name", "description"):
        concept = resource.get(key)
        concepts = concept if isinstance(concept, list) else [concept]
        for item in concepts:
            if not isinstance(item, dict):
                continue
            codings = item.get("coding", [])
            display = next((entry.get("display") for entry in codings
                            if isinstance(entry, dict) and entry.get("display")), "") \
                if isinstance(codings, list) else ""
            display = display or str(item.get("text") or item.get("display") or "")
            if display:
                break
        if display:
            break
    meta = resource.get("meta", {})
    tags = meta.get("tag", []) if isinstance(meta, dict) else []
    is_outside = any(isinstance(tag, dict) and tag.get("code") == "outside-record"
                     for tag in tags) if isinstance(tags, list) else False
    if is_outside:
        display = f"{display} (synthetic outside record)" if display else "Synthetic outside record"
    val = ""
    for key in ("valueQuantity", "valueCodeableConcept", "valueString", "valueInteger",
                "valueDecimal", "valueBoolean", "valueDateTime", "valueTime", "valueRange", "valueRatio"):
        if key in resource:
            val = format_fhir_value(resource[key])
            if val:
                break
    val = val or format_fhir_value(resource.get("description")) or resource.get("status")
    return rid, date, display, str(val or "—")


_OVERVIEW_FIELDS: dict[str, tuple[tuple[str, tuple[str, ...]], ...]] = {
    "Observation": (("Category", ("category",)), ("Status", ("status",)),
                    ("Interpretation", ("interpretation",)), ("Body site", ("bodySite",)),
                    ("Components", ("component",))),
    "Condition": (("Clinical status", ("clinicalStatus",)), ("Verification", ("verificationStatus",)),
                  ("Category", ("category",)), ("Onset", ("onsetDateTime", "onsetPeriod")),
                  ("Recorded", ("recordedDate",))),
    "Encounter": (("Status", ("status",)), ("Class", ("class",)), ("Period", ("period",)),
                  ("Location", ("location.location",)), ("Service provider", ("serviceProvider",))),
    "MedicationRequest": (("Status", ("status",)), ("Intent", ("intent",)),
                           ("Dosage", ("dosageInstruction",)), ("Authored", ("authoredOn",)),
                           ("Reason", ("reasonCode",))),
    "MedicationDispense": (("Status", ("status",)), ("Handed over", ("whenHandedOver",)),
                            ("Quantity", ("quantity",)), ("Days supply", ("daysSupply",))),
    "AllergyIntolerance": (("Clinical status", ("clinicalStatus",)),
                            ("Verification", ("verificationStatus",)), ("Criticality", ("criticality",)),
                            ("Reaction", ("reaction.manifestation",)), ("Onset", ("onsetDateTime",))),
    "DocumentReference": (("Status", ("status",)), ("Document status", ("docStatus",)),
                          ("Author", ("author",)), ("Attachment", ("content.attachment.title",)),
                          ("Format", ("content.attachment.contentType",))),
    "Binary": (("Content type", ("contentType",)), ("Patient context", ("securityContext",)),
               ("Text preview", ("__binary_preview__",))),
    "DiagnosticReport": (("Status", ("status",)), ("Category", ("category",)),
                          ("Conclusion", ("conclusion",)), ("Related results", ("result",)),
                          ("Effective", ("effectiveDateTime", "effectivePeriod"))),
    "Procedure": (("Status", ("status",)), ("Performed", ("performedDateTime", "performedPeriod")),
                  ("Reason", ("reasonCode",)), ("Body site", ("bodySite",))),
    "ServiceRequest": (("Status", ("status",)), ("Intent", ("intent",)),
                        ("Expected time", ("occurrenceDateTime", "occurrencePeriod")),
                        ("Authored", ("authoredOn",)), ("Reason", ("reasonCode",))),
    "Specimen": (("Status", ("status",)), ("Collected", ("collection.collectedDateTime", "collection.collectedPeriod")),
                 ("Received", ("receivedTime",)), ("Container", ("container",))),
    "Immunization": (("Status", ("status",)), ("Occurrence", ("occurrenceDateTime", "occurrenceString")),
                     ("Dose", ("doseQuantity",)), ("Lot", ("lotNumber",))),
    "Device": (("Status", ("status",)), ("Manufacturer", ("manufacturer",)),
               ("Manufactured", ("manufactureDate",)), ("Expires", ("expirationDate",)),
               ("Device name", ("deviceName.name",))),
    "Coverage": (("Status", ("status",)), ("Period", ("period",)),
                 ("Payor", ("payor",)), ("Coverage class", ("class",))),
    "CarePlan": (("Status", ("status",)), ("Intent", ("intent",)), ("Period", ("period",)),
                 ("Created", ("created",)), ("Activities", ("activity.detail.description",)),
                 ("Goals", ("goal",))),
    "CareTeam": (("Status", ("status",)), ("Period", ("period",)),
                 ("Participants", ("participant",))),
    "Goal": (("Status", ("lifecycleStatus",)), ("Achievement", ("achievementStatus",)),
             ("Start", ("startDate", "startCodeableConcept")), ("Target", ("target",))),
    "MedicationAdministration": (("Status", ("status",)),
                                  ("Effective", ("effectiveDateTime", "effectivePeriod")),
                                  ("Dosage", ("dosage.text", "dosage.dose")),
                                  ("Route", ("dosage.route",))),
    "Appointment": (("Status", ("status",)), ("Ends", ("end",)),
                    ("Participants", ("participant.actor",)), ("Reason", ("reasonCode",))),
}


def _path_value(resource: dict[str, Any], path: str) -> Any:
    if path == "__binary_preview__":
        return _binary_preview(resource)
    values: list[Any] = [resource]
    for part in path.split("."):
        next_values: list[Any] = []
        for value in values:
            items = value if isinstance(value, list) else [value]
            for item in items:
                if isinstance(item, dict) and part in item:
                    next_values.append(item[part])
        values = next_values
        if not values:
            return None
    return values[0] if len(values) == 1 else values


def format_fhir_value(value: Any, depth: int = 0) -> str:
    if depth > 4 or value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (str, int, float)):
        return str(value).strip()
    if isinstance(value, list):
        pieces = [format_fhir_value(item, depth + 1) for item in value[:5]]
        return "; ".join(piece for piece in pieces if piece)
    if not isinstance(value, dict):
        return ""

    if "value" in value:
        amount = format_fhir_value(value.get("value"), depth + 1)
        unit = value.get("unit") or value.get("code")
        amount = f'{value.get("comparator", "")}{amount}'
        return f"{amount} {unit}".strip() if unit else amount
    if "start" in value or "end" in value:
        start = format_fhir_value(value.get("start"), depth + 1)
        end = format_fhir_value(value.get("end"), depth + 1)
        return " to ".join(part for part in (start, end) if part)
    if "reference" in value:
        return str(value.get("display") or value.get("reference") or "")
    if any(key in value for key in ("line", "city", "district", "state", "postalCode", "country")):
        address = [*format_fhir_value(value.get("line", []), depth + 1).split("; "),
                   *[str(value.get(key, "")).strip() for key in ("city", "state", "postalCode", "country")
                     if value.get(key)]]
        return ", ".join(part for part in address if part)
    if "numerator" in value or "denominator" in value:
        numerator = format_fhir_value(value.get("numerator"), depth + 1)
        denominator = format_fhir_value(value.get("denominator"), depth + 1)
        return " / ".join(part for part in (numerator, denominator) if part)
    for key in ("text", "display", "valueString", "valueInteger", "valueBoolean", "name",
                "description", "title", "code", "coding", "actor", "member", "role",
                "manifestation", "dose", "route", "quantity", "url"):
        if key in value:
            formatted = format_fhir_value(value[key], depth + 1)
            if formatted:
                return formatted
    return ""


class _HTMLNoteText(HTMLParser):
    """Extract visible note text without rendering server-supplied markup."""

    _BLOCKS = {"address", "article", "blockquote", "br", "div", "h1", "h2", "h3", "h4",
               "li", "ol", "p", "section", "table", "td", "th", "tr", "ul"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden_depth = 0

    def handle_starttag(self, tag: str, _attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self.hidden_depth += 1
        elif not self.hidden_depth and tag in self._BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"} and self.hidden_depth:
            self.hidden_depth -= 1
        elif not self.hidden_depth and tag in self._BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.hidden_depth:
            self.parts.append(data)


def binary_text(resource: dict[str, Any]) -> str:
    content_type = str(resource.get("contentType", "")).lower()
    media_type = content_type.split(";", 1)[0].strip()
    if media_type not in {"text/plain", "text/html", "application/xhtml+xml", "text/rtf",
                          "application/rtf", "application/x-rtf"}:
        return ""
    encoded = resource.get("data")
    if not isinstance(encoded, str) or not encoded:
        return ""
    try:
        content = base64.b64decode(encoded, validate=True)
    except (ValueError, base64.binascii.Error):
        return ""
    if media_type in {"text/rtf", "application/rtf", "application/x-rtf"}:
        try:
            text = rtf_to_text(content.decode("latin-1"), errors="replace")
        except (ValueError, UnicodeError, TypeError):
            return ""
    else:
        decoded = content.decode("utf-8", errors="replace")
        if media_type in {"text/html", "application/xhtml+xml"}:
            parser = _HTMLNoteText()
            try:
                parser.feed(decoded)
                parser.close()
            except (ValueError, AssertionError):
                return ""
            text = "".join(parser.parts)
        else:
            text = decoded
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _binary_preview(resource: dict[str, Any]) -> str:
    text = binary_text(resource)
    if len(text) > 240:
        return text[:240].rstrip() + "…"
    return text


def overview_fields(resource: dict[str, Any], primary_value: str) -> list[tuple[str, str]]:
    fields: list[tuple[str, str]] = []
    for label, paths in _OVERVIEW_FIELDS.get(str(resource.get("resourceType", "")), ()):
        value = None
        for path in paths:
            value = _path_value(resource, path)
            if value not in (None, "", []):
                break
        formatted = format_fhir_value(value)
        if formatted and formatted.casefold() != primary_value.casefold():
            fields.append((label, formatted))
    return fields
