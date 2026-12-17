from __future__ import annotations

import unittest
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi.testclient import TestClient

from app.config import MOCK_BASE_URL
from app.main import COOKIE_NAME, create_app
from app.mock_data import MockGateway, SYNTHETIC_PATIENT_ID, SYNTHETIC_TOKEN
from app.session_store import SessionStore
from tests.helpers import mock_config


class MockSearchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.gateway = MockGateway()

    async def search(self, *parameters: tuple[str, str]):
        query = urlencode([("patient", SYNTHETIC_PATIENT_ID), *parameters])
        return await self.gateway.get(
            f"{MOCK_BASE_URL}/Observation?{query}", SYNTHETIC_TOKEN, MOCK_BASE_URL
        )

    async def test_category_code_and_date_filters_change_matches(self):
        status, labs, *_ = await self.search(("category", "laboratory"))
        self.assertEqual(status, 200)
        self.assertEqual(labs["total"], 2)
        self.assertTrue(all(
            entry["resource"]["category"][0]["coding"][0]["code"] == "laboratory"
            for entry in labs["entry"]
        ))

        status, vitals, *_ = await self.search(("category", "vital-signs"))
        self.assertEqual(status, 200)
        self.assertEqual(vitals["total"], 1)
        self.assertEqual(vitals["entry"][0]["resource"]["id"], "synthetic-observation-003")

        status, hemoglobin, *_ = await self.search(
            ("category", "laboratory"), ("code", "http://loinc.org|718-7"),
            ("date", "ge2024-05-01"), ("date", "le2024-05-31"),
        )
        self.assertEqual(status, 200)
        self.assertEqual(hemoglobin["total"], 1)
        self.assertEqual(hemoglobin["entry"][0]["resource"]["id"], "synthetic-observation-002")

    async def test_date_sort_orders_oldest_and_newest_first(self):
        _, newest, *_ = await self.search(("category", "laboratory"), ("_sort", "-date"))
        self.assertEqual(
            [entry["resource"]["id"] for entry in newest["entry"]],
            ["synthetic-observation-002", "synthetic-observation-001"],
        )
        _, oldest, *_ = await self.search(("category", "laboratory"), ("_sort", "date"))
        self.assertEqual(
            [entry["resource"]["id"] for entry in oldest["entry"]],
            ["synthetic-observation-001", "synthetic-observation-002"],
        )

    async def test_count_returns_a_bundle_next_page(self):
        status, first, *_ = await self.search(("category", "laboratory"), ("_count", "1"))
        self.assertEqual(status, 200)
        self.assertEqual(first["total"], 2)
        self.assertEqual(len(first["entry"]), 1)
        self.assertEqual(first["entry"][0]["resource"]["id"], "synthetic-observation-001")
        next_link = next(link["url"] for link in first["link"] if link["relation"] == "next")
        self.assertEqual(parse_qs(urlsplit(next_link).query)["page"], ["2"])

        status, second, *_ = await self.gateway.get(next_link, SYNTHETIC_TOKEN, MOCK_BASE_URL)
        self.assertEqual(status, 200)
        self.assertEqual(second["total"], 2)
        self.assertEqual(len(second["entry"]), 1)
        self.assertEqual(second["entry"][0]["resource"]["id"], "synthetic-observation-002")
        self.assertFalse(any(link["relation"] == "next" for link in second["link"]))

    async def test_other_patient_gets_no_synthetic_matches(self):
        url = f"{MOCK_BASE_URL}/Observation?patient=another-patient&_count=50"
        status, bundle, *_ = await self.gateway.get(url, SYNTHETIC_TOKEN, MOCK_BASE_URL)
        self.assertEqual(status, 200)
        self.assertEqual(bundle["total"], 0)
        self.assertEqual(bundle["entry"], [])


class MockPagingFlowTests(unittest.TestCase):
    def test_all_observations_omits_category_filter(self):
        store = SessionStore()
        session = store.create()
        session.patient_id = SYNTHETIC_PATIENT_ID
        session.patient = {"resourceType": "Patient", "id": SYNTHETIC_PATIENT_ID}
        session.patient_confirmed = True
        session.access_token = SYNTHETIC_TOKEN
        session.granted_scope = "patient/Observation.s"
        session.api_selection_made = True
        session.selected_api_variants = ["obs_labs"]
        app = create_app(mock_config(), gateway=MockGateway(), store=store)
        client = TestClient(app, base_url="http://localhost:8765")
        client.cookies.set(COOKIE_NAME, session.session_id)
        try:
            client.post("/query", data={
                "csrf": session.csrf_token,
                "preset": "all",
                "count": "50",
            }, follow_redirects=True)
            result = session.queries[0]
            parameters = parse_qs(urlsplit(result.request_url).query)
            self.assertEqual(parameters["patient"], [SYNTHETIC_PATIENT_ID])
            self.assertNotIn("category", parameters)
            self.assertEqual(result.total, 2)
            self.assertEqual(len(result.resources), 2)
            self.assertTrue(all(
                item["resource"].get("category", [{}])[0].get("coding", [{}])[0].get("code") == "laboratory"
                for item in result.resources
            ))

            session.selected_api_variants = [
                "obs_labs", "obs_vitals", "obs_social", "obs_smartdata", "obs_assessments"
            ]
            client.post("/query", data={
                "csrf": session.csrf_token,
                "preset": "all",
                "count": "50",
            }, follow_redirects=True)
            all_variants_result = session.queries[-1]
            self.assertEqual(all_variants_result.total, 6)
            self.assertNotIn("category", parse_qs(urlsplit(all_variants_result.request_url).query))
        finally:
            client.close()

    def test_ui_can_follow_mock_next_link_and_sends_sort(self):
        store = SessionStore()
        session = store.create()
        session.patient_id = SYNTHETIC_PATIENT_ID
        session.patient = {"resourceType": "Patient", "id": SYNTHETIC_PATIENT_ID}
        session.patient_confirmed = True
        session.access_token = SYNTHETIC_TOKEN
        session.granted_scope = "patient/Observation.s"
        app = create_app(mock_config(), gateway=MockGateway(), store=store)
        client = TestClient(app, base_url="http://localhost:8765")
        client.cookies.set(COOKIE_NAME, session.session_id)
        try:
            page = client.post("/query", data={
                "csrf": session.csrf_token,
                "preset": "labs",
                "count": "1",
                "sort": "-date",
            }, follow_redirects=True)
            self.assertEqual(len(session.queries), 1)
            result = session.queries[0]
            self.assertEqual(parse_qs(urlsplit(result.request_url).query)["_sort"], ["-date"])
            self.assertEqual(result.resources[0]["resource"]["id"], "synthetic-observation-002")
            self.assertIsNotNone(result.next_url)

            client.post("/next-page", data={
                "csrf": session.csrf_token,
                "query_id": result.query_id,
            }, follow_redirects=True)
            self.assertEqual(len(result.pages), 2)
            self.assertEqual(
                [item["resource"]["id"] for item in result.resources],
                ["synthetic-observation-002", "synthetic-observation-001"],
            )
            self.assertIsNone(result.next_url)
        finally:
            client.close()
