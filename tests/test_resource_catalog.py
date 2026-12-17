from __future__ import annotations

from datetime import date
from urllib.parse import parse_qs, urlsplit
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.config import MOCK_BASE_URL
from app.main import COOKIE_NAME, create_app
from app.queries import linked_specimen_ids, validate_bundle_patient, validate_resource_patient
from app.mock_data import (BINARY_RESOURCE, BINARY_RESOURCES, MockGateway, RESOURCE_FIXTURES,
                           SYNTHETIC_PATIENT_ID, SYNTHETIC_TOKEN)
from app.presets import (ALL_AUTHORIZED_PRESET_KEY, ALL_SELECTED_PRESET_KEY, API_OPTIONS, BATCH_QUERY_GROUPS,
                         COMPARE_OBSERVATIONS_PRESET_KEY,
                         PRESETS, api_keys_for_preset, make_fhir_url, resources_for_api_options,
                         selected_query_presets)
from app.session_store import BrowserSession, QueryResult, SessionStore
from tests.helpers import mock_config


class ResourceCatalogTests(unittest.IsolatedAsyncioTestCase):
    def test_care_plan_search_preserves_longitudinal_category(self) -> None:
        url = make_fhir_url(MOCK_BASE_URL, "p1", "care-plans", [("_count", "50")])
        self.assertEqual(parse_qs(urlsplit(url).query),
                         {"patient": ["p1"], "category": ["38717003"], "_count": ["50"]})

    def test_specimen_links_are_patient_bound_and_deduplicated(self) -> None:
        session = BrowserSession(patient_id="p1")
        self.assertEqual(linked_specimen_ids(session, MOCK_BASE_URL), [])
        for kind, patient, links in (
            ("Observation", "p1", {"reference": "Specimen/a"}),
            ("ServiceRequest", "p1", [{"reference": "Specimen/a"},
                                      {"reference": f"{MOCK_BASE_URL}/Specimen/b"},
                                      {"reference": "https://other.example/Specimen/c"},
                                      {"reference": "Specimen/d?extra=1"}]),
            ("DiagnosticReport", "p2", [{"reference": "Specimen/e"}]),
        ):
            resource = {"resourceType": kind, "subject": {"reference": f"Patient/{patient}"},
                        "specimen": links}
            page = {"resourceType": "Bundle", "entry": [{"resource": resource}]}
            session.queries.append(QueryResult(kind, kind, MOCK_BASE_URL, resource_type=kind, pages=[page]))
        self.assertEqual(linked_specimen_ids(session, MOCK_BASE_URL), ["a", "b"])

    async def test_every_listed_resource_preset_returns_a_patient_bound_bundle(self):
        gateway = MockGateway()
        for key, preset in PRESETS.items():
            if preset.kind != "search":
                continue
            with self.subTest(preset=key):
                url = make_fhir_url(MOCK_BASE_URL, SYNTHETIC_PATIENT_ID, key,
                                    [*preset.default_parameters, ("_count", "50")])
                params = parse_qs(urlsplit(url).query)
                expected_patient = (f"Patient/{SYNTHETIC_PATIENT_ID}"
                                    if preset.patient_value_prefix else SYNTHETIC_PATIENT_ID)
                self.assertEqual(params[preset.patient_parameter], [expected_patient])
                status, bundle, *_ = await gateway.get(
                    url, SYNTHETIC_TOKEN, MOCK_BASE_URL, preset_key=key,
                    selected_api_variants=tuple(api_keys_for_preset(preset)),
                )
                self.assertEqual(status, 200)
                self.assertEqual(bundle["resourceType"], "Bundle")
                self.assertTrue(bundle["entry"])
                self.assertTrue(all(entry["resource"]["resourceType"] == preset.resource_type
                                    for entry in bundle["entry"]))
                validate_bundle_patient(bundle, preset.resource_type,
                                         SYNTHETIC_PATIENT_ID, MOCK_BASE_URL)

    async def test_scheduled_surgery_is_separate_from_ordinary_appointment_and_is_upcoming(self):
        gateway = MockGateway()
        surgery_url = make_fhir_url(MOCK_BASE_URL, SYNTHETIC_PATIENT_ID,
                                    "scheduled-surgeries", [("_count", "50")])
        visit_url = make_fhir_url(MOCK_BASE_URL, SYNTHETIC_PATIENT_ID,
                                  "appointments", [("_count", "50")])
        self.assertEqual(parse_qs(urlsplit(surgery_url).query)["service-category"], ["surgery"])
        self.assertEqual(parse_qs(urlsplit(visit_url).query)["service-category"], ["appointment"])
        _, surgery, *_ = await gateway.get(surgery_url, SYNTHETIC_TOKEN, MOCK_BASE_URL)
        _, visit, *_ = await gateway.get(visit_url, SYNTHETIC_TOKEN, MOCK_BASE_URL)
        self.assertEqual([row["resource"]["id"] for row in surgery["entry"]],
                         ["synthetic-scheduled-surgery"])
        self.assertEqual([row["resource"]["id"] for row in visit["entry"]],
                         ["synthetic-upcoming-appointment"])
        start = surgery["entry"][0]["resource"]["start"][:10]
        self.assertGreaterEqual(date.fromisoformat(start), date.today())

    async def test_mock_outside_record_examples_require_the_matching_api_variant(self):
        gateway = MockGateway()
        url = make_fhir_url(MOCK_BASE_URL, SYNTHETIC_PATIENT_ID, "labs",
                            [("category", "laboratory"), ("_count", "50")])
        _, standard, *_ = await gateway.get(
            url, SYNTHETIC_TOKEN, MOCK_BASE_URL, preset_key="labs", selected_api_variants=("obs_labs",)
        )
        _, outside, *_ = await gateway.get(
            url, SYNTHETIC_TOKEN, MOCK_BASE_URL, preset_key="labs", selected_api_variants=("outside_observations",)
        )
        _, both, *_ = await gateway.get(
            url, SYNTHETIC_TOKEN, MOCK_BASE_URL, preset_key="labs", selected_api_variants=("obs_labs", "outside_observations")
        )
        self.assertEqual([entry["resource"]["id"] for entry in standard["entry"]],
                         ["synthetic-observation-001", "synthetic-observation-002"])
        self.assertEqual([entry["resource"]["id"] for entry in outside["entry"]],
                         ["synthetic-outside-observation"])
        self.assertEqual(both["total"], 3)

    async def test_all_observations_search_respects_selected_variants(self):
        gateway = MockGateway()
        url = make_fhir_url(MOCK_BASE_URL, SYNTHETIC_PATIENT_ID, "all", [("_count", "50")])
        _, labs, *_ = await gateway.get(
            url, SYNTHETIC_TOKEN, MOCK_BASE_URL, preset_key="all", selected_api_variants=("obs_labs",)
        )
        _, all_types, *_ = await gateway.get(
            url, SYNTHETIC_TOKEN, MOCK_BASE_URL, preset_key="all", selected_api_variants=("obs_labs", "obs_vitals", "obs_social", "obs_smartdata", "obs_assessments")
        )
        self.assertEqual(labs["total"], 2)
        self.assertEqual(all_types["total"], 6)

    async def test_synthetic_binary_is_readable_only_as_a_linked_note_example(self):
        gateway = MockGateway()
        doc_url = make_fhir_url(MOCK_BASE_URL, SYNTHETIC_PATIENT_ID,
                                "documents", [("_count", "50")])
        _, docs, *_ = await gateway.get(
            doc_url, SYNTHETIC_TOKEN, MOCK_BASE_URL, preset_key="documents"
        )
        attachment = docs["entry"][0]["resource"]["content"][0]["attachment"]["url"]
        self.assertEqual(attachment, f"Binary/{BINARY_RESOURCE['id']}")
        binary_url = f"{MOCK_BASE_URL}/{attachment}"
        status, binary, *_ = await gateway.get(binary_url, SYNTHETIC_TOKEN, MOCK_BASE_URL)
        self.assertEqual(status, 200)
        self.assertEqual(binary["resourceType"], "Binary")
        validate_resource_patient(binary, SYNTHETIC_PATIENT_ID, MOCK_BASE_URL)
        self.assertEqual({item["attachment"]["contentType"]
                          for item in docs["entry"][0]["resource"]["content"]},
                         {"text/plain", "text/html", "text/rtf"})

    def test_resource_scope_set_deduplicates_resource_types(self):
        resources = resources_for_api_options(["obs_labs", "obs_vitals", "scheduled_surgeries", "binary_notes"])
        self.assertEqual(resources, ("Patient", "Observation", "Binary", "Appointment"))

    def test_lab_documents_and_fill_status_share_existing_searches(self) -> None:
        choices = ["document_labs", "binary_labs", "medication_dispenses"]
        self.assertTrue(API_OPTIONS["binary_labs"].is_read)
        self.assertCountEqual(selected_query_presets(choices, sandbox=True),
                              ["documents", "medication-dispenses"])
        choices.extend(["document_references", "binary_notes", "outside_medication_dispenses"])
        self.assertCountEqual(selected_query_presets(choices, sandbox=True),
                              ["documents", "medication-dispenses"])
        self.assertCountEqual(resources_for_api_options(choices),
                              ["Patient", "DocumentReference", "Binary", "MedicationDispense"])

    def test_fixtures_cover_the_supported_epic_resource_types(self):
        preset_types = {preset.resource_type for preset in PRESETS.values() if preset.kind == "search"}
        self.assertEqual(preset_types, set(RESOURCE_FIXTURES))
        self.assertIn("scheduled_surgeries", API_OPTIONS)

    def test_batch_search_groups_cover_every_search_api_variant_once(self):
        grouped_keys = [key for _preset, keys in BATCH_QUERY_GROUPS for key in keys]
        self.assertEqual(len(grouped_keys), len(set(grouped_keys)))
        self.assertEqual(set(grouped_keys), {key for key, option in API_OPTIONS.items() if not option.is_read})
        self.assertEqual(selected_query_presets(["obs_labs", "obs_vitals", "medication_requests"]),
                         ("all", "medication-requests"))


class ResourceCatalogFlowTests(unittest.TestCase):
    def setUp(self):
        self.store = SessionStore()
        self.session = self.store.create()
        self.session.patient_id = SYNTHETIC_PATIENT_ID
        self.session.patient = {"resourceType": "Patient", "id": SYNTHETIC_PATIENT_ID,
                                "name": [{"given": ["Casey"], "family": "Example"}],
                                "birthDate": "1980-01-01", "gender": "unknown"}
        self.session.patient_confirmed = True
        self.session.access_token = SYNTHETIC_TOKEN
        self.session.granted_scope = "patient/*.read"
        self.session.api_selection_made = True
        self.session.api_choices_configured = True
        self.session.selected_api_variants = ["obs_labs"]
        self.app = create_app(mock_config(), gateway=MockGateway(), store=self.store)
        self.client = TestClient(self.app, base_url="http://localhost:8765")
        self.client.cookies.set(COOKIE_NAME, self.session.session_id)

    def tearDown(self):
        self.client.close()

    def test_observation_comparison_uses_only_selected_categories_and_updates_after_paging(self):
        self.session.selected_api_variants = ["obs_labs", "obs_vitals", "obs_assessments"]
        response = self.client.post("/query", data={
            "csrf": self.session.csrf_token, "preset": COMPARE_OBSERVATIONS_PRESET_KEY, "count": "1",
        })
        results = self.session.observation_comparison
        self.assertEqual([result.preset_key for result in results], ["all", "labs", "vitals"])
        self.assertEqual([parse_qs(urlsplit(result.request_url).query).get("category") for result in results],
                         [None, ["laboratory"], ["vital-signs"]])
        self.assertTrue(all(len(result.pages) == 1 for result in results))
        self.assertIn("This comparison is incomplete", response.text)
        self.assertIn("<dt>In both sets</dt><dd>1</dd>", response.text)
        self.assertIn("<dt>Only in All observations</dt><dd>0</dd>", response.text)

        for result in results:
            while result.next_url:
                response = self.client.post("/next-page", data={
                    "csrf": self.session.csrf_token, "query_id": result.query_id,
                })
        self.assertNotIn("This comparison is incomplete", response.text)
        self.assertIn("<dt>In both sets</dt><dd>3</dd>", response.text)
        self.assertIn("<dt>Only in All observations</dt><dd>1</dd>", response.text)
        self.client.post("/disconnect", data={"csrf": self.session.csrf_token})
        self.assertEqual(self.session.observation_comparison, [])

    def test_observation_comparison_requires_a_category_api(self):
        self.session.selected_api_variants = ["obs_assessments"]
        response = self.client.post("/query", data={
            "csrf": self.session.csrf_token, "preset": COMPARE_OBSERVATIONS_PRESET_KEY,
        })
        self.assertIn("Select a Labs, Vitals, or Social History API", response.text)
        self.assertEqual(self.session.queries, [])

    def test_scheduled_surgery_requires_its_epic_api_variant_and_does_not_send_a_request(self):
        result = self.client.post("/query", data={"csrf": self.session.csrf_token,
                                                   "preset": "scheduled-surgeries"},
                                  follow_redirects=True)
        self.assertIn("not auto-distributed", result.text)
        self.assertEqual(self.session.queries, [])

    def test_selected_scheduled_surgery_preset_sends_patient_bound_appointment_search(self):
        self.session.selected_api_variants.append("scheduled_surgeries")
        result = self.client.post("/query", data={"csrf": self.session.csrf_token,
                                                   "preset": "scheduled-surgeries", "count": "20"},
                                  follow_redirects=True)
        self.assertEqual(len(self.session.queries), 1)
        query = self.session.queries[0]
        self.assertEqual(query.resource_type, "Appointment")
        self.assertEqual(query.resources[0]["resource"]["id"], "synthetic-scheduled-surgery")
        self.assertIn("/Appointment?patient=synthetic-patient-001", query.request_url)
        self.assertIn("synthetic-scheduled-surgery", result.text)

    def test_batch_separates_condition_and_appointment_variants(self):
        self.session.selected_api_variants = ["condition_history", "condition_problems",
                                              "appointments", "scheduled_surgeries"]
        self.client.post("/query", data={"csrf": self.session.csrf_token})
        queries = {q.preset_key: q for q in self.session.queries}
        self.assertEqual(len({q.request_url for q in queries.values()}), 4)
        history = queries["medical-history"]
        self.assertEqual(parse_qs(urlsplit(history.request_url).query)["category"], ["medical-history"])
        self.assertEqual([r["resource"]["id"] for r in history.resources], ["synthetic-condition-history"])
        self.assertIn("service-category=surgery", queries["scheduled-surgeries"].request_url)
        self.assertIn("service-category=appointment", queries["appointments"].request_url)

    def test_reduced_grant_skips_unavailable_searches_and_blocks_direct_posts(self):
        self.session.selected_api_variants = ["obs_labs", "encounters"]
        self.session.granted_scope = "patient/Observation.r patient/Encounter.s"
        csrf = self.session.csrf_token
        page = self.client.post("/query", data={"csrf": csrf})
        self.assertIn('value="labs" disabled', page.text)
        self.assertIn("Scope not granted. Skipping Observation.Search (Labs)", page.text)
        for preset in ("labs", "all", COMPARE_OBSERVATIONS_PRESET_KEY):
            self.client.post("/query", data={"csrf": csrf, "preset": preset})
        self.assertEqual([q.resource_type for q in self.session.queries], ["Encounter"])

    def test_binary_search_scope_does_not_allow_read(self):
        self.session.selected_api_variants = ["document_references", "binary_notes"]
        self.session.granted_scope = "patient/DocumentReference.s patient/Binary.s"
        page = self.client.post("/query", data={"csrf": self.session.csrf_token})
        self.assertNotIn('action="/fetch-binary"', page.text)
        self.client.post("/fetch-binary", data={
            "csrf": self.session.csrf_token, "query_id": self.session.queries[0].query_id,
            "attachment": "Binary/synthetic-binary-001",
        })
        self.assertEqual([q.resource_type for q in self.session.queries], ["DocumentReference"])

    def test_all_authorized_fetches_more_than_five_distinct_attachments(self) -> None:
        self.session.selected_api_variants = ["document_references", "binary_notes"]
        document = RESOURCE_FIXTURES["DocumentReference"][0]
        binaries = {f"note-{i}": dict(BINARY_RESOURCE, id=f"note-{i}") for i in range(7)}
        content = [{"attachment": {"url": f"Binary/{key}"}} for key in binaries]
        with patch.dict(document, content=content + content[:1]), patch.dict(BINARY_RESOURCES, binaries):
            page = self.client.post("/query", data={"csrf": self.session.csrf_token,
                                                   "preset": ALL_AUTHORIZED_PRESET_KEY})
            self.assertIn("7 of 7 linked attachments loaded", page.text)
            self.assertEqual(sum(q.resource_type == "Binary" for q in self.session.queries), 7)

    def test_batch_limits_attachments_and_supports_individual_reads_without_duplicates(self):
        self.session.selected_api_variants = ["document_references", "binary_notes"]
        document = RESOURCE_FIXTURES["DocumentReference"][0]
        binaries = {f"note-{i}": dict(BINARY_RESOURCE, id=f"note-{i}") for i in range(6)}
        content = [{"attachment": {"url": f"Binary/{key}", "title": key}} for key in binaries]
        csrf = self.session.csrf_token
        with patch.dict(document, content=content), patch.dict(BINARY_RESOURCES, binaries):
            page = self.client.post("/query", data={"csrf": csrf})
            self.assertEqual(len(self.session.queries), 6)
            self.assertIn("Loaded note-0", page.text)
            self.assertIn("5 of 6 linked attachments loaded", page.text)
            self.assertIn("Fetch note-5", page.text)
            form = {"csrf": csrf, "query_id": self.session.queries[0].query_id,
                    "attachment": "Binary/note-5"}
            for _ in range(2):
                page = self.client.post("/fetch-binary", data=form)
            self.assertEqual(len(self.session.queries), 7)
            self.assertIn("Loaded note-5", page.text)
            self.assertIn("6 of 6 linked attachments loaded", page.text)
            self.assertNotIn("Fetch note-5", page.text)
            self.client.post("/query", data={"csrf": csrf})
            self.assertEqual(sum(q.resource_type == "Binary" for q in self.session.queries), 6)
            self.client.post("/disconnect", data={"csrf": csrf})
            self.assertFalse(self.session.loaded_attachments)

    def test_default_preset_runs_each_selected_search_group(self):
        self.session.selected_api_variants = ["obs_labs", "obs_vitals", "medication_requests"]
        home = self.client.get("/")
        self.assertIn(f'value="{ALL_SELECTED_PRESET_KEY}" selected', home.text)
        response = self.client.post("/query", data={
            "csrf": self.session.csrf_token, "count": "20",
        }, follow_redirects=True)

        self.assertEqual([query.preset_key for query in self.session.queries],
                         ["all", "medication-requests"])
        observation_params = parse_qs(urlsplit(self.session.queries[0].request_url).query)
        self.assertEqual(observation_params["_sort"], ["-date"])
        self.assertNotIn("date", observation_params)
        self.assertEqual(self.session.queries[0].total, 3)
        self.assertEqual(self.session.queries[1].resources[0]["resource"]["id"],
                         "synthetic-medication-request-001")
        self.assertIn("All-selected request finished: 2 FHIR GET request(s) succeeded", response.text)
        self.assertIn(f'value="{ALL_SELECTED_PRESET_KEY}" selected', response.text)

    def test_all_selected_preset_fetches_linked_binary_attachments_when_selected(self):
        self.session.selected_api_variants = ["document_references", "binary_notes"]
        response = self.client.post("/query", data={
            "csrf": self.session.csrf_token, "preset": ALL_SELECTED_PRESET_KEY, "count": "20",
        }, follow_redirects=True)

        self.assertEqual([query.resource_type for query in self.session.queries],
                         ["DocumentReference", "Binary", "Binary", "Binary"])
        self.assertEqual([query.request_events[0]["url"].rsplit("/", 1)[-1]
                          for query in self.session.queries[1:]],
                         ["synthetic-binary-001", "synthetic-binary-html-001",
                          "synthetic-binary-rtf-001"])
        self.assertIn("Synthetic operative planning note", response.text)
        self.assertIn("Readable note text", response.text)

    def test_all_selected_requires_a_searchable_api_variant(self):
        self.session.selected_api_variants = ["binary_notes"]
        response = self.client.post("/query", data={
            "csrf": self.session.csrf_token, "preset": ALL_SELECTED_PRESET_KEY,
        }, follow_redirects=True)
        self.assertIn("No searchable API variants were selected", response.text)
        self.assertEqual(self.session.queries, [])

    def test_selected_outside_record_variant_returns_tagged_synthetic_record(self):
        self.session.selected_api_variants = ["outside_observations"]
        self.client.post("/query", data={"csrf": self.session.csrf_token,
                                         "preset": "labs", "count": "20"},
                         follow_redirects=True)
        result = self.session.queries[0]
        self.assertEqual(result.total, 1)
        self.assertEqual(result.resources[0]["resource"]["id"], "synthetic-outside-observation")
        self.assertIn("outside-record", str(result.resources[0]["resource"]["meta"]["tag"]))

    def test_can_switch_between_selected_resource_requests_without_reauthorizing(self):
        self.session.selected_api_variants = ["obs_labs", "obs_vitals"]
        token_before = self.session.access_token

        first_page = self.client.post("/query", data={
            "csrf": self.session.csrf_token, "preset": "labs", "count": "20",
        }, follow_redirects=True)
        self.assertEqual(len(self.session.queries), 1)
        self.assertEqual(self.session.queries[0].resource_type, "Observation")
        self.assertEqual(self.session.queries[0].total, 2)
        self.assertIn('<option value="labs" selected', first_page.text)
        self.assertEqual(self.session.access_token, token_before)

        second_page = self.client.post("/query", data={
            "csrf": self.session.csrf_token, "preset": "vitals", "count": "20",
        }, follow_redirects=True)
        self.assertEqual(len(self.session.queries), 2)
        self.assertEqual(self.session.queries[1].resource_type, "Observation")
        self.assertEqual(self.session.queries[1].resources[0]["resource"]["id"],
                         "synthetic-observation-003")
        self.assertIn('<option value="vitals" selected', second_page.text)
        self.assertEqual(self.session.access_token, token_before)

    def test_collected_patient_overview_exposes_key_fields_without_opening_json(self):
        self.session.selected_api_variants = ["obs_labs", "medication_requests"]
        for preset in ("labs", "medication-requests"):
            self.client.post("/query", data={
                "csrf": self.session.csrf_token, "preset": preset, "count": "20",
            }, follow_redirects=True)

        page = self.client.get("/").text
        overview_start = page.index('<details class="patient-overview">')
        overview_end = page.index("</details>", overview_start)
        overview = page[overview_start:overview_end]
        self.assertIn("Collected patient overview", overview)
        self.assertIn("3 unique resource(s) · 2 request(s)", overview)
        self.assertIn("Hemoglobin", overview)
        self.assertIn("14.1 g/dL", overview)
        self.assertIn("Synthetic example medication", overview)
        self.assertIn("One tablet by mouth daily (synthetic)", overview)
        self.assertEqual(overview.count('class="overview-table"'), 3)
        for heading in ("Birth date", "Date", "Record", "Value / status", "Dosage",
                        "FHIR ID", "Request(s)"):
            self.assertIn(f"<th>{heading}</th>", overview)
        self.assertIn("Individual resource details", page)
        self.assertIn("Raw JSON response, page 1", page)
        self.assertNotIn('<details class="raw-json" open', page)

    def test_unselected_resource_apis_are_explained_in_the_query_menu(self):
        page = self.client.get("/")
        self.assertIn('value="problems" disabled', page.text)
        self.assertIn("reconnect to enable API", page.text)
        self.assertIn("Switch resource requests with this menu", page.text)

    def test_selected_query_apis_are_shown_inside_a_collapsed_toggle(self):
        page = self.client.get("/")
        self.assertIn('<details class="query-api-selection"><summary>Selected API variants (1)</summary>',
                      page.text)
        self.assertEqual(page.text.count("Observation.Search (Labs) (R4)"), 1)
        self.assertNotIn("Epic API variants selected for this connection", page.text)

    def test_disconnect_preserves_api_choices_for_reauthorization(self):
        self.session.selected_api_variants = ["obs_labs", "obs_vitals", "scheduled_surgeries"]
        self.client.post("/disconnect", data={"csrf": self.session.csrf_token},
                         follow_redirects=True)
        page = self.client.get("/")
        self.assertIn('name="api_obs_labs" value="yes" checked', page.text)
        self.assertIn('name="api_obs_vitals" value="yes" checked', page.text)
        self.assertIn('name="api_scheduled_surgeries" value="yes" checked', page.text)
        self.assertNotIn('name="api_condition_problems" value="yes" checked', page.text)

    def test_api_checklist_has_select_all_and_clear_all_controls(self):
        self.client.post("/disconnect", data={"csrf": self.session.csrf_token},
                         follow_redirects=True)
        page = self.client.get("/")
        self.assertIn('data-api-action="select-all"', page.text)
        self.assertIn('data-api-action="clear-all"', page.text)
        self.assertIn("Select all includes the collapsed Outside Record group", page.text)
        self.assertIn("Clear all leaves the required Patient.Read scope", page.text)

    def test_connecting_with_cleared_apis_requests_only_patient_read(self):
        response = self.client.post("/connect", data={
            "csrf": self.session.csrf_token,
            "api_selection": "custom",
        }, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        scope = parse_qs(urlsplit(response.headers["location"]).query)["scope"][0]
        self.assertEqual(scope, "launch/patient patient/Patient.r")
        self.assertEqual(self.session.selected_api_variants, [])
        self.assertTrue(self.session.api_choices_configured)

        self.client.post("/disconnect", data={"csrf": self.session.csrf_token},
                         follow_redirects=True)
        page = self.client.get("/")
        self.assertNotIn('name="api_obs_labs" value="yes" checked', page.text)

    def test_document_reference_can_explicitly_fetch_only_its_binary_attachment(self):
        self.session.selected_api_variants = ["document_references", "binary_notes"]
        self.client.post("/query", data={"csrf": self.session.csrf_token,
                                         "preset": "documents", "count": "20"},
                         follow_redirects=True)
        document_query = self.session.queries[0]
        self.assertEqual(document_query.resource_type, "DocumentReference")
        self.assertIn("Fetch Plain-text synthetic note", self.client.get("/").text)
        response = self.client.post("/fetch-binary", data={
            "csrf": self.session.csrf_token,
            "query_id": document_query.query_id,
            "attachment": "Binary/synthetic-binary-001",
        }, follow_redirects=True)
        self.assertEqual(len(self.session.queries), 2)
        binary_query = self.session.queries[-1]
        self.assertEqual(binary_query.resource_type, "Binary")
        self.assertEqual(binary_query.resources[0]["resource"]["id"], "synthetic-binary-001")
        self.assertIn("/Binary/synthetic-binary-001", binary_query.request_url)
        self.assertIn("Binary read completed", response.text)
        self.assertIn("Synthetic operative planning note", response.text)

    def test_html_and_rtf_binary_note_attachments_render_as_plain_text(self):
        self.session.selected_api_variants = ["document_references", "binary_notes"]
        self.client.post("/query", data={"csrf": self.session.csrf_token,
                                         "preset": "documents", "count": "20"},
                         follow_redirects=True)
        document_query = self.session.queries[0]
        document = document_query.resources[0]["resource"]
        attachments = {item["attachment"]["contentType"]: item["attachment"]["url"]
                       for item in document["content"]}

        html_response = self.client.post("/fetch-binary", data={
            "csrf": self.session.csrf_token,
            "query_id": document_query.query_id,
            "attachment": attachments["text/html"],
        }, follow_redirects=True)
        self.assertIn("Readable note text (converted from text/html)", html_response.text)
        self.assertIn("No real patient information is present.", html_response.text)
        self.assertNotIn("<h1>Synthetic operative planning note</h1>", html_response.text)

        rtf_response = self.client.post("/fetch-binary", data={
            "csrf": self.session.csrf_token,
            "query_id": document_query.query_id,
            "attachment": attachments["text/rtf"],
        }, follow_redirects=True)
        self.assertIn("Readable note text (converted from text/rtf)", rtf_response.text)
        self.assertIn("Synthetic operative planning note.", rtf_response.text)
        self.assertIn("No real patient information is present.", rtf_response.text)

    def test_appointment_without_authorized_patient_participant_is_rejected(self):
        bundle = {"resourceType": "Bundle", "entry": [{"resource": {
            "resourceType": "Appointment", "id": "not-for-this-patient", "participant": []
        }}]}
        with self.assertRaisesRegex(ValueError, "authorized patient"):
            validate_bundle_patient(bundle, "Appointment", SYNTHETIC_PATIENT_ID, MOCK_BASE_URL)

    def test_connect_requests_scope_for_the_selected_scheduled_surgery_api(self):
        home = self.client.get("/")
        response = self.client.post("/connect", data={
            "csrf": self.session.csrf_token,
            "api_selection": "custom",
            "api_scheduled_surgeries": "yes",
        }, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        authorize = parse_qs(urlsplit(response.headers["location"]).query)
        self.assertEqual(authorize["scope"], [
            "launch/patient patient/Patient.r patient/Appointment.s"
        ])
        self.assertEqual(self.session.selected_api_variants, ["scheduled_surgeries"])
        self.assertIn("Appointment.Search (Scheduled Surgeries)", home.text)

    def test_appointment_search_and_read_variants_request_both_smart_permissions(self):
        response = self.client.post("/connect", data={
            "csrf": self.session.csrf_token,
            "api_selection": "custom",
            "api_scheduled_surgeries": "yes",
            "api_scheduled_surgeries_read": "yes",
        }, follow_redirects=False)
        params = parse_qs(urlsplit(response.headers["location"]).query)
        self.assertEqual(params["scope"], ["launch/patient patient/Patient.r patient/Appointment.rs"])



if __name__ == "__main__":
    unittest.main()
