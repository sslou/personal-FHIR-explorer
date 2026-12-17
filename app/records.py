"""Group patient-scoped search results for chart review."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
import math
from typing import Any

from .session_store import QueryResult


@dataclass
class Record:
    resource: dict[str, Any]
    query: QueryResult
    index: int
    requests: list[str] = field(default_factory=list)

    @property
    def anchor(self) -> str:
        return f"record-{self.query.query_id}-{self.index}"

    @property
    def section(self) -> str:
        kind = self.resource.get("resourceType")
        if kind == "Observation":
            codes = {coding.get("code") for category in self.resource.get("category", [])
                     if isinstance(category, dict) for coding in category.get("coding", [])
                     if isinstance(coding, dict)}
            if "laboratory" in codes:
                return "Labs"
            if "vital-signs" in codes:
                return "Vitals"
            if not codes:
                return {"labs": "Labs", "lab-hgb": "Labs", "vitals": "Vitals"}.get(
                    self.query.preset_key, "Other")
        return {"DocumentReference": "Notes", "DiagnosticReport": "Reports",
                "MedicationRequest": "Medications", "MedicationDispense": "Medications",
                "MedicationAdministration": "Medications", "Encounter": "Encounters",
                "Condition": "Problems", "Appointment": "Appointments"}.get(kind, "Other")


def collect_records(queries: list[QueryResult]) -> list[Record]:
    """Keep one entry per type and ID. Preserve sources and separate unidentified entries."""
    records = {}
    for query in queries:
        for index, entry in enumerate(query.resources):
            resource = entry["resource"]
            key = (resource.get("resourceType"), resource.get("id") or (query.query_id, index))
            if key not in records:
                records[key] = Record(resource, query, index)
            record = records[key]
            if query.label not in record.requests:
                record.requests.append(query.label)
    return list(records.values())


@dataclass(frozen=True)
class LabPoint:
    record: Record
    date: str
    instant: datetime
    value: float
    unit: str


def lab_trends(records: list[Record]) -> list[list[LabPoint]]:
    """Only plot exact, dated quantities for the same coded test and unit."""
    series: dict[tuple[str, ...], list[LabPoint]] = {}
    for record in records:
        resource = record.resource
        if record.section != "Labs" or resource.get("status") not in {"final", "amended", "corrected"}:
            continue
        quantity = resource.get("valueQuantity")
        if not isinstance(quantity, dict) or quantity.get("comparator"):
            continue
        value = quantity.get("value")
        unit = quantity.get("unit") or quantity.get("code")
        if (type(value) not in (int, float) or not math.isfinite(value)
                or not isinstance(unit, str) or not unit.strip()):
            continue
        codes = [c for c in resource.get("code", {}).get("coding", [])
                 if isinstance(c, dict) and c.get("code") and c.get("system")]
        if not codes:
            continue
        code = next((c for c in codes if c["system"] == "http://loinc.org"), codes[0])
        date = resource.get("effectiveDateTime") or resource.get("effectiveInstant")
        if not isinstance(date, str) or len(date) < 10:
            continue
        try:
            instant = datetime.fromisoformat(date)
        except ValueError:
            continue
        if not instant.tzinfo:
            instant = instant.replace(tzinfo=UTC)
        key = (code["system"], code["code"], quantity.get("system", ""),
               quantity.get("code", ""), unit)
        series.setdefault(key, []).append(LabPoint(record, date, instant, value, unit))
    return [sorted(points, key=lambda point: point.instant) for points in series.values()]
