"""Visible SMART authorization helpers: PKCE, discovery, URL building, redaction."""

from __future__ import annotations

import base64
import hashlib
import re
import secrets
from urllib.parse import unquote, urlencode, urlsplit, urlunsplit


OBSERVATION_SYSTEM = "http://terminology.hl7.org/CodeSystem/observation-category"
LAB_CATEGORY = f"{OBSERVATION_SYSTEM}|laboratory"
OBSERVATION_GRANTS = {
    LAB_CATEGORY: "labs",
    f"{OBSERVATION_SYSTEM}|vital-signs": "vitals",
    f"{OBSERVATION_SYSTEM}|social-history": "social-history",
    f"{OBSERVATION_SYSTEM}|survey": "assessments",
}


def create_pkce_pair() -> tuple[str, str]:
    """Return a random verifier and its RFC 7636 S256 challenge."""
    verifier = secrets.token_urlsafe(64)
    return verifier, pkce_challenge(verifier)


def pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def create_state() -> str:
    return secrets.token_urlsafe(32)


def smart_scopes(version: str, resources: tuple[str, ...] = ("Patient", "Observation"),
                 read_resources: tuple[str, ...] = ("Patient",),
                 search_resources: tuple[str, ...] | None = None) -> str:
    """Build read-only patient scopes with only the interaction needed per type."""
    if version == "2":
        search_set = (set(search_resources) if search_resources is not None
                      else set(resources) - set(read_resources))
        scoped_items = []
        for resource in resources:
            can_read = resource in read_resources
            can_search = resource in search_set
            if not can_read and not can_search:
                continue
            permission = "rs" if can_read and can_search else "r" if can_read else "s"
            scoped_items.append(f"patient/{resource}.{permission}")
        scoped = " ".join(scoped_items)
    elif version == "1":
        scoped = " ".join(f"patient/{resource}.read" for resource in resources)
    else:
        raise ValueError("SMART scope version must be '1' or '2'.")
    return f"launch/patient {scoped}"


def patient_scope_allows(scopes: str, resource: str, *, read: bool) -> bool:
    """Match unfiltered SMART patient scopes for a read or search interaction."""
    interaction = "r" if read else "s"
    for scope in scopes.split():
        target, _, permissions = scope.partition(".")
        if target not in {f"patient/{resource}", "patient/*"}:
            continue
        if permissions in {"read", "*"}:
            return True
        if re.fullmatch(r"c?r?u?d?s?", permissions) and interaction in permissions:
            return True
    return False


def observation_category_grants(scopes: str) -> dict[str, str]:
    """Map exact SMART category grants to presets. Reject additional filters."""
    grants = {}
    for scope in scopes.split():
        permission, _, query = scope.partition("?")
        if permission not in {"patient/Observation.s", "patient/Observation.rs"}:
            continue
        if query.startswith("category="):
            category = unquote(query.removeprefix("category="))
            if category in OBSERVATION_GRANTS:
                grants[OBSERVATION_GRANTS[category]] = category
    return grants


def build_authorization_url(authorization_endpoint: str, client_id: str,
                            redirect_uri: str, fhir_base_url: str,
                            scope: str, state: str, challenge: str,
                            allow_loopback_http: bool = False) -> str:
    parsed = urlsplit(authorization_endpoint)
    loopback_http = (allow_loopback_http and parsed.scheme == "http"
                     and parsed.hostname in {"localhost", "127.0.0.1", "::1"})
    if (parsed.scheme != "https" and not loopback_http) or not parsed.hostname:
        raise ValueError("Authorization endpoint must use HTTPS.")
    query = urlencode({
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": scope,
        "state": state,
        "aud": fhir_base_url.rstrip("/"),
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, query, ""))


def validate_discovery_endpoints(metadata: dict[str, object], fhir_base_url: str) -> tuple[str, str]:
    """Accept only HTTPS auth/token endpoints on the configured FHIR origin."""
    base = urlsplit(fhir_base_url)
    approved_origin = (base.scheme, base.hostname, base.port or 443)
    endpoints: list[str] = []
    for field in ("authorization_endpoint", "token_endpoint"):
        value = metadata.get(field)
        if not isinstance(value, str):
            raise ValueError(f"SMART discovery is missing {field}.")
        candidate = urlsplit(value)
        origin = (candidate.scheme, candidate.hostname, candidate.port or 443)
        if candidate.scheme != "https" or origin != approved_origin or candidate.username or candidate.password:
            raise ValueError(f"Discovered {field} is outside the configured FHIR origin.")
        if candidate.query or candidate.fragment:
            raise ValueError(f"Discovered {field} cannot include a query or fragment.")
        endpoints.append(value)
    return endpoints[0], endpoints[1]


SENSITIVE_KEYS = {
    "access_token", "refresh_token", "id_token", "code", "code_verifier",
    "state", "authorization", "cookie", "set-cookie", "client_secret",
}


def redact_mapping(values: dict[str, object]) -> dict[str, object]:
    return {
        key: "[REDACTED]" if key.lower() in SENSITIVE_KEYS else value
        for key, value in values.items()
    }


def redact_url(url: str) -> str:
    """Remove callback query values and sensitive query parameters."""
    parsed = urlsplit(url)
    if any(key.lower() in {"code", "state", "access_token", "id_token"}
           for key in (part.split("=", 1)[0] for part in parsed.query.split("&") if part)):
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "[REDACTED]", ""))
    return url
