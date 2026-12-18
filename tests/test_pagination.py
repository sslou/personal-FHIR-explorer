from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from threading import Event
import unittest
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from app.config import SANDBOX_BASE_URL, ServerConfig
from app.main import COOKIE_NAME, create_app
from app.presets import ALL_AUTHORIZED_PRESET_KEY, ALL_SELECTED_PRESET_KEY, COMPARE_OBSERVATIONS_PRESET_KEY
from app.session_store import SessionStore
from app.smart_auth import LAB_CATEGORY
from tests.helpers import hidden_inputs, mock_config


PATIENT_ID = "synthetic-patient-001"


class FakeSandboxGateway:
    is_mock = False

    def __init__(self, *, next_kind="page2", status=200, empty=False,
                 subject_id=PATIENT_ID, max_records=None):
        self.next_kind = next_kind
        self.status = status
        self.empty = empty
        self.subject_id = subject_id
        self.calls: list[str] = []
        self.max_records = max_records

    async def get(self, url, access_token, base_url):
        self.calls.append(url)
        if self.status != 200:
            body = {"resourceType": "OperationOutcome", "issue": [{
                "severity": "error", "code": "invalid", "diagnostics": f"Synthetic HTTP {self.status} example"
            }]}
            return self.status, body, {"content-type": "application/fhir+json", "retry-after": "3"}, len(json.dumps(body)), 1.5
        page2 = "cursor=page2" in url
        entries = [] if self.empty else [{"resource": {
            "resourceType": "Observation", "id": "synthetic-page-2" if page2 else "synthetic-page-1",
            "status": "final", "subject": {"reference": f"Patient/{self.subject_id}"},
            "code": {"coding": [{"system": "http://loinc.org", "code": "718-7", "display": "Synthetic hemoglobin"}]},
            "valueQuantity": {"value": 14.0, "unit": "g/dL"},
        }}]
        links = []
        if not page2 and self.next_kind:
            if self.next_kind == "repeat":
                next_url = url
            elif self.next_kind == "wrong-patient":
                next_url = f"{base_url}/Observation?patient=other-patient&cursor=page2"
            else:
                next_url = f"{base_url}/Observation?patient={PATIENT_ID}&cursor=page2"
            links = [{"relation": "next", "url": next_url}]
        body = {"resourceType": "Bundle", "type": "searchset", "total": 0 if self.empty else 2,
                "link": links, "entry": entries}
        return 200, body, {"content-type": "application/fhir+json"}, len(json.dumps(body).encode()), 2.5


def sandbox_config(max_pages=20, max_records=2000):
    default = mock_config()
    return replace(default, mode="sandbox", max_pages=max_pages, max_records=max_records,
                   sandbox=ServerConfig(SANDBOX_BASE_URL, "synthetic-client-id",
                                        "http://localhost:8765/oauth/callback", "2"))


def connected_test_client(gateway, config=None):
    store = SessionStore()
    session = store.create()
    session.patient_id = PATIENT_ID
    session.patient = {"resourceType": "Patient", "id": PATIENT_ID, "name": [{"given": ["Synthetic"]}]}
    session.patient_confirmed = True
    session.access_token = "synthetic-test-token"
    session.granted_scope = "patient/*.rs"
    session.token_type = "Bearer"
    app = create_app(config or sandbox_config(), gateway=gateway, store=store)
    client = TestClient(app, base_url="http://localhost:8765")
    client.cookies.set(COOKIE_NAME, session.session_id)
    return client, store, session


class PaginationTests(unittest.TestCase):
    def test_stop_after_first_attachment_keeps_the_document_and_binary(self) -> None:
        waiting, resume = Event(), Event()

        class AttachmentGateway(FakeSandboxGateway):
            async def get(self, url: str, access_token: str, base_url: str) -> tuple:
                self.calls.append(url)
                if "/Binary/" in url:
                    waiting.set()
                    if not await asyncio.to_thread(resume.wait, 5):
                        raise TimeoutError("Attachment request did not resume")
                    body = {"resourceType": "Binary", "id": url.rsplit("/", 1)[1]}
                else:
                    doc = {"resourceType": "DocumentReference", "id": "note",
                           "subject": {"reference": f"Patient/{PATIENT_ID}"},
                           "content": [{"attachment": {"url": f"Binary/{key}"}} for key in ("a", "b")]}
                    body = {"resourceType": "Bundle", "entry": [{"resource": doc}]}
                return 200, body, {}, len(json.dumps(body)), 1.0

        gateway = AttachmentGateway()
        client, _, session = connected_test_client(gateway)
        session.selected_api_variants = ["document_references", "binary_notes"]
        with client, ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(self.query, client, session.csrf_token, ALL_AUTHORIZED_PRESET_KEY)
            try:
                self.assertTrue(waiting.wait(3))
                headers = {"X-CSRF-Token": session.csrf_token}
                data = client.get("/retrieval?chart=true", headers=headers).json()
                self.assertEqual((data["attachments"], data["links"]), (0, 2))
                self.assertEqual(data["current"], "Linked attachments")
                self.assertIn("Not loaded yet", data["chart"])
                unchanged = client.get(f'/retrieval?chart=true&since={data["requests"]}', headers=headers)
                self.assertNotIn("chart", unchanged.json())
                stop = {"csrf": session.csrf_token, "run": data["run"]}
                self.assertEqual(client.post("/retrieval/stop", data=stop).status_code, 204)
            finally:
                resume.set()
            self.assertIn("Retrieval stopped", task.result().text)
            self.assertEqual(len(gateway.calls), 2)
            self.assertEqual(session.loaded_attachments, {"Binary/a"})

    def test_live_progress_and_stop_during_paging(self) -> None:
        waiting, resume = Event(), Event()

        class DelayedGateway(FakeSandboxGateway):
            async def get(self, url: str, access_token: str, base_url: str) -> tuple:
                if "cursor=page2" in url:
                    waiting.set()
                    if not await asyncio.to_thread(resume.wait, 5):
                        raise TimeoutError("Stop did not reach the active retrieval")
                return await super().get(url, access_token, base_url)

        gateway = DelayedGateway()
        client, _, session = connected_test_client(gateway)
        session.selected_api_variants = ["obs_labs", "obs_vitals"]
        headers = {"X-CSRF-Token": session.csrf_token}
        with client, ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(self.query, client, session.csrf_token, ALL_AUTHORIZED_PRESET_KEY)
            try:
                self.assertTrue(waiting.wait(3))
                self.assertEqual(client.get("/retrieval?chart=true").status_code, 403)
                response = client.get("/retrieval", headers=headers)
                self.assertEqual(response.headers["cache-control"], "no-store")
                data = response.json()
                self.assertTrue(data["active"])
                self.assertNotIn("chart", data)
                self.assertNotIn(PATIENT_ID, response.text)
                self.assertEqual((data["groups"], data["processed"]), (2, 0))
                self.assertEqual((data["pages"], data["records"]), (1, 1))
                self.assertEqual(data["bytes"], session.response_bytes)
                chart = client.get("/retrieval?chart=true", headers=headers).json()["chart"]
                self.assertIn("record-row", chart)
                self.assertEqual(client.post("/retrieval/stop", data={"run": data["run"]}).status_code, 403)
                self.assertEqual(self.query(client, session.csrf_token).status_code, 409)
                stop = {"csrf": session.csrf_token, "run": "previous"}
                self.assertEqual(client.post("/retrieval/stop", data=stop).status_code, 409)
                stop["run"] = data["run"]
                self.assertEqual(client.post("/retrieval/stop", data=stop).status_code, 204)
                self.assertTrue(client.get("/retrieval", headers=headers).json()["stopping"])
            finally:
                resume.set()
            self.assertIn("Retrieval stopped", task.result().text)
            self.assertEqual(len(gateway.calls), 2)
            self.assertEqual(session.queries[0].unique_resource_count, 2)
            self.assertEqual(client.get("/retrieval", headers=headers).json(), {"active": False})

    def test_retrieve_all_respects_grants_paging_and_session_limits(self) -> None:
        gateway = FakeSandboxGateway()
        client, _, session = connected_test_client(gateway)
        with client:
            session.selected_api_variants = ["obs_labs", "obs_vitals", "encounters"]
            session.granted_scope = f"patient/Observation.s?category={LAB_CATEGORY}"
            page = self.query(client, session.csrf_token, ALL_AUTHORIZED_PRESET_KEY)
            self.assertIn("2 page requests", page.text)
            self.assertIn("No matching scope", page.text)
            self.assertEqual(len(gateway.calls), 2)
            self.assertEqual(session.queries[0].unique_resource_count, 2)
            session.response_bytes = 48 * 1024 * 1024
            page = self.query(client, session.csrf_token, ALL_AUTHORIZED_PRESET_KEY)
            self.assertIn("Session exceeded", page.text)
            self.assertIsNone(session.retrieval)
            self.assertEqual(len(session.queries), 1)
            session.response_count = 500
            page = self.query(client, session.csrf_token, ALL_AUTHORIZED_PRESET_KEY)
            self.assertIn("Session reached", page.text)
            self.assertEqual(len(gateway.calls), 3)

    def test_retrieve_all_stops_at_rate_limit(self) -> None:
        gateway = FakeSandboxGateway(status=429)
        client, _, session = connected_test_client(gateway)
        with client:
            session.selected_api_variants = ["obs_labs", "obs_vitals"]
            page = self.query(client, session.csrf_token, ALL_AUTHORIZED_PRESET_KEY)
            self.assertIn("Retry-After", page.text)
            self.assertIsNone(session.retrieval)
            self.assertEqual(len(gateway.calls), 1)

    def test_epic_page_sized_totals_do_not_hide_a_continuation(self):
        class PageTotalGateway(FakeSandboxGateway):
            async def get(self, url, access_token, base_url):
                status, body, headers, size, elapsed = await super().get(url, access_token, base_url)
                body["total"] = 1
                return status, body, headers, size, elapsed

        client, _, session = connected_test_client(PageTotalGateway())
        with client:
            response = self.query(client, session.csrf_token)
            query = session.queries[0]
            self.assertIn('<td>1</td><td>Conflicting</td>', response.text)
            self.assertIn(f'href="#next-{query.query_id}">More pages', response.text)
            self.assertNotIn("Reported count reached", response.text)
            response = client.post("/next-page", data={"csrf": session.csrf_token, "query_id": query.query_id})
            self.assertIn('<td>2</td><td>Conflicting</td>', response.text)
            self.assertIn("Count mismatch · no next link", response.text)
            self.assertTrue(query.incomplete_reason)

    def test_embedded_suppression_is_visible_and_excluded_from_counts(self):
        class LimitedGateway(FakeSandboxGateway):
            async def get(self, url, access_token, base_url):
                status, body, headers, size, elapsed = await super().get(url, access_token, base_url)
                body["entry"].append({"search": {"mode": "outcome"}, "resource": {
                    "resourceType": "OperationOutcome", "issue": [
                        {"code": "suppressed", "severity": "warning", "diagnostics": "Excluded <variant>"}
                    ]}})
                return status, body, headers, size, elapsed

        client, _, session = connected_test_client(LimitedGateway(next_kind=None, empty=True))
        with client:
            response = self.query(client, session.csrf_token)
            self.assertIn("None returned", response.text)
            self.assertIn("Server exclusions or errors</a>", response.text)
            self.assertIn("<li>Excluded &lt;variant&gt;</li>", response.text)
            self.assertNotIn("<variant>", response.text)
            self.assertTrue(session.queries[0].results_limited)
            self.assertEqual(session.queries[0].unique_resource_count, 0)

    def test_missing_total_and_short_result_are_distinct(self):
        client, _, session = connected_test_client(FakeSandboxGateway(next_kind=None))
        with client:
            response = self.query(client, session.csrf_token)
            self.assertIn("Fewer records than reported. No next link.", response.text)
            query = session.queries[0]
            query.pages[0].pop("total")
            query.total = None
            self.assertIn("<td>Unknown</td><td>No next link</td>", client.get("/").text)
            self.assertIsNone(query.incomplete_reason)

    def test_filtered_observation_batch_sends_only_selected_granted_categories(self):
        gateway = FakeSandboxGateway(next_kind=None)
        client, _, session = connected_test_client(gateway)
        session.mode = "sandbox"
        session.api_selection_made = True
        session.selected_api_variants = ["obs_labs", "obs_vitals", "obs_assessments"]
        categories = [LAB_CATEGORY.replace("laboratory", code)
                      for code in ("vital-signs", "survey", "social-history")]
        session.granted_scope = " ".join(f"patient/Observation.s?category={value}" for value in categories)
        with client:
            home = client.get("/")
            self.assertIn('value="vitals" data-code="false"', home.text)
            self.assertIn('value="labs" disabled', home.text)
            self.query(client, session.csrf_token, ALL_SELECTED_PRESET_KEY)
            self.query(client, session.csrf_token, "social-history")
            client.post("/query", data={"csrf": session.csrf_token, "preset": "vitals", "code": "123"})
            self.assertEqual([parse_qs(urlsplit(url).query)["category"] for url in gateway.calls],
                             [[categories[0]], [categories[1]]])

    def test_epic_filtered_labs_scope_only_sends_matching_category(self):
        gateway = FakeSandboxGateway()
        client, _, session = connected_test_client(gateway)
        session.mode = "sandbox"
        session.api_selection_made = True
        session.selected_api_variants = ["obs_labs", "obs_vitals"]
        session.granted_scope = f"patient/Patient.r patient/Observation.s?category={LAB_CATEGORY}"
        with client:
            home = client.get("/")
            self.assertIn('value="labs" data-code="false"', home.text)
            self.assertIn('value="lab-hgb" disabled', home.text)
            self.assertIn('value="vitals" disabled', home.text)
            self.assertIn("Not searched", home.text)
            self.assertIn("No matching scope", home.text)
            for preset in ("labs", "all", ALL_SELECTED_PRESET_KEY, COMPARE_OBSERVATIONS_PRESET_KEY):
                response = self.query(client, session.csrf_token, preset)
                self.assertEqual(response.status_code, 200)
            self.assertEqual(len(gateway.calls), 4)
            for url in gateway.calls:
                self.assertEqual(parse_qs(urlsplit(url).query), {
                    "patient": [PATIENT_ID], "category": [LAB_CATEGORY], "_count": ["50"],
                })
            for preset in ("vitals", "lab-hgb"):
                self.query(client, session.csrf_token, preset)
            for preset in ("labs", "all"):
                client.post("/query", data={"csrf": session.csrf_token, "preset": preset, "code": "718-7"})
            self.assertEqual(len(gateway.calls), 4)
            client.post("/next-page", data={"csrf": session.csrf_token, "query_id": session.queries[0].query_id})
            self.assertEqual(len(gateway.calls), 5)

    def test_epic_filtered_labs_cannot_follow_changed_category(self):
        class ChangedCategoryGateway(FakeSandboxGateway):
            async def get(self, url, access_token, base_url):
                result = await super().get(url, access_token, base_url)
                result[1]["link"][0]["url"] += "&category=vital-signs"
                return result

        client, _, session = connected_test_client(ChangedCategoryGateway())
        session.granted_scope = f"patient/Observation.s?category={LAB_CATEGORY}"
        with client:
            self.query(client, session.csrf_token)
            self.assertIsNone(session.queries[0].next_url)
            self.assertIn("Observation category", session.queries[0].partial_reason)

    def query(self, client, csrf, preset="labs"):
        return client.post("/query", data={"csrf": csrf, "preset": preset, "count": "50"}, follow_redirects=True)

    def test_epic_observation_presets_search_selected_categories(self):
        for preset in ("all", ALL_SELECTED_PRESET_KEY, COMPARE_OBSERVATIONS_PRESET_KEY):
            with self.subTest(preset=preset):
                gateway = FakeSandboxGateway(next_kind=None)
                client, _, session = connected_test_client(gateway)
                with client:
                    session.api_selection_made = True
                    session.selected_api_variants = ["obs_labs", "obs_vitals", "obs_smartdata", "obs_assessments"]
                    response = self.query(client, session.csrf_token, preset)
                    self.assertEqual(response.status_code, 200)
                    expected_categories = ["laboratory", "vital-signs", "smartdata", "survey"]
                    self.assertEqual([parse_qs(urlsplit(url).query) for url in gateway.calls], [
                        {"category": [category], "_count": ["50"], "patient": [PATIENT_ID]}
                        for category in expected_categories
                    ])
                    self.assertEqual(len(session.queries), len(expected_categories))
                    if preset == "all":
                        self.assertIn("4 of 4 Observation searches succeeded", response.text)
                    elif preset == COMPARE_OBSERVATIONS_PRESET_KEY:
                        self.assertIn("Unique observations across categories", response.text)

    def test_epic_hemoglobin_uses_code_as_its_only_observation_selector(self):
        gateway = FakeSandboxGateway(next_kind=None)
        client, _, session = connected_test_client(gateway)
        with client:
            self.query(client, session.csrf_token, "lab-hgb")
            self.assertEqual([parse_qs(urlsplit(url).query) for url in gateway.calls], [
                {"code": ["http://loinc.org|718-7"], "_count": ["50"], "patient": [PATIENT_ID]},
            ])

    def test_default_batch_orders_returned_records_without_automatic_paging_or_date_filters(self):
        class UnsortedEncounterGateway(FakeSandboxGateway):
            async def get(self, url, access_token, base_url):
                self.calls.append(url)
                encounters = [
                    ("fixture-older", {"start": "2026-11-20T12:00:00+03:00"}),
                    ("fixture-undated", {}),
                    ("fixture-newer", {"start": "2026-11-20T10:00:00Z"}),
                ]
                body = {"resourceType": "Bundle", "type": "searchset", "total": 4,
                        "link": [{"relation": "next", "url": f"{url}&cursor=page2"}],
                        "entry": [{"resource": {"resourceType": "Encounter", "id": rid,
                                                "subject": {"reference": f"Patient/{PATIENT_ID}"},
                                                "period": period}}
                                  for rid, period in encounters]}
                return 200, body, {"content-type": "application/fhir+json"}, len(json.dumps(body)), 2.5

        gateway = UnsortedEncounterGateway()
        client, _, session = connected_test_client(gateway)
        with client:
            session.api_selection_made = True
            session.selected_api_variants = ["encounters"]
            response = client.post("/query", data={"csrf": session.csrf_token, "count": "3"})
            self.assertEqual([parse_qs(urlsplit(url).query) for url in gateway.calls], [
                {"patient": [PATIENT_ID], "_count": ["3"]},
            ])
            self.assertIn("Fetch next page", response.text)
            rows = [response.text.index(f'<tr data-search="{rid}')
                    for rid in ("fixture-newer", "fixture-older", "fixture-undated")]
            self.assertEqual(rows, sorted(rows))
            self.assertEqual([item["resource"]["id"] for item in session.queries[0].resources],
                             ["fixture-older", "fixture-undated", "fixture-newer"])

    def test_sandbox_batch_opt_in_reports_epic_sort_response(self):
        class SortGateway(FakeSandboxGateway):
            async def get(self, url, access_token, base_url):
                status, body, headers, size, elapsed = await super().get(url, access_token, base_url)
                category = parse_qs(urlsplit(url).query).get("category")
                if category == ["laboratory"]:
                    body["link"] = [{"relation": "self", "url": url}]
                    for rid, date in (("fixture-older", "2026-11-19"), ("fixture-newer", "2026-11-20")):
                        body["entry"].append({"resource": {
                            "resourceType": "Observation", "id": rid, "effectiveDateTime": date,
                            "subject": {"reference": f"Patient/{PATIENT_ID}"},
                        }})
                elif category == ["vital-signs"]:
                    body["link"] = [{"relation": "self", "url": url.removesuffix("&_sort=-date")}]
                elif category == ["social-history"]:
                    status = 400
                    body = {"resourceType": "OperationOutcome", "issue": [{
                        "severity": "error", "code": "not-supported", "diagnostics": "Unsupported _sort parameter",
                    }]}
                else:
                    body["entry"] = []
                return status, body, headers, size, elapsed

        gateway = SortGateway(next_kind=None)
        client, _, session = connected_test_client(gateway)
        with client:
            session.api_selection_made = True
            session.selected_api_variants = ["obs_labs", "obs_vitals", "obs_social", "encounters"]
            home = client.get("/")
            self.assertRegex(home.text, r'value="all-selected" selected [^>]+data-sort="true"')
            response = client.post("/query", data={"csrf": session.csrf_token, "sort": "-date"})
            sort_values = [parse_qs(urlsplit(url).query).get("_sort") for url in gateway.calls]
            self.assertEqual(sort_values, [["-date"], ["-date"], ["-date"], None])
            self.assertIn("included that sort in the Bundle self link", response.text)
            self.assertIn("Bundle self link omitted the sort parameter", response.text)
            self.assertIn("Unsupported _sort parameter", response.text)
            self.assertLess(response.text.index('<tr data-search="fixture-older'),
                            response.text.index('<tr data-search="fixture-newer'))

    def test_server_next_link_is_fetched_only_after_click(self):
        gateway = FakeSandboxGateway()
        client, store, session = connected_test_client(gateway)
        try:
            home = client.get("/")
            csrf = hidden_inputs(home.text)["csrf"]
            result_page = self.query(client, csrf)
            self.assertEqual(len(gateway.calls), 1)
            self.assertIn("Fetch next page", result_page.text)
            query_id = hidden_inputs(result_page.text)["query_id"]
            next_page = client.post("/next-page", data={"csrf": csrf, "query_id": query_id}, follow_redirects=True)
            self.assertEqual(len(gateway.calls), 2)
            self.assertIn("2 page(s)", next_page.text)
            self.assertIn("synthetic-page-2", next_page.text)
            query = session.queries[0]
            self.assertEqual(query.total, 2)
            self.assertEqual(len(query.resources), 2)
        finally:
            client.close()

    def test_repeated_next_link_stops_without_following_it(self):
        gateway = FakeSandboxGateway(next_kind="repeat")
        client, _store, session = connected_test_client(gateway)
        try:
            csrf = hidden_inputs(client.get("/").text)["csrf"]
            result = self.query(client, csrf)
            self.assertEqual(len(gateway.calls), 1)
            self.assertNotIn("Fetch next page", result.text)
            self.assertIn("repeated a Bundle next link", result.text)
            self.assertEqual(session.queries[0].partial_reason,
                             "Pagination stopped because the server repeated a Bundle next link.")
        finally:
            client.close()

    def test_wrong_patient_next_link_is_rejected(self):
        gateway = FakeSandboxGateway(next_kind="wrong-patient")
        client, _store, session = connected_test_client(gateway)
        try:
            csrf = hidden_inputs(client.get("/").text)["csrf"]
            result = self.query(client, csrf)
            self.assertEqual(len(gateway.calls), 1)
            self.assertIn("changed the authorized patient context", result.text)
            self.assertIsNone(session.queries[0].next_url)
        finally:
            client.close()

    def test_observations_for_another_patient_are_discarded(self):
        gateway = FakeSandboxGateway(next_kind=None, subject_id="different-patient")
        client, _store, session = connected_test_client(gateway)
        try:
            csrf = hidden_inputs(client.get("/").text)["csrf"]
            result = client.post("/query", data={"csrf": csrf, "preset": "labs", "count": "50"},
                                 follow_redirects=True)
            self.assertIn("response was not displayed", result.text)
            self.assertNotIn("different-patient", result.text)
            self.assertEqual(session.queries[0].pages[0]["resourceType"], "OperationOutcome")
            self.assertTrue(session.queries[0].partial_reason)
        finally:
            client.close()

    def test_unrequested_foreign_bundle_include_is_not_displayed(self):
        class ForeignIncludeGateway(FakeSandboxGateway):
            async def get(self, url, access_token, base_url):
                status, body, headers, size, elapsed = await super().get(url, access_token, base_url)
                body["entry"].append({"search": {"mode": "include"}, "resource": {
                    "resourceType": "Patient", "id": "different-patient"
                }})
                return status, body, headers, size, elapsed

        client, _, session = connected_test_client(ForeignIncludeGateway())
        try:
            csrf = hidden_inputs(client.get("/").text)["csrf"]
            result = self.query(client, csrf)
            self.assertIn("response was not displayed", result.text)
            self.assertNotIn("different-patient", result.text)
            self.assertIsNone(session.queries[0].next_url)
        finally:
            client.close()


    def test_page_cap_marks_results_partial(self):
        gateway = FakeSandboxGateway()
        client, _store, session = connected_test_client(gateway, sandbox_config(max_pages=1))
        try:
            csrf = hidden_inputs(client.get("/").text)["csrf"]
            result = self.query(client, csrf)
            self.assertEqual(len(gateway.calls), 1)
            self.assertIn("Partial result", result.text)
            self.assertIn("1-page limit", result.text)
            self.assertIsNotNone(session.queries[0].partial_reason)
        finally:
            client.close()

    def test_zero_result_is_distinct_from_error(self):
        gateway = FakeSandboxGateway(next_kind=None, empty=True)
        client, _store, session = connected_test_client(gateway)
        try:
            result = self.query(client, hidden_inputs(client.get("/").text)["csrf"])
            self.assertIn("successful response contains no resources", result.text)
            self.assertIn("0 reported by Bundle.total", result.text)
            self.assertIsNone(session.queries[0].partial_reason)
        finally:
            client.close()

    def test_operation_outcome_http_errors_are_inspectable(self):
        for status, wording in ((400, "rejected the query"), (403, "not authorized"),
                                (404, "not found"), (429, "rate limited"), (503, "HTTP 503")):
            with self.subTest(status=status):
                gateway = FakeSandboxGateway(status=status)
                client, _store, _session = connected_test_client(gateway)
                try:
                    home = client.get("/")
                    result = self.query(client, hidden_inputs(home.text)["csrf"])
                    self.assertIn("OperationOutcome", result.text)
                    self.assertIn(f"Synthetic HTTP {status} example", result.text)
                    self.assertIn(wording, result.text)
                    if status == 429:
                        self.assertIn("Retry-After: 3", result.text)
                finally:
                    client.close()

    def test_401_clears_access_token_and_prompts_to_reauthorize(self):
        gateway = FakeSandboxGateway(status=401)
        client, _store, session = connected_test_client(gateway)
        try:
            result = self.query(client, hidden_inputs(client.get("/").text)["csrf"])
            self.assertIn("connect again to reauthorize", result.text.lower())
            self.assertIsNone(session.access_token)
            self.assertIsNotNone(session.queries[0].partial_reason)
        finally:
            client.close()


if __name__ == "__main__":
    unittest.main()
