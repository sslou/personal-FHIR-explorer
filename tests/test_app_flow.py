from __future__ import annotations

import asyncio
from dataclasses import replace
from html import unescape
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import parse_qs, urlsplit
import time

import httpx
from fastapi.testclient import TestClient

from app.config import SANDBOX_BASE_URL
from app.fhir_client import HttpGateway
from app.main import COOKIE_NAME, create_app
from app.mock_data import MockGateway, SYNTHETIC_PATIENT_ID, SYNTHETIC_TOKEN
from app.sandbox_patients import DEFAULT_SANDBOX_TEST_PATIENT_ID
from app.session_store import SessionStore
from app.smart_auth import LAB_CATEGORY, pkce_challenge
from tests.helpers import hidden_inputs, mock_config


def complete_mock_login(client, csrf):
    started = client.post("/connect", data={"csrf": csrf}, follow_redirects=False)
    authorization = client.get(started.headers["location"])
    approved = client.post("/mock/authorize/approve", data=hidden_inputs(authorization.text), follow_redirects=False)
    return client.get(approved.headers["location"], follow_redirects=True)


class SyntheticAppFlowTests(unittest.TestCase):
    def setUp(self):
        self.store = SessionStore()
        self.app = create_app(mock_config(), store=self.store)
        self.client = TestClient(self.app, base_url="http://localhost:8765")

    def tearDown(self):
        self.client.close()

    def test_mock_oauth_and_fhir_reads_are_visible_but_credentials_stay_hidden(self):
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn('value="mock" aria-pressed="true">Offline Simulation', home.text)
        self.assertIn('value="sandbox" aria-pressed="false" disabled>Epic Sandbox', home.text)
        unavailable = self.client.post("/mode", data={"mode": "sandbox", "csrf": hidden_inputs(home.text)["csrf"]})
        self.assertIn("Epic Sandbox needs configuration", unavailable.text)
        self.assertEqual(home.headers["cache-control"], "no-store")
        self.assertEqual(home.headers["referrer-policy"], "same-origin")
        cookie = home.cookies.get(COOKIE_NAME)
        self.assertIsNotNone(cookie)
        cookie_header = home.headers["set-cookie"].lower()
        self.assertIn("httponly", cookie_header)
        self.assertIn("samesite=lax", cookie_header)
        csrf = hidden_inputs(home.text)["csrf"]

        start = self.client.post("/connect", data={"csrf": csrf}, follow_redirects=False)
        self.assertEqual(start.status_code, 303)
        authorization_url = start.headers["location"]
        query = parse_qs(urlsplit(authorization_url).query)
        self.assertIn("state", query)
        self.assertIn("code_challenge", query)
        state = query["state"][0]

        authorization = self.client.get(authorization_url)
        self.assertEqual(authorization.status_code, 200)
        self.assertIn("SYNTHETIC AUTHORIZATION SERVER", authorization.text)
        self.assertNotIn(state, authorization.text)
        self.assertNotIn(SYNTHETIC_TOKEN, authorization.text)

        approve_form = hidden_inputs(authorization.text)
        self.assertNotIn("state", approve_form)
        approved = self.client.post("/mock/authorize/approve", data=approve_form, follow_redirects=False)
        self.assertEqual(approved.status_code, 303)
        callback_url = approved.headers["location"]
        callback_query = parse_qs(urlsplit(callback_url).query)
        self.assertEqual(callback_query["state"], [state])
        self.assertTrue(callback_query["code"])

        returned = self.client.get(callback_url, follow_redirects=True)
        self.assertEqual(returned.status_code, 200)
        self.assertEqual(urlsplit(str(returned.url)).path, "/")
        self.assertNotIn("code=", str(returned.url))
        self.assertNotIn("state=", str(returned.url))
        self.assertIn(SYNTHETIC_PATIENT_ID, returned.text)
        self.assertIn("Patient.read", returned.text)
        self.assertIn("Observation", returned.text)
        self.assertIn("authorization_endpoint", returned.text)
        self.assertIn("code_challenge_method", returned.text)
        self.assertIn("Safe response metadata", returned.text)
        self.assertIn("Raw Patient.read response", returned.text)
        self.assertIn("patient/Observation.s", returned.text)
        self.assertIn("confirm this is the intended patient for the Observation search", returned.text)
        self.assertIn("cannot tell whether you selected the account you intended", returned.text)
        self.assertIn("code_verifier", returned.text)
        self.assertIn("[REDACTED]", returned.text)
        self.assertNotIn(SYNTHETIC_TOKEN, returned.text)
        self.assertNotRegex(returned.text, r"synthetic-authorization-code")
        self.assertIn("Patient/" + SYNTHETIC_PATIENT_ID, returned.text)

        session = self.store.get(cookie)
        self.assertIsNotNone(session)
        self.assertIsNone(session.pending)
        self.assertFalse(session.patient_confirmed)
        self.assertEqual(len(session.queries), 0)

        # The user reviews Patient.read and confirms before the first Observation search.
        lab_search = self.client.post("/query", data={"csrf": csrf, "preset": "labs",
                                                       "count": "50", "confirm_patient": "yes"},
                                      follow_redirects=True)
        self.assertEqual(lab_search.status_code, 200)
        self.assertIn("718-7", lab_search.text)
        self.assertIn("Preserved in raw JSON", lab_search.text)
        self.assertIn("application/fhir+json", lab_search.text)
        self.assertTrue(session.patient_confirmed)
        self.assertEqual(len(session.queries), 1)

        # The same state cannot redeem another code after the one-time callback.
        replay = self.client.get(callback_url, follow_redirects=True)
        self.assertEqual(replay.status_code, 200)
        self.assertNotIn(SYNTHETIC_TOKEN, replay.text)
        self.assertIsNone(session.pending)
        self.assertEqual(len(session.queries), 1)

    def test_invalid_state_is_rejected_without_token_exchange(self):
        home = self.client.get("/")
        csrf = hidden_inputs(home.text)["csrf"]
        self.client.post("/connect", data={"csrf": csrf}, follow_redirects=False)
        callback = self.client.get("/oauth/callback?code=not-a-real-code&state=wrong", follow_redirects=True)
        self.assertEqual(callback.status_code, 200)
        session = self.store.get(home.cookies[COOKIE_NAME])
        self.assertIsNone(session.last_token_request)
        self.assertIsNotNone(session.pending)
        self.assertIn("pending authorization was preserved", " ".join(event["detail"] for event in session.events))

    def test_query_form_binds_patient_and_url_encodes_loinc_and_date_range(self):
        home = self.client.get("/")
        csrf = hidden_inputs(home.text)["csrf"]
        complete_mock_login(self.client, csrf)

        result = self.client.post("/query", data={
            "csrf": csrf, "preset": "lab-hgb", "code": "http://loinc.org|718-7",
            "date_from": "2024-01-01", "date_to": "2024-12-31", "count": "20",
            "confirm_patient": "yes",
            "patient": "attacker-patient",
        }, follow_redirects=True)
        self.assertEqual(result.status_code, 200)
        self.assertIn("patient=synthetic-patient-001", result.text)
        self.assertNotIn("patient=attacker-patient", result.text)
        session = self.store.get(home.cookies[COOKIE_NAME])
        url = session.queries[-1].request_url
        self.assertIn("patient=synthetic-patient-001", url)
        self.assertNotIn("attacker-patient", url)
        self.assertIn("%7C", url)
        self.assertIn("date=ge2024-01-01", url)
        self.assertIn("date=le2024-12-31", url)

    def test_cross_origin_post_and_non_loopback_host_are_rejected(self):
        home = self.client.get("/")
        csrf = hidden_inputs(home.text)["csrf"]
        blocked = self.client.post("/discover", data={"csrf": csrf},
                                  headers={"origin": "https://evil.example"})
        self.assertEqual(blocked.status_code, 403)
        remote = TestClient(self.app, base_url="http://evil.example:8765")
        try:
            response = remote.get("/")
            self.assertEqual(response.status_code, 400)
        finally:
            remote.close()

    def test_https_loopback_synthetic_login_uses_secure_cookie_and_configured_origin(self):
        default = mock_config()
        origin = "https://127.0.0.1:8765"
        config = replace(default, mock=replace(default.mock, redirect_uri=f"{origin}/oauth/callback"))
        app = create_app(config, store=self.store)
        with TestClient(app, base_url=origin) as client:
            home = client.get("/")
            self.assertIn("; Secure", home.headers["set-cookie"])
            csrf = hidden_inputs(home.text)["csrf"]
            discover = client.post("/discover", data={"csrf": csrf}, headers={"Origin": origin})
            self.assertIn(f"{origin}/mock/authorize", discover.text)
            blocked = client.post("/discover", data={"csrf": csrf},
                                  headers={"Origin": "https://localhost:8765"})
            self.assertEqual(blocked.status_code, 403)
            login = complete_mock_login(client, csrf)
            self.assertEqual(urlsplit(str(login.url)).netloc, "127.0.0.1:8765")
            self.assertIn("Patient.read matched token context", login.text)
            alternate = client.get("/", headers={"Host": "localhost:8765"}, follow_redirects=False)
            self.assertEqual(alternate.headers["location"], f"{origin}/")
        with TestClient(app, base_url="http://127.0.0.1:8765") as insecure:
            self.assertEqual(insecure.get("/").status_code, 400)

    def test_mock_token_exchange_requires_the_original_pkce_verifier_and_one_time_code(self):
        async def exercise():
            gateway = self.app.state.gateway
            csrf = hidden_inputs(self.client.get("/").text)["csrf"]
            start = self.client.post("/connect", data={"csrf": csrf}, follow_redirects=False)
            authorization = self.client.get(start.headers["location"])
            approved = self.client.post("/mock/authorize/approve", data=hidden_inputs(authorization.text),
                                        follow_redirects=False)
            session = self.store.get(self.client.cookies[COOKIE_NAME])
            pending = session.pending
            code = parse_qs(urlsplit(approved.headers["location"]).query)["code"][0]
            form = {"grant_type": "authorization_code", "client_id": "synthetic-public-client",
                    "redirect_uri": pending.redirect_uri, "code": code,
                    "code_verifier": "incorrect-verifier"}
            status, *_ = await gateway.exchange_code(pending.token_endpoint, form)
            self.assertEqual(status, 400)

            valid_callback = gateway.approve(pending, "synthetic-public-client")
            form["code"] = parse_qs(urlsplit(valid_callback).query)["code"][0]
            form["code_verifier"] = pending.verifier
            status, *_ = await gateway.exchange_code(pending.token_endpoint, form)
            self.assertEqual(status, 200)
            status, *_ = await gateway.exchange_code(pending.token_endpoint, form)
            self.assertEqual(status, 400)

        asyncio.run(exercise())

    def test_mismatched_patient_read_is_withheld(self):
        class MismatchedPatientGateway(MockGateway):
            async def get(self, url, access_token, base_url, **kwargs):
                status, body, headers, size, elapsed = await super().get(url, access_token, base_url, **kwargs)
                if body.get("resourceType") == "Patient":
                    body["id"] = "a-different-patient"
                return status, body, headers, size, elapsed

        app = create_app(mock_config(), gateway=MismatchedPatientGateway(), store=self.store)
        with TestClient(app, base_url="http://localhost:8765") as client:
            csrf = hidden_inputs(client.get("/").text)["csrf"]
            response = complete_mock_login(client, csrf)
            self.assertIn("Patient context could not be confirmed", response.text)
            self.assertNotIn("a-different-patient", response.text)
            session = self.store.get(client.cookies[COOKIE_NAME])
            self.assertIsNone(session.patient_response)

    def test_disconnect_waits_for_pending_search_and_clears_its_response(self):
        async def exercise():
            started = asyncio.Event()
            release = asyncio.Event()

            class DelayedGateway(MockGateway):
                async def get(self, url, access_token, base_url, **kwargs):
                    if "/Observation?" in url:
                        started.set()
                        await release.wait()
                    return await super().get(url, access_token, base_url, **kwargs)

            app = create_app(mock_config(), gateway=DelayedGateway(), store=self.store)
            session = self.store.create()
            session.patient_id = SYNTHETIC_PATIENT_ID
            session.patient = {"resourceType": "Patient", "id": SYNTHETIC_PATIENT_ID}
            session.patient_confirmed = True
            session.access_token = SYNTHETIC_TOKEN
            session.granted_scope = "patient/Observation.s"
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://localhost:8765",
                                         cookies={COOKIE_NAME: session.session_id}) as client:
                query = asyncio.create_task(client.post("/query", data={"csrf": session.csrf_token, "preset": "labs"}))
                try:
                    await asyncio.wait_for(started.wait(), timeout=1)
                    disconnect = asyncio.create_task(client.post("/disconnect", data={"csrf": session.csrf_token}))
                    await asyncio.sleep(0)
                    self.assertFalse(disconnect.done())
                finally:
                    release.set()
                await asyncio.wait_for(asyncio.gather(query, disconnect), timeout=1)
                self.assertIsNone(session.access_token)
                self.assertIsNone(session.patient_id)
                self.assertEqual(session.request_history, [])
                self.assertEqual(session.queries, [])

        asyncio.run(exercise())


    def test_expired_callback_state_is_consumed_without_exchange(self):
        home = self.client.get("/")
        csrf = hidden_inputs(home.text)["csrf"]
        started = self.client.post("/connect", data={"csrf": csrf}, follow_redirects=False)
        state = parse_qs(urlsplit(started.headers["location"]).query)["state"][0]
        session = self.store.get(home.cookies[COOKIE_NAME])
        session.pending.created_at = time.time() - 601
        response = self.client.get(f"/oauth/callback?code=synthetic&state={state}", follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(session.last_token_request)
        self.assertIsNone(session.pending)

    def test_missing_scope_uses_requested_scope_but_explicit_denial_stops_patient_read(self):
        class ScopeGateway(MockGateway):
            async def exchange_code(self, token_endpoint, form):
                status, body, headers = await super().exchange_code(token_endpoint, form)
                if scope is None:
                    del body["scope"]
                else:
                    body["scope"] = scope
                return status, body, headers

        for scope in (None, "", "patient/Patient.s patient/Observation.s"):
            app = create_app(mock_config(), gateway=ScopeGateway())
            with self.subTest(scope=scope), TestClient(app, base_url="http://localhost:8765") as client:
                home = client.get("/")
                result = complete_mock_login(client, hidden_inputs(home.text)["csrf"])
                session = app.state.sessions.get(home.cookies[COOKIE_NAME])
                if scope is None:
                    self.assertEqual(session.granted_scope, session.requested_scope)
                    self.assertEqual(session.enabled_api_variants, ["obs_labs"])
                    self.assertIn("Patient.read matched token context", result.text)
                else:
                    self.assertIn("Patient read permission was not granted", result.text)
                    self.assertIsNone(session.access_token)
                    self.assertEqual(session.request_history, [])

    def test_missing_patient_context_stops_before_patient_read(self):
        class NoPatientGateway(MockGateway):
            async def exchange_code(self, token_endpoint, form):
                return 200, {"access_token": "synthetic-token", "token_type": "Bearer",
                             "expires_in": 3600, "scope": "patient/Patient.rs"}, {"content-type": "application/json"}

        self.client.close()
        self.store = SessionStore()
        self.app = create_app(mock_config(), gateway=NoPatientGateway(), store=self.store)
        self.client = TestClient(self.app, base_url="http://localhost:8765")
        home = self.client.get("/")
        csrf = hidden_inputs(home.text)["csrf"]
        result = complete_mock_login(self.client, csrf)
        session = self.store.get(home.cookies[COOKIE_NAME])
        self.assertIn("patient context", result.text.lower())
        self.assertIsNone(session.patient_id)
        self.assertIsNone(session.access_token)
        self.assertIsNone(session.patient_response)
        self.assertEqual(session.request_history, [])

    def test_already_expired_token_is_not_used_for_patient_read(self):
        class ExpiredGateway(MockGateway):
            async def exchange_code(self, token_endpoint, form):
                return 200, {"access_token": "synthetic-token", "token_type": "Bearer",
                             "expires_in": 0, "scope": "patient/Patient.rs",
                             "patient": SYNTHETIC_PATIENT_ID}, {"content-type": "application/json"}

        self.client.close()
        self.store = SessionStore()
        self.app = create_app(mock_config(), gateway=ExpiredGateway(), store=self.store)
        self.client = TestClient(self.app, base_url="http://localhost:8765")
        home = self.client.get("/")
        csrf = hidden_inputs(home.text)["csrf"]
        result = complete_mock_login(self.client, csrf)
        session = self.store.get(home.cookies[COOKIE_NAME])
        self.assertIn("already expired", result.text.lower())
        self.assertIsNone(session.access_token)
        self.assertIsNone(session.patient_response)
        self.assertEqual(session.request_history, [])


class SandboxAppFlowTests(unittest.TestCase):
    def test_sandbox_checklist_matches_personal_registration(self) -> None:
        config = mock_config()
        sandbox = replace(config.sandbox, client_id="fixture-sandbox-client")
        app = create_app(replace(config, mode="sandbox", sandbox=sandbox))
        with TestClient(app, base_url="http://localhost:8765") as client:
            page = client.get("/").text
        readme = Path(__file__).resolve().parents[1] / "README.md"
        checklist = readme.read_text(encoding="utf-8").split("### Selected R4 APIs\n", 1)[1].split("\n#", 1)[0]
        registered = re.findall(r"^\d+\. (.+ \(R4\))$", checklist, re.MULTILINE)
        selected = re.findall(r'checked data-api-default><span><code>([^<]+)</code>', page)
        self.assertEqual(len(registered), 48)
        self.assertCountEqual([*selected, "Patient.Read (Demographics) (R4)"], registered)

    def test_switching_modes_rotates_sessions_and_keeps_offline_requests_local(self):
        auth = "https://fhir.epic.com/interconnect-fhir-oauth/oauth2"
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            self.assertEqual(str(request.url), f"{SANDBOX_BASE_URL}/.well-known/smart-configuration")
            return httpx.Response(200, json={
                "authorization_endpoint": f"{auth}/authorize", "token_endpoint": f"{auth}/token",
            })

        default = mock_config()
        store = SessionStore()
        gateway = HttpGateway(transport=httpx.MockTransport(handler))
        origin = "https://127.0.0.1:8765"
        with TemporaryDirectory() as directory:
            certfile, keyfile = Path(directory) / "cert.pem", Path(directory) / "key.pem"
            certfile.touch()
            keyfile.touch()
            config = replace(default, mode="sandbox", tls_certfile=certfile, tls_keyfile=keyfile,
                             sandbox=replace(default.sandbox, client_id="fixture-sandbox-client",
                                             redirect_uri=f"{origin}/oauth/callback"))
            app = create_app(config, gateway=gateway, store=store)
            with TestClient(app, base_url=origin) as client:
                home = client.get("/")
                self.assertIn('value="sandbox" aria-pressed="true">Epic Sandbox', home.text)
                self.assertEqual(calls, [])
                sandbox_cookie = client.cookies[COOKIE_NAME]
                sandbox_csrf = hidden_inputs(home.text)["csrf"]
                client.post("/connect", data={"csrf": sandbox_csrf,
                                              "sandbox_test_patient_id": DEFAULT_SANDBOX_TEST_PATIENT_ID})
                sandbox_state = store.get(sandbox_cookie).pending.state
                blocked = client.post("/mode", data={"mode": "mock", "csrf": "incorrect"})
                self.assertEqual(blocked.status_code, 403)
                blocked = client.post("/mode", data={"mode": "unknown", "csrf": sandbox_csrf})
                self.assertEqual(blocked.status_code, 400)
                switched = client.post("/mode", data={"mode": "mock", "csrf": sandbox_csrf},
                                       follow_redirects=False)
                self.assertEqual(switched.status_code, 303)
                self.assertIn("; Secure", switched.headers["set-cookie"])
                self.assertIsNone(store.get(sandbox_cookie))
                offline = client.get(switched.headers["location"])
                self.assertIn('value="mock" aria-pressed="true">Offline Simulation', offline.text)
                self.assertIn(f"{origin}/oauth/callback", offline.text)
                offline_cookie = client.cookies[COOKIE_NAME]
                offline_csrf = hidden_inputs(offline.text)["csrf"]

                stale_callback = client.get("/oauth/callback", params={"state": sandbox_state, "code": "old"})
                self.assertIn("Authorization callback state was invalid or expired", stale_callback.text)
                login = complete_mock_login(client, offline_csrf)
                self.assertIn("Patient.read matched token context", login.text)
                result = client.post("/query", data={"csrf": offline_csrf, "confirm_patient": "yes"})
                self.assertIn("synthetic-observation-001", result.text)
                self.assertEqual(len(calls), 1)

                sandbox = client.post("/mode", data={"mode": "sandbox", "csrf": offline_csrf})
                self.assertIn('value="sandbox" aria-pressed="true">Epic Sandbox', sandbox.text)
                self.assertNotIn("synthetic-observation-001", sandbox.text)
                self.assertIsNone(store.get(offline_cookie))
                reopened = store.get(client.cookies[COOKIE_NAME])
                self.assertIsNone(reopened.access_token)
                self.assertEqual(reopened.queries, [])
                self.assertEqual(len(calls), 1)

    def test_mocked_sandbox_authorization_patient_read_and_filtered_lab_search(self):
        base = SANDBOX_BASE_URL
        auth = "https://fhir.epic.com/interconnect-fhir-oauth/oauth2"
        patient_id = DEFAULT_SANDBOX_TEST_PATIENT_ID
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            url = str(request.url)
            if url == f"{base}/.well-known/smart-configuration":
                return httpx.Response(200, json={
                    "authorization_endpoint": f"{auth}/authorize", "token_endpoint": f"{auth}/token",
                })
            if url == f"{auth}/token":
                return httpx.Response(200, json={
                    "access_token": SYNTHETIC_TOKEN, "token_type": "Bearer", "patient": patient_id,
                    "expires_in": 600,
                    "scope": f"patient/Patient.r patient/Observation.s?category={LAB_CATEGORY}",
                })
            if request.url.path.endswith("/Observation"):
                self.assertEqual(str(request.url).split("?")[0], f"{base}/Observation")
                self.assertEqual(parse_qs(urlsplit(url).query), {
                    "patient": [patient_id], "category": [LAB_CATEGORY], "_count": ["5"],
                })
                return httpx.Response(200, json={
                    "resourceType": "Bundle", "type": "searchset", "total": 1,
                    "entry": [{"resource": {
                        "resourceType": "Observation", "id": "fixture-lab", "status": "final",
                        "subject": {"reference": f"Patient/{patient_id}"},
                        "code": {"text": "Synthetic lab result"},
                    }}],
                })
            self.assertEqual(url, f"{base}/Patient/{patient_id}")
            return httpx.Response(200, json={"resourceType": "Patient", "id": patient_id})

        default = mock_config()
        config = replace(default, mode="sandbox",
                         sandbox=replace(default.sandbox, client_id="synthetic-test-client"))
        gateway = HttpGateway(transport=httpx.MockTransport(handler))
        with TestClient(create_app(config, gateway=gateway), base_url="http://localhost:8765") as client:
            csrf = hidden_inputs(client.get("/").text)["csrf"]
            discovered = client.post("/discover", data={"csrf": csrf})
            self.assertIn("SMART metadata validated. Select Connect to Epic sandbox", discovered.text)
            self.assertEqual([item.method for item in calls], ["GET"])
            calls.clear()

            begin = client.post("/connect", data={
                "csrf": csrf, "sandbox_test_patient_id": patient_id,
                "api_selection": "custom", "api_obs_labs": "yes",
            }, follow_redirects=False)
            self.assertEqual(begin.status_code, 200)
            self.assertIn("form-action 'self'", begin.headers["content-security-policy"])
            self.assertNotIn("location", begin.headers)
            self.assertIn('src="/static/app.js" defer', begin.text)
            link = re.search(r'id="epic-authorization-link" href="([^"]+)"', begin.text)
            self.assertIsNotNone(link)
            authorize = urlsplit(unescape(link[1]))
            self.assertEqual(authorize._replace(query="").geturl(), f"{auth}/authorize")
            params = parse_qs(authorize.query)
            done = client.get("/oauth/callback", params={
                "code": "synthetic-test-code", "state": params["state"][0],
            })
            self.assertIn("Patient.read matched token context", done.text)
            self.assertNotIn(SYNTHETIC_TOKEN, done.text)
            self.assertEqual([item.method for item in calls], ["GET", "POST", "GET"])
            token_form = parse_qs(calls[1].content.decode())
            self.assertEqual(token_form["code"], ["synthetic-test-code"])
            self.assertEqual(pkce_challenge(token_form["code_verifier"][0]), params["code_challenge"][0])
            self.assertEqual(calls[2].headers["authorization"], f"Bearer {SYNTHETIC_TOKEN}")
            self.assertIn('value="labs" data-code="false"', done.text)
            self.assertIn('value="lab-hgb" disabled', done.text)

            results = client.post("/query", data={
                "csrf": csrf, "confirm_patient": "yes", "preset": "labs", "count": "5",
            })
            self.assertEqual(len(calls), 4)
            self.assertEqual(calls[3].headers["authorization"], f"Bearer {SYNTHETIC_TOKEN}")
            self.assertIn("Collected patient overview", results.text)
            self.assertIn("Synthetic lab result", results.text)
            self.assertIn("1 unique resource(s)", results.text)
            self.assertNotIn(SYNTHETIC_TOKEN, results.text)

    def test_discovery_http_200_with_html_reports_unusable_metadata(self):
        default = mock_config()
        config = replace(default, mode="sandbox",
                         sandbox=replace(default.sandbox, client_id="synthetic-test-client"))
        gateway = HttpGateway(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, text="<html>Sign-in required</html>",
                                           headers={"content-type": "text/html"}),
        ))
        with TestClient(create_app(config, gateway=gateway), base_url="http://localhost:8765") as client:
            csrf = hidden_inputs(client.get("/").text)["csrf"]
            page = client.post("/discover", data={"csrf": csrf})
            self.assertIn("GET SMART discovery returned HTTP 200", page.text)
            self.assertIn("No usable SMART authorization configuration", page.text)
            self.assertIn("The server did not return a JSON metadata object.", page.text)
            self.assertNotIn("SMART metadata validated", page.text)


if __name__ == "__main__":
    unittest.main()
