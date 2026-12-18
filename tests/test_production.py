"""Exercise the production routes with temporary settings and an in-memory HTTP transport."""

from dataclasses import replace
from html import unescape
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi.testclient import TestClient

from app.config import PRODUCTION_BASE_URL, PRODUCTION_REDIRECT_URI, load_production_config
from app.fhir_client import HttpGateway
from app.main import COOKIE_NAME, create_app
from app.presets import DEFAULT_SANDBOX_API_OPTIONS, resources_for_api_options
from app.smart_auth import pkce_challenge
from tests.helpers import hidden_inputs, mock_config


class ProductionTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=root))
        self.exports = root / "exports"
        self.enterContext(patch("app.export.private_data_root", return_value=self.exports))
        self.path = root / ".config" / ".env.washu-fhir"
        self.path.parent.mkdir()
        cert, key = root / "cert.pem", root / "key.pem"
        cert.touch()
        key.touch()
        default = mock_config()
        self.config = replace(default, mode="sandbox", tls_certfile=cert, tls_keyfile=key,
                              sandbox=replace(default.sandbox, client_id="sandbox-fixture",
                                              redirect_uri=PRODUCTION_REDIRECT_URI))
        self.settings = (f"APP_ENV=production\nFHIR_BASE_URL={PRODUCTION_BASE_URL}\n"
                         f"OAUTH_REDIRECT_URI={PRODUCTION_REDIRECT_URI}\nOAUTH_CLIENT_TYPE=public\n"
                         "EPIC_CLIENT_ID=production-fixture\n")
        self.issuer = PRODUCTION_BASE_URL.removesuffix("/api/FHIR/R4") + "/oauth2"
        self.metadata = {"issuer": self.issuer, "code_challenge_methods_supported": ["S256"],
                         "authorization_endpoint": self.issuer + "/authorize", "token_endpoint": self.issuer + "/token"}
        self.calls: list[httpx.Request] = []
        self.patient = "fixture-patient"
        self.enterContext(patch.object(HttpGateway, "_client",
                                       side_effect=lambda: httpx.AsyncClient(transport=httpx.MockTransport(self.respond))))
        self.app = create_app(self.config)
        self.client = self.enterContext(TestClient(self.app, base_url=self.config.local_origin))
        self.csrf = hidden_inputs(self.client.get("/").text)["csrf"]

    def respond(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        url = str(request.url)
        if url == PRODUCTION_BASE_URL + "/.well-known/smart-configuration":
            return httpx.Response(200, json=self.metadata)
        if url == self.issuer + "/token":
            return httpx.Response(200, json={"token_type": "Bearer", "access_token": "fixture-access",
                                             "patient": "fixture-patient", "expires_in": 600,
                                             "scope": "patient/Patient.r patient/Observation.s"})
        self.assertEqual(request.headers["Authorization"], "Bearer fixture-access")
        if url == PRODUCTION_BASE_URL + "/Patient/fixture-patient":
            return httpx.Response(200, json={"resourceType": "Patient", "id": self.patient})
        self.assertEqual(url.split("?")[0], PRODUCTION_BASE_URL + "/Observation")
        self.assertEqual(request.url.params["patient"], self.patient)
        self.assertEqual(request.url.params["category"], "laboratory")
        return httpx.Response(200, json={"resourceType": "Bundle", "total": 1, "entry": [{"resource": {
            "resourceType": "Observation", "id": "fixture-lab", "subject": {"reference": "Patient/" + self.patient}
        }}]})

    def post(self, route: str, **fields: str) -> httpx.Response:
        return self.client.post(route, data={"csrf": self.csrf, **fields})

    def select_production(self) -> None:
        self.path.write_text(self.settings)
        old_cookie = self.client.cookies[COOKIE_NAME]
        page = self.post("/mode", mode="production")
        self.assertIn("Production Server · Real patient records", page.text)
        self.assertIn("Connect to MyChart", page.text)
        self.assertNotIn("sandbox_test_patient_id", page.text)
        self.assertNotIn("api_appointments", page.text)
        self.assertEqual(page.text.count('class="api-choice"'), 47)
        self.assertIn("Select all 48 registered APIs", page.text)
        self.assertEqual(page.text.count("checked data-api-default"), 1)
        self.assertIn('name="api_obs_labs" value="yes" checked', page.text)
        self.assertIsNone(self.app.state.sessions.get(old_cookie))
        self.assertEqual(page.headers["cache-control"], "no-store")
        self.csrf = hidden_inputs(page.text)["csrf"]

    def authorize(self) -> httpx.Response:
        page = self.post("/connect", accept_production_terms="yes")
        link = re.search('id="epic-authorization-link" href="([^"]+)"', page.text)
        self.assertIsNotNone(link)
        params = parse_qs(urlsplit(unescape(link[1])).query)
        self.assertEqual(params["aud"], [PRODUCTION_BASE_URL])
        self.assertEqual(params["client_id"], ["production-fixture"])
        self.assertEqual(params["redirect_uri"], [PRODUCTION_REDIRECT_URI])
        self.assertEqual(params["scope"], ["launch/patient patient/Patient.r patient/Observation.s"])
        callback = self.client.get("/oauth/callback", params={"state": params["state"][0], "code": "fixture-code"})
        form = parse_qs(self.calls[-2].content.decode())
        self.assertEqual(pkce_challenge(form["code_verifier"][0]), params["code_challenge"][0])
        self.assertNotIn("fixture-access", callback.text)
        return callback

    def test_production_requires_terms_before_authorization(self) -> None:
        self.assertNotIn("accept_production_terms", self.client.get("/").text)
        self.select_production()
        page = self.client.get("/").text
        terms = Path(__file__).resolve().parents[1] / "TERMS.md"
        self.assertIn(terms.read_text(encoding="utf-8"), unescape(page))
        self.assertIn('name="accept_production_terms" value="yes" required>', page)
        self.assertIn("I agree to the Terms of Use and Privacy Policy", page)
        self.assertIn("access real patient records on the production server", page)
        for fields in ({}, {"confirm_production": "yes"}, {"accept_production_terms": "no"}):
            with self.subTest(fields=fields):
                response = self.post("/connect", **fields)
                self.assertIn("Agree to the Terms of Use and Privacy Policy", response.text)
                self.assertNotIn("epic-authorization-link", response.text)
                self.assertEqual(self.calls, [])

    def test_explicit_selection_and_isolated_settings(self) -> None:
        self.assertIn("Missing production settings", self.post("/mode", mode="production").text)
        for old, new in ((PRODUCTION_BASE_URL, "https://wrong.invalid"), ("production-fixture", "sandbox-fixture"),
                         (PRODUCTION_REDIRECT_URI, "http://localhost:8765/oauth/callback"), ("public", "confidential")):
            self.path.write_text(self.settings.replace(old, new))
            with self.subTest(value=new), self.assertRaises(ValueError):
                load_production_config(self.config)
        with patch.dict(os.environ, {"EPIC_CLIENT_ID": "ignored", "APP_ENV": "mock"}):
            self.select_production()
            self.assertEqual(self.calls, [])
            self.post("/connect")
            self.post("/connect", accept_production_terms="yes", api_appointments="yes")
            self.assertEqual(self.calls, [])
            self.assertIn("Patient.read matched", self.authorize().text)

    def test_full_registration_requests_only_registered_patient_scopes(self) -> None:
        self.select_production()
        fields = {f"api_{key}": "yes" for key in DEFAULT_SANDBOX_API_OPTIONS}
        page = self.post("/connect", accept_production_terms="yes", api_selection="custom", **fields)
        link = re.search('id="epic-authorization-link" href="([^"]+)"', page.text)
        self.assertIsNotNone(link)
        scopes = parse_qs(urlsplit(unescape(link[1])).query)["scope"][0].split()
        resources = resources_for_api_options(DEFAULT_SANDBOX_API_OPTIONS)
        self.assertEqual(len(resources), 19)
        expected = ["launch/patient", "patient/Patient.r", "patient/Binary.r"]
        expected.extend(f"patient/{name}.s" for name in resources if name not in {"Patient", "Binary"})
        self.assertCountEqual(scopes, expected)

    def test_wrong_endpoint_and_patient_are_rejected(self) -> None:
        self.select_production()
        self.metadata["token_endpoint"] = self.issuer + "/other"
        self.assertIn("could not be validated", self.post("/connect", accept_production_terms="yes").text)
        self.metadata["token_endpoint"] = self.issuer + "/token"
        self.patient = "wrong-patient"
        self.assertIn("Patient context could not be confirmed", self.authorize().text)
        self.assertIsNone(self.app.state.sessions.get(self.client.cookies[COOKIE_NAME]).access_token)

    def test_patient_confirmation_export_and_switch(self) -> None:
        self.select_production()
        self.authorize()
        self.assertIn("Review the Patient.read", self.post("/query", preset="all-authorized").text)
        page = self.post("/query", confirm_patient="yes", preset="all-authorized")
        self.assertIn("fixture-lab", page.text)
        self.assertIn("Confirm saving real", self.post("/export").text)
        self.assertFalse(self.exports.exists())
        self.assertIn("Export saved", self.post("/export", confirm_export="yes").text)
        manifest, = (self.exports / "production").rglob("manifest.json")
        self.assertEqual(json.loads(manifest.read_text())["response_page_count"], 2)
        for file in manifest.parent.rglob("*.json"):
            self.assertNotIn("fixture-access", file.read_text())
            if os.name == "posix":
                self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        cookie = self.client.cookies[COOKIE_NAME]
        switched = self.post("/mode", mode="sandbox")
        self.assertIsNone(self.app.state.sessions.get(cookie))
        self.assertNotIn("fixture-lab", switched.text)
        self.assertNotIn(manifest.parent.name, switched.text)
        self.assertEqual(self.post("/export", confirm_export="yes").status_code, 403)

    def test_saved_production_chart_works_offline(self) -> None:
        self.select_production()
        self.authorize()
        self.post("/query", confirm_patient="yes", preset="all-authorized")
        self.post("/export", confirm_export="yes")
        manifest, = (self.exports / "production").rglob("manifest.json")
        self.post("/disconnect")
        self.calls.clear()
        picker = self.post("/mode", mode="saved")
        self.csrf = hidden_inputs(picker.text)["csrf"]
        self.assertNotIn(self.patient, picker.text)
        page = self.post("/open-export", export_id=manifest.parent.name)
        self.assertIn("Saved export · Production", page.text)
        self.assertIn("fixture-lab", page.text)
        self.assertNotIn("Connect to MyChart", page.text)
        self.assertEqual(self.calls, [])
