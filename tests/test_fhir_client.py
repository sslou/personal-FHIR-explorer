from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

import httpx

from app.fhir_client import HttpGateway, RetrievalLimitError, resolve_next_url, validate_fhir_url


BASE = "https://fhir.epic.com/interconnect-fhir-oauth/api/FHIR/R4"


class FhirUrlTests(unittest.TestCase):
    def test_large_response_stops_before_json_parsing(self) -> None:
        gateway = HttpGateway(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"data": "x" * 64})))
        with patch("app.fhir_client.MAX_RESPONSE_BYTES", 32), self.assertRaises(RetrievalLimitError):
            asyncio.run(gateway.get(f"{BASE}/Observation", "fixture", BASE))

    def test_accepts_only_same_origin_inside_fhir_base_path(self):
        allowed = f"{BASE}/Observation?patient=synthetic-001"
        self.assertEqual(validate_fhir_url(allowed, BASE), allowed)
        with self.assertRaises(ValueError):
            validate_fhir_url("https://other.example/Observation", BASE)
        with self.assertRaises(ValueError):
            validate_fhir_url("https://fhir.epic.com/interconnect-fhir-oauth/Patient/1", BASE)
        with self.assertRaises(ValueError):
            validate_fhir_url(f"{BASE}/Patient/1#fragment", BASE)
        with self.assertRaises(ValueError):
            validate_fhir_url(f"{BASE}/../Binary/1", BASE)
        with self.assertRaises(ValueError):
            validate_fhir_url(f"{BASE}/%2e%2e/Binary/1", BASE)

    def test_next_url_is_resolved_then_validated(self):
        current = f"{BASE}/Observation?patient=synthetic-001"
        next_url = resolve_next_url(current, "?patient=synthetic-001&page=2", BASE)
        self.assertEqual(next_url, f"{BASE}/Observation?patient=synthetic-001&page=2")
        with self.assertRaises(ValueError):
            resolve_next_url(current, "https://attacker.invalid/Observation?page=2", BASE)

    def test_discovery_reports_the_actual_fallback_url_on_error(self):
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            status = 404 if len(calls) == 1 else 503
            return httpx.Response(status, json={"resourceType": "OperationOutcome"})

        gateway = HttpGateway(transport=httpx.MockTransport(handler))
        result = asyncio.run(gateway.discover(BASE))
        self.assertEqual(calls, [f"{BASE}/.well-known/smart-configuration", f"{BASE}/metadata"])
        self.assertEqual(result.url, f"{BASE}/metadata")
        self.assertEqual(result.status, 503)


    def test_redirect_response_does_not_forward_bearer_token(self):
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(302, headers={"Location": "https://attacker.invalid/collect"})

        gateway = HttpGateway(transport=httpx.MockTransport(handler))
        status, _body, _headers, _size, _elapsed = asyncio.run(
            gateway.get(f"{BASE}/Patient/synthetic-001", "synthetic-token", BASE))
        self.assertEqual(status, 302)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].url.host, "fhir.epic.com")
        self.assertEqual(calls[0].headers["authorization"], "Bearer synthetic-token")

    def test_wrong_origin_is_rejected_before_transport(self):
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(200, json={})

        gateway = HttpGateway(transport=httpx.MockTransport(handler))
        with self.assertRaises(ValueError):
            asyncio.run(gateway.get("https://attacker.invalid/Observation", "token", BASE))
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
