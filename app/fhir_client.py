"""Allowlisted SMART discovery and patient-scoped FHIR GET transport."""

from __future__ import annotations

from dataclasses import dataclass
import json
import posixpath
import re
import time
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

import httpx


FHIR_ACCEPT = "application/fhir+json, application/json;q=0.9"
SAFE_RESPONSE_HEADERS = {"content-type", "content-length", "date", "retry-after", "etag"}
SMART_CONFIGURATION_PATH = ".well-known/smart-configuration"
MAX_RESPONSE_BYTES = 8 * 1024 * 1024


class RetrievalLimitError(RuntimeError):
    """A response or session exceeded the viewer's retrieval budget."""


@dataclass(frozen=True)
class DiscoveryResponse:
    url: str
    status: int
    body: Any
    headers: dict[str, str]


def validate_fhir_url(url: str, base_url: str, *, synthetic: bool = False) -> str:
    """Check scheme, origin and FHIR base path before sending a bearer token."""
    base = urlsplit(base_url)
    candidate = urlsplit(url)
    port = 80 if synthetic else 443
    base_origin = (base.scheme, base.hostname, base.port or port)
    candidate_origin = (candidate.scheme, candidate.hostname, candidate.port or port)
    base_path = base.path.rstrip("/")
    if candidate.username or candidate.password or candidate.fragment:
        raise ValueError("FHIR URL must not contain credentials or a fragment.")
    if base.scheme != ("http" if synthetic else "https") or candidate_origin != base_origin:
        raise ValueError("FHIR URL is outside the configured origin.")
    decoded_path = unquote(candidate.path)
    if ("\\" in decoded_path or re.search(r"%(?:2e|2f|5c)", candidate.path, re.IGNORECASE)
            or any(part in {".", ".."} for part in decoded_path.split("/"))):
        raise ValueError("FHIR URL path contains traversal or encoded separators.")
    normalized_path = posixpath.normpath(decoded_path)
    if candidate.path != base_path and not candidate.path.startswith(base_path + "/"):
        raise ValueError("FHIR URL is outside the configured FHIR path.")
    if normalized_path != base_path and not normalized_path.startswith(base_path + "/"):
        raise ValueError("FHIR URL resolves outside the configured FHIR path.")
    return url


def resolve_next_url(current_url: str, next_href: str, base_url: str, *, synthetic: bool = False) -> str:
    if not next_href or len(next_href) > 4096:
        raise ValueError("Invalid Bundle next link.")
    resolved = urljoin(current_url, next_href)
    return validate_fhir_url(resolved, base_url, synthetic=synthetic)


async def _response_body(response: httpx.Response) -> tuple[Any, int]:
    data = bytearray()
    async for chunk in response.aiter_bytes(chunk_size=65536):
        if len(data) + len(chunk) > MAX_RESPONSE_BYTES:
            raise RetrievalLimitError("Response exceeded 8 MiB. Try a smaller page size or skip large attachments.")
        data.extend(chunk)
    if "json" in response.headers.get("content-type", "").lower():
        try:
            return json.loads(data), len(data)
        except (ValueError, RecursionError):
            pass
    return {"_nonJsonResponse": data[:20000].decode("utf-8", errors="replace")}, len(data)


def _safe_headers(headers: httpx.Headers) -> dict[str, str]:
    return {key: value for key, value in headers.items() if key.lower() in SAFE_RESPONSE_HEADERS}


def capture_get(url: str, response: tuple[int, Any, dict[str, str], int, float]) -> dict[str, Any]:
    status, _, headers, size, elapsed = response
    return {"method": "GET", "url": url, "status": status,
            "content_type": headers.get("content-type", "unknown"),
            "elapsed_ms": round(elapsed, 1), "bytes": size, "response_headers": headers}


class HttpGateway:
    """Small HTTPX wrapper. Redirects are disabled to prevent token forwarding."""

    def __init__(self, timeout_seconds: float = 15, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.timeout = httpx.Timeout(timeout_seconds)
        self.transport = transport

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=self.timeout, follow_redirects=False,
                                 trust_env=False, transport=self.transport)

    async def discover(self, base_url: str) -> DiscoveryResponse:
        async with self._client() as client:
            url = f"{base_url.rstrip('/')}/{SMART_CONFIGURATION_PATH}"
            async with client.stream("GET", url, headers={"Accept": "application/json"}) as response:
                if response.status_code != 404:
                    body, _ = await _response_body(response)
                    return DiscoveryResponse(url, response.status_code, body, _safe_headers(response.headers))
            url = f"{base_url.rstrip('/')}/metadata"
            async with client.stream("GET", url, headers={"Accept": FHIR_ACCEPT}) as response:
                body, _ = await _response_body(response)
                return DiscoveryResponse(url, response.status_code, body, _safe_headers(response.headers))

    async def exchange_code(self, token_endpoint: str, form: dict[str, str]) -> tuple[int, Any, dict[str, str]]:
        async with self._client() as client:
            async with client.stream("POST", token_endpoint, data=form,
                                     headers={"Accept": "application/json"}) as response:
                body, _ = await _response_body(response)
                return response.status_code, body, _safe_headers(response.headers)

    async def get(self, url: str, access_token: str, base_url: str) -> tuple[int, Any, dict[str, str], int, float]:
        safe_url = validate_fhir_url(url, base_url)
        started = time.perf_counter()
        async with self._client() as client:
            async with client.stream("GET", safe_url, headers={
                "Accept": FHIR_ACCEPT,
                "Authorization": f"Bearer {access_token}",
            }) as response:
                body, size = await _response_body(response)
        elapsed_ms = (time.perf_counter() - started) * 1000
        return response.status_code, body, _safe_headers(response.headers), size, elapsed_ms
