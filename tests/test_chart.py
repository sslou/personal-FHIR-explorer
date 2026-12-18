from __future__ import annotations

from copy import deepcopy
import unittest

from app.chart import render_chart
from app.mock_data import BINARY_RESOURCE, BINARY_RESOURCES, OBSERVATIONS, PATIENT, RESOURCE_FIXTURES
from app.records import collect_records, lab_trends
from app.session_store import BrowserSession, QueryResult
from app.views import render_page
from tests.helpers import mock_config


class ChartTests(unittest.TestCase):
    def setUp(self) -> None:
        self.session = BrowserSession(patient=PATIENT, patient_id=PATIENT["id"],
                                      patient_confirmed=True, access_token="mock",
                                      granted_scope="patient/*.read", mode="mock",
                                      selected_api_variants=["obs_labs", "document_references", "binary_notes"])

    def add_search(self, *resources: dict) -> QueryResult:
        number = len(self.session.queries)
        query = QueryResult(str(number), f"Search {number}", "http://mock.fhir.local/r4",
                            resource_type=resources[0]["resourceType"])
        query.pages.append({"resourceType": "Bundle", "entry": [{"resource": item} for item in resources]})
        self.session.queries.append(query)
        return query

    def test_chart_combines_repeated_searches_and_keeps_raw_source_after_sort(self) -> None:
        first = self.add_search(*OBSERVATIONS[:3])
        first.newest_first = True
        self.add_search(OBSERVATIONS[0])
        records = collect_records(self.session.queries)
        self.assertEqual(len(records), 3)
        self.assertEqual(records[0].requests, ["Search 0", "Search 1"])
        self.assertEqual([r.section for r in records], ["Labs", "Labs", "Vitals"])
        page = render_page(self.session, mock_config())
        self.assertIn("Timeline <span>3</span>", page)
        self.assertIn("Labs <span>2</span>", page)
        self.assertIn('href="#record-0-0"', page)
        self.assertIn('<details id="record-0-0"><summary>Observation/synthetic-observation-001', page)
        self.assertIn('<svg viewBox=', page)
        self.assertEqual(page.count("<circle "), 2)

    def test_trends_split_incompatible_results_and_sort_by_instant(self) -> None:
        original = OBSERVATIONS[0]
        different_unit = deepcopy(original)
        different_unit["id"] = "mg"
        different_unit["valueQuantity"]["unit"] = "mg/dL"
        different_code = deepcopy(original)
        different_code["id"] = "different-code"
        different_code["code"]["coding"][0]["system"] = "https://example.org"
        self.add_search(OBSERVATIONS[1], different_unit, original, different_code)
        series = lab_trends(collect_records(self.session.queries))
        self.assertEqual([[p.value for p in group] for group in series], [[13.8, 14.1], [13.8], [13.8]])

    def test_qualified_or_unusable_values_are_never_plotted(self) -> None:
        base = OBSERVATIONS[0]
        quantity = base["valueQuantity"]
        for change in ({"status": "entered-in-error"}, {"status": "preliminary"}, {"code": {}},
                       {"valueQuantity": dict(quantity, value=float("nan"))},
                       {"valueQuantity": dict(quantity, comparator="<")},
                       {"valueQuantity": {"value": 5}}, {"effectiveDateTime": "2024"},
                       {"effectiveDateTime": "bad date"}, {"valueQuantity": None}):
            with self.subTest(change=change):
                self.session.queries.clear()
                self.add_search({**base, **change})
                self.assertEqual(lab_trends(collect_records(self.session.queries)), [])

    def test_qualified_result_and_text_are_escaped_in_chart(self) -> None:
        item = deepcopy(OBSERVATIONS[0])
        item["valueQuantity"]["comparator"] = "<"
        item["code"]["text"] = "<script>bad()</script>"
        self.add_search(item)
        chart = render_chart(self.session, collect_records(self.session.queries), False, False, "")
        self.assertIn("&lt;13.8 g/dL", chart)
        self.assertIn("&lt;script&gt;", chart)
        self.assertNotIn("<script>", chart)
        self.assertNotIn("<svg", chart)

    def test_missing_unit_and_text_results_stay_visible_without_a_graph(self) -> None:
        number = dict(OBSERVATIONS[0], valueQuantity={"value": 5.1})
        text = deepcopy(OBSERVATIONS[1])
        del text["valueQuantity"]
        text["valueString"] = "Example text result"
        self.add_search(number, text)
        chart = render_chart(self.session, collect_records(self.session.queries), False, False, "")
        self.assertIn("5.1 · Unit not supplied", chart)
        self.assertIn("Example text result", chart)
        self.assertIn("No eligible numeric lab results loaded", chart)
        self.assertNotIn("<svg", chart)

    def test_note_prefers_readable_rtf_when_it_arrives_after_html(self) -> None:
        self.add_search(RESOURCE_FIXTURES["DocumentReference"][0])
        html = BINARY_RESOURCES["synthetic-binary-html-001"]
        rtf = dict(BINARY_RESOURCES["synthetic-binary-rtf-001"], contentType="text/rtf; charset=UTF-8")
        for resource in (html, rtf):
            self.session.queries.append(QueryResult(
                resource["id"], "Note", "", resource_type="Binary", pages=[resource],
                attachment_reference="Binary/" + resource["id"]))
            chart = render_chart(self.session, collect_records(self.session.queries), True, False, "")
            expected = "HTML" if resource is html else "RTF"
            self.assertEqual(chart.count('class="note-copy" open'), 1)
            self.assertIn(f'class="note-copy" open><summary>{expected} synthetic note', chart)
        rtf["data"] = ""
        chart = render_chart(self.session, collect_records(self.session.queries), True, False, "")
        self.assertIn('class="note-copy" open><summary>HTML synthetic note', chart)

    def test_note_only_uses_content_loaded_for_its_link(self) -> None:
        note = dict(RESOURCE_FIXTURES["DocumentReference"][0], author=[{"display": "Test author"}])
        self.add_search(note)
        self.session.queries.append(QueryResult("binary", "Note", "", resource_type="Binary",
                                               pages=[BINARY_RESOURCE], attachment_reference="Binary/unknown"))
        page = render_page(self.session, mock_config())
        chart = page.split('<div id="technical">')[0]
        self.assertNotIn("Synthetic operative planning note.", chart)
        self.assertIn("Load Plain-text synthetic note", chart)
        self.assertIn("Test author · Not loaded", chart)
        self.session.queries[-1].attachment_reference = "Binary/synthetic-binary-001"
        chart = render_page(self.session, mock_config()).split('<div id="technical">')[0]
        self.assertIn("Synthetic operative planning note.", chart)
        self.assertNotIn("Load Plain-text synthetic note", chart)
        self.assertIn("Test author · Loaded", chart)
        self.assertIn("Timeline <span>1</span>", chart)
        self.assertIn("Notes <span>1</span>", chart)
        self.assertNotIn('"resourceType"', chart)

    def test_chart_honors_missing_binary_scope_and_patient_confirmation(self) -> None:
        self.session.patient_confirmed = False
        chart = render_page(self.session, mock_config()).split('<div id="technical">')[0]
        self.assertIn('name="confirm_patient" value="yes" required', chart)
        self.session.patient_confirmed = True
        self.session.granted_scope = "patient/DocumentReference.s"
        self.add_search(RESOURCE_FIXTURES["DocumentReference"][0])
        chart = render_page(self.session, mock_config()).split('<div id="technical">')[0]
        self.assertIn("Attachment access unavailable", chart)
        self.assertNotIn('action="/fetch-binary"', chart)
