from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.export import delete_export, list_exports, write_export
from app.session_store import BrowserSession, QueryResult


class ExportTests(unittest.TestCase):
    def test_manifest_distinguishes_search_limits_from_unloaded_attachments(self):
        session = BrowserSession(patient={"resourceType": "Patient", "id": "synthetic"},
                                 patient_id="synthetic", patient_confirmed=True)
        query = QueryResult("a", "Documents", "https://example.invalid/DocumentReference",
                            resource_type="DocumentReference", total=1)
        query.pages.append({"resourceType": "Bundle", "total": 1, "entry": [
            {"resource": {"resourceType": "DocumentReference", "id": "doc",
                          "content": [{"attachment": {"url": url}}
                                      for url in ("Binary/a", "Binary/a", "Binary/b")]}},
            {"search": {"mode": "outcome"}, "resource": {"resourceType": "OperationOutcome",
             "issue": [{"severity": "warning", "code": "suppressed"}]}},
        ]})
        session.queries.append(query)
        session.loaded_attachments.add("Binary/b")
        with tempfile.TemporaryDirectory() as folder:
            path = write_export(session, "sandbox", "https://example.invalid", Path(folder))
            item = json.loads((path / "manifest.json").read_text())["completeness"][0]
            self.assertEqual(item["unique_resources"], 1)
            self.assertEqual(item["attachment_links"], 2)
            self.assertEqual(item["attachments_loaded"], 1)
            self.assertFalse(item["has_next_page"])
            self.assertTrue(item["results_limited"])
            self.assertTrue(item["partial"])

    def test_partial_snapshot_tracks_unfetched_pages_and_preserves_failure_reason(self):
        patient = {"resourceType": "Patient", "id": "synthetic"}
        session = BrowserSession(patient=patient, patient_id=patient["id"], patient_confirmed=True)
        query = QueryResult("a", "Labs", "https://example.invalid/Observation", total=2,
                            next_url="https://example.invalid/Observation?page=2")
        query.pages.append({"resourceType": "Bundle", "entry": [{"resource": {"resourceType": "Observation"}}]})
        session.queries.append(query)
        with tempfile.TemporaryDirectory() as temporary:
            for link, reason, expected in [(query.next_url, None, "More pages available."),
                                           (None, "Limit reached", "Limit reached"), (None, None, None)]:
                query.next_url = link
                query.partial_reason = reason
                if not expected:
                    query.pages.append(query.pages[0])
                path = write_export(session, "sandbox", "https://example.invalid", Path(temporary))
                item = json.loads((path / "manifest.json").read_text())["completeness"][0]
                self.assertEqual(item["partial"], bool(expected))
                self.assertEqual(item["partial_reason"], expected)
                self.assertEqual(item["has_next_page"], bool(link))
                self.assertEqual(item["reported_total"], 2)
                self.assertEqual(item["resources_fetched"], len(query.pages))

    def test_export_preserves_raw_fhir_and_excludes_credentials(self):
        resource = {
            "resourceType": "Observation", "id": "synthetic-obs",
            "code": {"coding": [{"system": "http://loinc.org", "code": "718-7", "display": "Hemoglobin"}]},
            "extension": [{"url": "https://example.invalid/extra", "valueString": "preserve me"}],
            "valueQuantity": {"value": 14.0, "unit": "g/dL"},
            "meta": {"profile": ["http://example.invalid/profile"]},
        }
        page = {"resourceType": "Bundle", "type": "searchset", "total": 1,
                "entry": [{"resource": resource}]}
        session = BrowserSession()
        session.patient_id = "synthetic-patient-001"
        session.patient = {"resourceType": "Patient", "id": session.patient_id}
        session.patient_confirmed = True
        session.access_token = "synthetic-token-must-not-export"
        query = QueryResult("query1", "Synthetic labs", "https://example.invalid/Observation")
        query.pages.append(page)
        query.request_events.append({"method": "GET", "url": "https://example.invalid/Observation?patient=synthetic-patient-001",
                                     "response_headers": {"content-type": "application/fhir+json",
                                                          "Authorization": "Bearer synthetic-token-must-not-export"}})
        session.queries.append(query)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "private-exports"
            destination = write_export(session, "sandbox", "https://example.invalid/r4", root)
            self.assertEqual(list_exports(root, "sandbox", "https://example.invalid/r4", session.patient_id), [destination])
            self.assertEqual(list_exports(root, "mock", "http://mock.fhir.local/r4", session.patient_id), [])
            self.assertEqual(list_exports(root, "sandbox", "https://other.example/r4", session.patient_id), [])
            self.assertEqual(list_exports(root, "sandbox", "https://example.invalid/r4", "different-patient"), [])
            exported = json.loads((destination / "responses" / "0001.json").read_text())
            self.assertEqual(exported, page)
            self.assertEqual(exported["entry"][0]["resource"]["code"], resource["code"])
            self.assertEqual(exported["entry"][0]["resource"]["extension"], resource["extension"])
            requests = (destination / "requests.json").read_text()
            self.assertNotIn("synthetic-token-must-not-export", requests)
            manifest = json.loads((destination / "manifest.json").read_text())
            self.assertEqual(manifest["environment"], "sandbox")
            self.assertEqual(manifest["response_page_count"], 1)
            if hasattr(destination.stat(), "st_mode"):
                self.assertEqual(destination.stat().st_mode & 0o777, 0o700)
            self.assertTrue(delete_export(destination.name, root, "sandbox", "https://example.invalid/r4", session.patient_id))
            self.assertEqual(list_exports(root, "sandbox", "https://example.invalid/r4", session.patient_id), [])

    def test_export_requires_confirmed_patient_and_delete_is_scoped(self):
        session = BrowserSession()
        session.patient_id = "synthetic-patient-001"
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(ValueError):
                write_export(session, "mock", "http://mock.fhir.local/r4", Path(temporary))
            with self.assertRaises(ValueError):
                delete_export("../outside", Path(temporary), "mock", "http://mock.fhir.local/r4", "synthetic-patient-001")

    def test_export_includes_patient_read_response_and_request_metadata(self):
        session = BrowserSession()
        session.patient_id = "synthetic-patient-001"
        session.patient = {"resourceType": "Patient", "id": session.patient_id}
        session.patient_confirmed = True
        session.patient_response = {"resourceType": "Patient", "id": session.patient_id,
                                    "name": [{"given": ["Synthetic"]}]}
        session.patient_request = {"method": "GET", "url": "https://example.invalid/Patient/synthetic-patient-001",
                                  "status": 200}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "exports"
            destination = write_export(session, "mock", "http://mock.fhir.local/r4", root)
            exported = json.loads((destination / "responses" / "0001.json").read_text())
            self.assertEqual(exported, session.patient_response)
            requests = json.loads((destination / "requests.json").read_text())
            self.assertEqual(requests, [session.patient_request])

    def test_failed_export_does_not_publish_or_leave_partial_files(self):
        patient_id = "synthetic-patient-001"
        session = BrowserSession(patient_id=patient_id, patient_confirmed=True,
                                 patient={"resourceType": "Patient", "id": patient_id})
        base = "http://mock.fhir.local/r4"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch("app.export._write_json", side_effect=OSError("disk write failed")):
                with self.assertRaises(OSError):
                    write_export(session, "mock", base, root)
            self.assertEqual(list_exports(root, "mock", base, patient_id), [])
            self.assertFalse(any(root.rglob(".export-*")))



if __name__ == "__main__":
    unittest.main()
