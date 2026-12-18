import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.export import saved_exports
from app.main import COOKIE_NAME, create_app
from app.session_store import SessionStore
from tests.helpers import hidden_inputs, mock_config


class SavedExportTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = patch("app.export.private_data_root", return_value=Path(directory.name) / "exports")
        root.start()
        self.addCleanup(root.stop)
        self.store = SessionStore()
        self.client = TestClient(create_app(mock_config(), store=self.store), base_url="http://localhost:8765")
        self.addCleanup(self.client.close)
        self.csrf = hidden_inputs(self.client.get("/").text)["csrf"]

    def post(self, path, **data):
        return self.client.post(path, data={"csrf": self.csrf, **data})

    def save(self, preset="all-authorized"):
        auth = self.post("/connect", api_selection="custom", api_obs_labs="yes",
                         api_document_references="yes", api_binary_notes="yes")
        self.post("/mock/authorize/approve", **hidden_inputs(auth.text))
        self.post("/query", confirm_patient="yes", preset=preset, count="1")
        self.post("/export")
        folder, = saved_exports()
        self.assertEqual(self.post("/open-export", export_id=folder.name).status_code, 409)
        self.post("/disconnect")
        return folder

    def test_empty_source_and_switch_back(self):
        page = self.post("/mode", mode="saved")
        self.assertIn("No saved exports", page.text)
        self.assertIn('value="saved" aria-pressed="true">Saved Exports', page.text)
        self.assertNotIn("SMART discovery", page.text)
        self.assertNotIn('action="/connect"', page.text)
        self.csrf = hidden_inputs(page.text)["csrf"]
        self.assertEqual(self.post("/discover").status_code, 409)
        mock = self.post("/mode", mode="mock")
        self.assertIn('value="mock" aria-pressed="true"', mock.text)

    def test_round_trip(self):
        folder = self.save()
        picker = self.post("/mode", mode="saved").text
        self.csrf = hidden_inputs(picker)["csrf"]
        self.assertIn(folder.name, picker)
        self.assertNotIn(str(folder), picker)
        self.assertNotIn("Synthetic operative planning note", picker)
        self.assertEqual(self.post("/open-export", csrf="bad", export_id=folder.name).status_code, 403)
        page = self.post("/open-export", export_id=folder.name)
        self.assertIn("No live connection", page.text, page.text[:750])
        self.assertIn('value="saved" aria-pressed="true">Saved Exports', page.text)
        for text in ('data-view="chart"', 'data-view="technical"', "Export manifest",
                     "Synthetic operative planning note", "Raw JSON response", "Observation/",
                     "Raw Patient.read response", "Request inspector"):
            self.assertIn(text, page.text, text)
        for path in ("/discover", "/connect", "/query", "/next-page", "/fetch-binary", "/delete-export", "/export"):
            self.assertNotIn(f'action="{path}"', page.text, path)
            self.assertEqual(self.post(path).status_code, 409)
        session = self.store.get(self.client.cookies[COOKIE_NAME])
        self.assertFalse(session.access_token)
        self.assertEqual(len(session.loaded_attachments), 3)
        self.assertTrue(any(len(q.pages) > 1 for q in session.queries))
        self.assertIn("Close export", self.client.get("/").text)
        closed = self.post("/disconnect", csrf=hidden_inputs(page.text)["csrf"])
        self.assertIn("Saved export closed", closed.text)
        self.assertIn("Open export", closed.text)
        self.assertNotIn("Synthetic operative planning note", closed.text)
        self.assertEqual(saved_exports(), [folder])

    def test_legacy_partial_export(self):
        folder = self.save("all-selected")
        path = folder / "manifest.json"
        manifest = json.loads(path.read_text())
        for item in manifest["completeness"]:
            del item["request_count"], item["preset_key"]
        path.write_text(json.dumps(manifest))
        page = self.post("/open-export", export_id=folder.name)
        self.assertIn("More pages available", page.text, page.text[:750])
        self.assertIn("Synthetic operative planning note", page.text)
        self.assertNotIn("Fetch next page", page.text)

    def test_legacy_failed_continuation_without_response_page(self):
        folder = self.save("all-selected")
        path = folder / "manifest.json"
        manifest = json.loads(path.read_text())
        first = manifest["completeness"][0]
        self.assertTrue(first["has_next_page"])
        del first["request_count"]
        first.update(has_next_page=False, partial_reason="Continuation failed")
        path.write_text(json.dumps(manifest))
        page = json.loads((folder / "responses" / "0002.json").read_text())
        url = next(link["url"] for link in page["link"] if link["relation"] == "next")
        history = folder / "requests.json"
        events = json.loads(history.read_text())
        events.insert(2, {**events[1], "status": 500, "url": url})
        history.write_text(json.dumps(events))
        view = self.post("/open-export", export_id=folder.name)
        self.assertIn("Continuation failed", view.text, view.text[:750])
        self.assertIn("Synthetic operative planning note", view.text)

    def test_reject_invalid_files(self):
        folder = self.save()

        def reject(identifier):
            page = self.post("/open-export", export_id=identifier)
            self.assertIn("Could not open this export", page.text, page.text[:750])
            self.assertNotIn("Raw Patient.read response", page.text)
        reject("../" + folder.name)
        bundle = folder / "responses" / "0002.json"
        original = bundle.read_text()
        data = json.loads(original)
        data["entry"][0]["resource"]["subject"] = {"reference": "Patient/different"}
        bundle.write_text(json.dumps(data))
        reject(folder.name)
        bundle.write_text(original)
        first = folder / "responses" / "0001.json"
        patient = json.loads(first.read_text())
        first.write_text(json.dumps({**patient, "id": "different"}))
        reject(folder.name)
        first.write_text(json.dumps(patient))
        other = first.rename(folder / "other.json")
        reject(folder.name)
        first.symlink_to(other)
        reject(folder.name)
