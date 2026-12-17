from __future__ import annotations

import base64
import hashlib
import unittest
from urllib.parse import parse_qs, urlsplit

from app.smart_auth import (build_authorization_url, create_pkce_pair, create_state,
                            observation_category_grants, patient_scope_allows, redact_mapping, redact_url, smart_scopes,
                            validate_discovery_endpoints)


class SmartAuthorizationTests(unittest.TestCase):
    def test_exact_lab_scope_does_not_grant_unfiltered_access(self):
        grant = "patient/Observation.s?category=http://terminology.hl7.org/CodeSystem/observation-category|laboratory"
        self.assertEqual(observation_category_grants(grant), {"labs": grant.split("=")[1]})
        self.assertEqual(observation_category_grants(grant.replace("|", "%7C")), observation_category_grants(grant))
        self.assertFalse(patient_scope_allows(grant, "Observation", read=False))
        for invalid in (grant + "&date=2025", grant.replace("patient/", "user/"),
                        grant.replace(".s?", ".r?"), grant.replace("laboratory", "unknown"),
                        grant.replace("hl7.org", "example.org")):
            self.assertFalse(observation_category_grants(invalid))

    def test_grants_distinguish_patient_read_search_and_restricted_scopes(self):
        for scope in ("patient/Observation.read", "patient/*.rs", "patient/*.*",
                      "launch/patient patient/Observation.cruds"):
            self.assertTrue(patient_scope_allows(scope, "Observation", read=True))
            self.assertTrue(patient_scope_allows(scope, "Observation", read=False))
        for scope in ("user/Observation.s", "patient/Observation.r", "patient/Observation.write",
                      "patient/Observation.s?category=laboratory", "patient/Condition.s"):
            self.assertFalse(patient_scope_allows(scope, "Observation", read=False))

    def test_pkce_s256_pair_is_valid_and_random(self):
        verifier, challenge = create_pkce_pair()
        expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        self.assertEqual(challenge, expected)
        self.assertGreaterEqual(len(verifier), 43)
        self.assertNotEqual(create_pkce_pair()[0], verifier)

    def test_authorization_request_has_audience_state_pkce_and_read_scopes(self):
        state = create_state()
        verifier, challenge = create_pkce_pair()
        scope = smart_scopes("2")
        url = build_authorization_url(
            "https://fhir.epic.com/interconnect-fhir-oauth/oauth2/authorize",
            "sandbox-public-id", "http://localhost:8765/oauth/callback",
            "https://fhir.epic.com/interconnect-fhir-oauth/api/FHIR/R4",
            scope, state, challenge,
        )
        values = parse_qs(urlsplit(url).query)
        self.assertEqual(values["response_type"], ["code"])
        self.assertEqual(values["aud"], ["https://fhir.epic.com/interconnect-fhir-oauth/api/FHIR/R4"])
        self.assertEqual(values["redirect_uri"], ["http://localhost:8765/oauth/callback"])
        self.assertEqual(values["state"], [state])
        self.assertEqual(values["code_challenge"], [challenge])
        self.assertEqual(values["code_challenge_method"], ["S256"])
        self.assertEqual(values["scope"], ["launch/patient patient/Patient.r patient/Observation.s"])
        self.assertNotIn("write", scope)
        self.assertNotIn("offline_access", scope)
        self.assertNotIn("online_access", scope)
        self.assertNotIn("client_secret", values)
        self.assertTrue(verifier)

    def test_v1_scope_format_is_supported(self):
        self.assertEqual(smart_scopes("1"), "launch/patient patient/Patient.read patient/Observation.read")

    def test_v2_scopes_request_read_and_search_interactions_separately(self):
        self.assertEqual(
            smart_scopes("2", ("Patient", "DocumentReference", "Binary"),
                         read_resources=("Patient", "Binary")),
            "launch/patient patient/Patient.r patient/DocumentReference.s patient/Binary.r",
        )

    def test_discovery_endpoints_must_remain_on_fhir_origin(self):
        base = "https://fhir.epic.com/interconnect-fhir-oauth/api/FHIR/R4"
        metadata = {
            "authorization_endpoint": "https://fhir.epic.com/interconnect-fhir-oauth/oauth2/authorize",
            "token_endpoint": "https://fhir.epic.com/interconnect-fhir-oauth/oauth2/token",
        }
        self.assertEqual(validate_discovery_endpoints(metadata, base),
                         (metadata["authorization_endpoint"], metadata["token_endpoint"]))
        metadata["token_endpoint"] = "https://attacker.invalid/token"
        with self.assertRaises(ValueError):
            validate_discovery_endpoints(metadata, base)

    def test_redaction_hides_oauth_secrets(self):
        safe = redact_mapping({"code": "authorization-code", "code_verifier": "verifier",
                               "access_token": "token", "scope": "patient/Patient.rs"})
        self.assertEqual(safe["access_token"], "[REDACTED]")
        self.assertEqual(safe["code_verifier"], "[REDACTED]")
        self.assertEqual(safe["scope"], "patient/Patient.rs")
        self.assertEqual(redact_url("http://localhost:8765/oauth/callback?code=secret&state=secret"),
                         "http://localhost:8765/oauth/callback?[REDACTED]")


if __name__ == "__main__":
    unittest.main()
