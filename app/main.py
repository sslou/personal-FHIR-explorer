"""Loopback-only SMART on FHIR explorer with explicit production server selection."""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import datetime
import hmac
import re
from pathlib import Path
import time
from typing import Any
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit
import webbrowser

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from .chart import render_chart_browser
from .config import AppConfig, LOOPBACK_HOSTS, PRODUCTION_DISABLED, load_production_config, load_config
from .export import delete_export, list_exports, load_export, saved_exports, write_export
from .fhir_client import DiscoveryResponse, HttpGateway, RetrievalLimitError, SMART_CONFIGURATION_PATH, capture_get
from .mock_data import MOCK_TOKEN_ENDPOINT, MockGateway
from .presets import (ALL_AUTHORIZED_PRESET_KEY, ALL_SELECTED_PRESET_KEY, API_OPTIONS, COMPARE_OBSERVATIONS_PRESET_KEY,
                      DEFAULT_API_OPTIONS, DEFAULT_OBSERVATION_PRESET, DEFAULT_SANDBOX_API_OPTIONS,
                      MAX_BATCH_ATTACHMENTS, PRESETS, api_keys_for_resource, make_fhir_url,
                      observation_category_presets, observation_comparison_presets,
                      preset_is_available, resources_for_api_options, selected_query_presets, valid_patient_id)
from .queries import FhirQueries, linked_attachments, linked_specimen_ids
from .records import collect_records
from .session_store import BrowserSession, PendingAuthorization, QueryResult, RetrievalProgress, SessionStore
from .sandbox_patients import SANDBOX_TEST_PATIENTS
from .smart_auth import (build_authorization_url, create_pkce_pair, create_state, redact_mapping,
                         patient_scope_allows, smart_scopes, validate_discovery_endpoints)
from .views import render_epic_authorization, render_mock_authorization, render_page


COOKIE_NAME = "personal_fhir_session"
STATIC_DIR = Path(__file__).with_name("static")
APP_TITLE = "Personal FHIR Explorer"
MAX_FORM_BYTES = 16_384


@dataclass(frozen=True)
class _ModeRuntime:
    config: AppConfig
    gateway: Any
    queries: FhirQueries


def _notice(message: str) -> RedirectResponse:
    return RedirectResponse("/?" + urlencode({"notice": message}), status_code=303)


def _origin_tuple(uri: str) -> tuple[str, str, int]:
    parsed = urlsplit(uri)
    if parsed.username is not None or parsed.path or parsed.query or parsed.fragment:
        raise ValueError("Expected an origin.")
    port = parsed.port
    if port is None:
        port = 443 if parsed.scheme == "https" else 80
    return parsed.scheme, parsed.hostname or "", port


def _token_metadata(value: Any) -> dict[str, Any]:
    """Return only display-safe token response metadata, never credentials."""
    if not isinstance(value, dict):
        return {"response": "non-JSON or unexpected response"}
    result: dict[str, Any] = {}
    for key in ("token_type", "expires_in", "scope", "patient"):
        if isinstance(value.get(key), (str, int, float)):
            result[key] = value[key]
    result["access_token"] = "[REDACTED]" if "access_token" in value else "missing"
    if "refresh_token" in value:
        result["refresh_token"] = "[REDACTED]"
    if "id_token" in value:
        result["id_token"] = "[REDACTED]"
    return result


def _raw_form(request_body: bytearray, content_type: str) -> dict[str, str]:
    if content_type.split(";", 1)[0].strip().lower() != "application/x-www-form-urlencoded":
        raise ValueError("Expected a form POST.")
    parsed = parse_qs(request_body.decode("utf-8", errors="strict"), keep_blank_values=True,
                      max_num_fields=100)
    return {key: values[-1] for key, values in parsed.items()}


async def _form(request: Request) -> dict[str, str]:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_FORM_BYTES:
            raise ValueError("Form is too large.")
        body.extend(chunk)
    return _raw_form(body, request.headers.get("content-type", ""))


def _get_session(request: Request, store: SessionStore) -> BrowserSession | None:
    return store.get(request.cookies.get(COOKIE_NAME))


def _cookie(response: Response, session: BrowserSession, redirect_uri: str) -> None:
    response.set_cookie(COOKIE_NAME, session.session_id, httponly=True, secure=urlsplit(redirect_uri).scheme == "https",
                        samesite="lax", path="/", max_age=3600)


def _same_token(value: str, expected: str) -> bool:
    return hmac.compare_digest(value.encode("utf-8"), expected.encode("utf-8"))


def _validate_csrf(form: dict[str, str], session: BrowserSession | None) -> BrowserSession:
    if session is None or not _same_token(form.get("csrf", ""), session.csrf_token):
        raise PermissionError("The local form token is missing or expired. Reload the app and try again.")
    return session


def _has_live_token(session: BrowserSession) -> bool:
    if not session.access_token:
        return False
    if session.token_expires_at is not None and session.token_expires_at <= time.time():
        session.clear_token()
        session.add_event("Reauthorization required", "The access token expired in this local session.")
        return False
    return True


def _preset_permission_notice(session: BrowserSession, preset_key: str) -> str | None:
    """Require the matching Epic API variant when this session has a selection."""
    preset = PRESETS[preset_key]
    if not session.has_search_scope(preset_key):
        if preset.resource_type == "Observation" and session.restricted_observations:
            return "Epic granted specific Observation categories only."
        return f"Search permission was not granted for {preset.resource_type}. Reconnect to request access."
    if preset_is_available(preset_key, session.enabled_api_variants,
                           selection_made=session.api_selection_made):
        return None
    if preset.api_key is None:
        return "Select an Observation API variant in the API checklist, then reconnect."
    if preset.api_key == "scheduled_surgeries":
        return ("Scheduled surgeries need Appointment.Search (Scheduled Surgeries) (R4) on the client ID. "
                "It is not auto-distributed; ask the health system to enable it, select it in the API checklist, and reconnect.")
    return f"This request uses {API_OPTIONS[preset.api_key].label}. Add that API to the Epic client ID, select it in the checklist, and reconnect."


def _make_app(default: _ModeRuntime, modes: dict[str, _ModeRuntime], store: SessionStore,
              *, sandbox_issue: str | None, open_browser_on_start: bool = False,
              strict_loopback: bool = True) -> FastAPI:
    local_origin = default.config.local_origin
    local_root = f"{local_origin}/"
    local_scheme, local_host, local_port = _origin_tuple(local_origin)

    @asynccontextmanager
    async def lifespan(_application):
        if open_browser_on_start:
            webbrowser.open(local_root)
        yield

    application = FastAPI(title=APP_TITLE, docs_url=None, redoc_url=None, openapi_url=None,
                          lifespan=lifespan)
    application.state.config = default.config
    application.state.gateway = default.gateway
    application.state.sessions = store

    application.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    binary_api_keys = api_keys_for_resource("Binary")
    document_api_keys = api_keys_for_resource("DocumentReference")

    @application.middleware("http")
    async def local_security(request: Request, call_next):
        try:
            scheme, host, port = _origin_tuple(f"{request.scope['scheme']}://{request.headers.get('host', '')}")
        except ValueError:
            scheme, host, port = "", "", 0
        if strict_loopback and (scheme != local_scheme or host not in LOOPBACK_HOSTS or port != local_port):
            response = Response("Configured loopback address required.", status_code=400)
        elif strict_loopback and host != local_host:
            if request.scope["path"] == "/" and request.method == "GET":
                response = RedirectResponse(local_root, status_code=303)
            else:
                response = Response("Use the app's configured loopback hostname.", status_code=400)
        else:
            response = None
        origin = request.headers.get("origin")
        if origin and response is None:
            try:
                origin_allowed = _origin_tuple(origin) == (local_scheme, local_host, local_port)
            except ValueError:
                origin_allowed = False
            if not origin_allowed:
                # Keep the loopback-only origin check strict, but tell the user
                # which address the browser submitted when it is unexpected.
                received_origin = origin[:200]
                response = Response(
                    "Cross-origin requests are not allowed. Open this app directly at "
                    f"{local_root} and retry. Received Origin: {received_origin}",
                    status_code=403,
                )
        if response is None:
            session = _get_session(request, store)
            if session and session.mode == "production":
                config = session.production_config
                if config is None:
                    return Response("Select Production Server again.", status_code=400)
                gateway = HttpGateway(config.request_timeout_seconds)
                request.state.runtime = _ModeRuntime(config, gateway, FhirQueries(config, gateway))
            else:
                request.state.runtime = modes.get(session.mode or "", default) if session else default
            # Stop only sets a flag. It must not wait behind the batch holding the lock.
            if (session and session.mode == "saved"
                    and request.url.path not in {"/", "/disconnect", "/mode", "/open-export"}
                    and not request.url.path.startswith("/static/")):
                response = Response("Close the saved export first.", status_code=409)
            elif session and session.retrieval and request.method == "POST" and request.url.path != "/retrieval/stop":
                response = Response("Stop retrieval before starting another action.", status_code=409)
            elif session and request.url.path != "/retrieval/stop" and (
                    request.method == "POST" or request.url.path == "/oauth/callback"):
                async with session.mutation_lock:
                    response = await call_next(request)
            else:
                response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
        # `no-referrer` also makes some browsers send Origin: null on HTML form
        # POSTs. Same-origin keeps full referrers local, omits them cross-site,
        # and lets the Origin check distinguish our own forms normally.
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        return response

    @application.exception_handler(PermissionError)
    async def csrf_error(_request: Request, _exception: PermissionError):
        return Response("Local form validation failed. Reload the page and try again.", status_code=403)

    @application.exception_handler(RetrievalLimitError)
    async def retrieval_limit(request: Request, error: RetrievalLimitError):
        session = _get_session(request, store)
        if session:
            session.add_event("Retrieval stopped", str(error))
            if not session.patient:
                session.clear_token()
        return _notice(str(error))

    @application.exception_handler(ValueError)
    async def invalid_request(_request: Request, _exception: ValueError):
        return Response("The request was invalid. Review the form and try again.", status_code=400)

    @application.get("/retrieval")
    async def retrieval_status(request: Request, chart: bool = False, since: int = -1) -> Response:
        session = _get_session(request, store)
        if not session or not _same_token(request.headers.get("X-CSRF-Token", ""), session.csrf_token):
            return Response(status_code=403)
        progress = session.retrieval
        if not session.patient_confirmed or not progress:
            return JSONResponse({"active": False})
        records = [r for r in collect_records(session.queries) if r.resource.get("resourceType") != "Binary"]
        links = {url for q in session.queries if q.resource_type == "DocumentReference"
                 for url in linked_attachments(q)}
        data: dict[str, Any] = {
            "active": True, "run": progress.run_id, "stopping": progress.stopping,
            "current": progress.current, "processed": progress.processed, "groups": progress.groups,
            "pages": progress.pages, "elapsed": int(time.monotonic() - progress.started),
            "records": len(records), "attachments": len(session.loaded_attachments),
            "links": len(links), "bytes": session.response_bytes, "requests": session.response_count,
        }
        if chart and records and since != session.response_count:
            can_read = bool(binary_api_keys.intersection(session.enabled_api_variants))
            data["chart"] = render_chart_browser(records, session, can_read)
        return JSONResponse(data)

    @application.post("/retrieval/stop")
    async def stop_retrieval(request: Request) -> Response:
        form = await _form(request)
        session = _validate_csrf(form, _get_session(request, store))
        progress = session.retrieval
        if not progress or form.get("run") != progress.run_id:
            return Response(status_code=409)
        progress.stopping = True
        return Response(status_code=204)

    @application.get("/", response_class=HTMLResponse)
    async def home(request: Request):
        config = request.state.runtime.config
        session = _get_session(request, store)
        response: HTMLResponse
        if session is None:
            session = store.create(mode=config.mode)
        notice = request.query_params.get("notice", "")[:350]
        paths = []
        if session.patient_id and session.patient_confirmed:
            try:
                paths = [(path.name, str(path)) for path in list_exports(
                    mode=config.mode, base_url=config.active.fhir_base_url,
                    patient_id=session.patient_id,
                )]
            except OSError:
                notice = notice or "The app could not list the local exports."
        snapshots = None
        if session.mode == "saved" and session.saved_manifest is None:
            try:
                snapshots = [(folder.name, folder.parents[2].name,
                              datetime.fromtimestamp(folder.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"))
                             for folder in saved_exports()]
            except (OSError, ValueError, OverflowError):
                snapshots = []
                notice = "The app could not list the local exports."
        try:
            response = HTMLResponse(render_page(session, config, notice, paths, sandbox_issue=sandbox_issue,
                                                snapshots=snapshots))
        except (ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError, RecursionError):
            if session.saved_manifest is None:
                raise
            store.delete(session.session_id)
            return _notice("Could not display this export. Check the saved files.")
        if request.cookies.get(COOKIE_NAME) != session.session_id:
            _cookie(response, session, config.active.redirect_uri)
        return response

    @application.post("/open-export")
    async def open_export(request: Request):
        form = await _form(request)
        session = _validate_csrf(form, _get_session(request, store))
        if session.patient_id or session.pending or session.access_token:
            return Response("Disconnect before opening a saved export.", status_code=409)
        snapshot = store.create(mode="saved")
        try:
            load_export(form.get("export_id", ""), snapshot)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError, RecursionError):
            store.delete(snapshot.session_id)
            return _notice("Could not open this export. Check that the saved files are complete and unchanged.")
        store.delete(session.session_id)
        response = RedirectResponse("/", status_code=303)
        _cookie(response, snapshot, default.config.active.redirect_uri)
        return response

    @application.post("/mode")
    async def switch_mode(request: Request):
        form = await _form(request)
        session = _validate_csrf(form, _get_session(request, store))
        target = form.get("mode", "")
        if target == (session.mode or request.state.runtime.config.mode) and not session.saved_manifest:
            return RedirectResponse("/", status_code=303)
        if target == "saved":
            target_config = default.config
            mode_label = "Saved Exports"
        elif target == "production":
            try:
                target_config = load_production_config(default.config)
            except (OSError, UnicodeError):
                return _notice("Cannot read the production settings file. Check permissions and UTF-8 encoding.")
            except ValueError as exc:
                return _notice(str(exc))
            mode_label = "Production Server"
        elif target in modes:
            target_config = modes[target].config
            mode_label = "Epic Sandbox" if target == "sandbox" else "Offline Simulation"
        elif target == "sandbox":
            return _notice("Epic Sandbox needs configuration before you can switch to it.")
        else:
            return Response("Unknown data source.", status_code=400)

        session.clear_connection()
        store.delete(session.session_id)
        session = store.create(mode=target)
        if target == "production":
            session.production_config = target_config
        response = (RedirectResponse("/", status_code=303) if target == "saved" else
                    _notice(f"Switched to {mode_label}. Connect to start a new session."))
        _cookie(response, session, target_config.active.redirect_uri)
        return response

    async def load_discovery(session: BrowserSession, runtime: _ModeRuntime) -> tuple[str, str] | None:
        config = runtime.config
        base = config.active.fhir_base_url
        try:
            response = await runtime.gateway.discover(base)
        except httpx.RequestError:
            response = DiscoveryResponse(f"{base.rstrip('/')}/{SMART_CONFIGURATION_PATH}", 0,
                                         {"error": "network request failed"}, {})
        session.discovery = response.body
        session.discovery_request = {
            "method": "GET",
            "url": response.url,
            "status": response.status,
            "content_type": response.headers.get("content-type", "unknown"),
            "response_headers": response.headers,
        }
        target = "FHIR metadata" if response.url.endswith("/metadata") else "SMART discovery"
        session.add_event(target, f"GET {target} returned HTTP {response.status}.", status=response.status)
        if response.status != 200:
            session.add_event("Discovery error", "Could not load usable server metadata.")
            return None
        if not isinstance(response.body, dict) or "_nonJsonResponse" in response.body:
            session.add_event("Discovery error", "The server did not return a JSON metadata object.")
            return None
        if response.body.get("resourceType") == "CapabilityStatement":
            session.add_event("Discovery fallback", "SMART configuration was unavailable. Displayed FHIR metadata.")
            return None
        if not config.is_mock:
            endpoints = validate_discovery_endpoints(response.body, base)
            if config.mode == "production":
                issuer = base.removesuffix("/api/FHIR/R4") + "/oauth2"
                if endpoints != (issuer + "/authorize", issuer + "/token") or response.body.get("issuer") != issuer:
                    raise ValueError("Discovery did not match the production issuer and OAuth endpoints.")
                methods = response.body.get("code_challenge_methods_supported")
                if not isinstance(methods, list) or "S256" not in methods:
                    raise ValueError("The production server did not advertise S256 PKCE.")
            return endpoints

        authorization_endpoint = f"{local_origin}/mock/authorize"
        if (response.body.get("authorization_endpoint") != authorization_endpoint
                or response.body.get("token_endpoint") != MOCK_TOKEN_ENDPOINT):
            raise ValueError("Unexpected synthetic authorization or token endpoint.")
        return authorization_endpoint, MOCK_TOKEN_ENDPOINT

    @application.post("/discover")
    async def discover(request: Request):
        form = await _form(request)
        session = _validate_csrf(form, _get_session(request, store))
        try:
            endpoints = await load_discovery(session, request.state.runtime)
        except ValueError as exc:
            session.add_event("Discovery validation failed", str(exc))
            endpoints = None
        if endpoints is None:
            return _notice("No usable SMART authorization configuration. See the event trace for details.")
        session.add_event("Discovery validation", "Authorization and token endpoints validated.")
        if request.state.runtime.config.mode == "sandbox":
            return _notice("SMART metadata validated. Select Connect to Epic sandbox to sign in.")
        if request.state.runtime.config.mode == "production":
            return _notice("SMART metadata validated for the production server. Connect to MyChart to sign in.")
        return _notice("SMART metadata loaded for inspection.")

    @application.post("/connect")
    async def connect(request: Request):
        form = await _form(request)
        session = _validate_csrf(form, _get_session(request, store))
        runtime = request.state.runtime
        config = runtime.config
        expected_patient_id = None
        if config.mode == "production":
            if form.get("accept_production_terms") != "yes":
                return _notice("Agree to the Terms of Use and Privacy Policy and confirm access to real records before signing in.")
            if any(form.get(f"api_{key}") == "yes" and key not in DEFAULT_SANDBOX_API_OPTIONS
                   for key in API_OPTIONS):
                return _notice("Choose only APIs from the personal registration.")
        if config.mode == "sandbox":
            expected_patient_id = form.get("sandbox_test_patient_id", "")
            if expected_patient_id not in SANDBOX_TEST_PATIENTS:
                return _notice("Choose an Epic sandbox test patient before connecting.")

        try:
            endpoints = await load_discovery(session, runtime)
        except ValueError as exc:
            session.add_event("Connection stopped", f"Endpoint validation failed: {exc}")
            return _notice("SMART authorization endpoints could not be validated. See the event trace for details.")
        if endpoints is None:
            return _notice("SMART discovery did not return an authorization configuration.")
        authorization_endpoint, token_endpoint = endpoints
        base = config.active.fhir_base_url

        if form.get("api_selection") == "custom":
            selected_api_variants = [key for key in API_OPTIONS if form.get(f"api_{key}") == "yes"]
        else:
            selected_api_variants = list(DEFAULT_SANDBOX_API_OPTIONS if config.mode == "sandbox"
                                          else DEFAULT_API_OPTIONS)
        requested_resources = resources_for_api_options(selected_api_variants)
        selected_options = [API_OPTIONS[key] for key in selected_api_variants]
        read_resources = ("Patient", *(option.resource_type for option in selected_options if option.is_read))
        search_resources = tuple(option.resource_type for option in selected_options if not option.is_read)
        scope = smart_scopes(config.active.smart_scope_version, requested_resources,
                             read_resources=read_resources, search_resources=search_resources)
        state = create_state()
        verifier, challenge = create_pkce_pair()
        redirect_uri = config.active.redirect_uri
        # A new authorization attempt starts a clean patient context so resources
        # from a prior connection cannot be mixed with a newly authorized patient.
        session.clear_connection()
        session.selected_api_variants = selected_api_variants
        session.api_selection_made = True
        session.api_choices_configured = True
        session.selected_sandbox_test_patient_id = expected_patient_id
        session.pending = PendingAuthorization(state, verifier, challenge, redirect_uri, scope,
                                               token_endpoint,
                                               expected_patient_id=expected_patient_id)
        session.requested_scope = scope
        authorize_url = build_authorization_url(
            authorization_endpoint, config.active.client_id, redirect_uri, base, scope, state,
            challenge, allow_loopback_http=config.is_mock,
        )
        session.last_authorization_request = redact_mapping(dict(parse_qsl(urlsplit(authorize_url).query)))
        if config.mode == "production":
            session.last_authorization_request["client_id"] = "[REDACTED]"
        session.add_event("Authorization request", "Built standalone authorization-code request with state and PKCE S256.")
        if config.is_mock:
            return RedirectResponse(authorize_url, status_code=303)
        # Finish the form submission locally so form-action 'self' can stay in
        # place while the browser starts a separate navigation to Epic.
        return HTMLResponse(render_epic_authorization(authorize_url, production=config.mode == "production"))

    def mock_parameters(session: BrowserSession) -> dict[str, object]:
        return {key: value for key, value in (session.last_authorization_request or {}).items()
                if key != "state"}

    @application.get("/mock/authorize", response_class=HTMLResponse)
    async def mock_authorize(request: Request):
        if not request.state.runtime.config.is_mock:
            return Response("Not found.", status_code=404)
        session = _get_session(request, store)
        pending = session.pending if session else None
        received_state = request.query_params.get("state", "")
        if not pending or pending.expired or not _same_token(received_state, pending.state):
            return HTMLResponse("<h1>Authorization request expired or invalid.</h1>", status_code=400)
        parameters = mock_parameters(session)
        if any(request.query_params.getlist(key) != [value] for key, value in parameters.items()):
            return HTMLResponse("<h1>Authorization request parameters did not match the pending request.</h1>", status_code=400)
        return HTMLResponse(render_mock_authorization(parameters, session.csrf_token))

    @application.post("/mock/authorize/approve")
    async def mock_approve(request: Request):
        runtime = request.state.runtime
        config, gateway = runtime.config, runtime.gateway
        if not config.is_mock:
            return Response("Not found.", status_code=404)
        form = await _form(request)
        session = _validate_csrf(form, _get_session(request, store))
        pending = session.pending
        if not pending or pending.expired:
            return Response("Authorization request expired or invalid.", status_code=400)
        if any(form.get(key) != value for key, value in mock_parameters(session).items()):
            return Response("Authorization request validation failed.", status_code=400)
        if not isinstance(gateway, MockGateway):
            return Response("Synthetic authorization is unavailable.", status_code=400)
        callback_url = gateway.approve(pending, config.mock.client_id)
        session.add_event("Synthetic consent", "The local mock approved the selected API scopes for a synthetic patient; no real login occurred.")
        return RedirectResponse(callback_url, status_code=303)

    @application.get("/oauth/callback")
    async def oauth_callback(request: Request):
        runtime = request.state.runtime
        config, gateway = runtime.config, runtime.gateway
        session = _get_session(request, store)
        pending = session.pending if session else None
        returned_state = request.query_params.get("state", "")
        if not pending:
            if session:
                session.add_event("Callback state validation", "Failed; no pending authorization exists, and code was ignored.")
            return _notice("Authorization callback state was invalid or expired.")
        if pending.expired:
            session.add_event("Callback state validation", "Failed; pending state expired, and code was ignored.")
            session.pending = None
            return _notice("Authorization callback state was invalid or expired.")
        if not returned_state or not _same_token(returned_state, pending.state):
            session.add_event("Callback state validation", "Failed; code was ignored and the pending authorization was preserved.")
            return _notice("Authorization callback state was invalid or expired.")
        # Consume state before processing any code or error so callback replay fails.
        session.pending = None
        session.add_event("Callback state validation", "Succeeded; one-time state consumed.")
        oauth_error = request.query_params.get("error")
        if oauth_error:
            session.add_event("Authorization response", "The authorization server returned an error; no code was exchanged.")
            return _notice("Authorization was not completed.")
        code = request.query_params.get("code", "")
        if not code or len(code) > 4096:
            session.add_event("Authorization response", "No usable authorization code was returned.")
            return _notice("No authorization code was returned.")

        token_form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": pending.redirect_uri,
            "client_id": config.active.client_id,
            "code_verifier": pending.verifier,
        }
        session.last_token_request = {
            "method": "POST",
            "endpoint": pending.token_endpoint,
            "form_fields": redact_mapping({**token_form, "client_id": "[REDACTED]"}),
        }
        session.add_event("Token exchange request", "POST form fields: grant_type, code [redacted], redirect_uri, client_id, code_verifier [redacted]. No client secret.")
        try:
            status, token_response, response_headers = await gateway.exchange_code(pending.token_endpoint, token_form)
        except httpx.RequestError:
            session.add_event("Token exchange", "The token request failed before a response was received.")
            return _notice("Token exchange failed to reach the server.")
        session.last_token_response = _token_metadata(token_response)
        session.add_event("Token exchange response", f"HTTP {status}; token value redacted; content type {response_headers.get('content-type', 'unknown')}.", status=status)
        if status < 200 or status >= 300 or not isinstance(token_response, dict):
            session.add_event("Connection stopped", "Token exchange did not return a valid token response.")
            return _notice(f"Token exchange failed with HTTP {status}.")
        access_token = token_response.get("access_token")
        patient_id = token_response.get("patient")
        token_type = str(token_response.get("token_type", ""))
        if (not isinstance(access_token, str) or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", access_token)
                or token_type.lower() != "bearer" or not isinstance(patient_id, str) or not patient_id):
            session.add_event("Connection stopped", "Token response lacked a bearer token or patient context.")
            return _notice("Token response did not include bearer token and patient context.")
        if not valid_patient_id(patient_id):
            session.add_event("Connection stopped", "Patient context was malformed.")
            return _notice("Patient context was invalid.")

        if pending.expected_patient_id and patient_id != pending.expected_patient_id:
            expected_name = SANDBOX_TEST_PATIENTS[pending.expected_patient_id]["name"]
            session.add_event("Sandbox patient selection mismatch",
                              f"Epic authorized a different test patient than {expected_name}; token was discarded before Patient.read.")
            return _notice("The Epic account did not match the selected test patient. Reconnect with the matching account.")

        granted_scope = token_response.get("scope", pending.requested_scope)
        if not isinstance(granted_scope, str) or not patient_scope_allows(granted_scope, "Patient", read=True):
            session.add_event("Connection stopped", "Patient read permission was not granted.")
            return _notice("Patient read permission was not granted. Reconnect to request access.")
        if "scope" not in token_response:
            session.add_event("Token scope", "The server omitted scope. Using the requested scopes.")
        session.access_token = access_token
        session.token_type = token_type
        session.granted_scope = granted_scope
        expires_value = token_response.get("expires_in")
        if expires_value is None:
            session.token_expires_at = None
        else:
            try:
                session.token_expires_at = time.time() + max(0, int(expires_value))
            except (TypeError, ValueError, OverflowError):
                session.token_expires_at = time.time()
        session.patient_id = patient_id
        session.add_event("Patient context", "Received patient context from token response; not inferred from account data.")
        if not _has_live_token(session):
            return _notice("The returned access token was already expired. Connect again.")

        base = config.active.fhir_base_url
        patient_url = make_fhir_url(base, patient_id, "patient")
        try:
            response = await gateway.get(patient_url, access_token, base)
        except httpx.RequestError:
            session.clear_token()
            session.add_event("Patient.read", "Request failed before a FHIR response was received.")
            return _notice("Patient read failed before a response.")
        status, patient_body, *_ = response
        session.patient_request = capture_get(patient_url, response)
        session.record_request(session.patient_request)
        session.add_event("Patient.read", f"GET Patient/[authorized context] returned HTTP {status}.", status=status)
        response_type = patient_body.get("resourceType") if isinstance(patient_body, dict) else None
        patient_matches = (status == 200 and response_type == "Patient"
                           and patient_body.get("id") == patient_id)
        if patient_matches or response_type in (None, "OperationOutcome"):
            session.patient_response = patient_body
        if status == 401:
            session.clear_token()
            session.add_event("Reauthorization required", "The FHIR server rejected the token during Patient.read.")
            return _notice("Patient.read returned 401. Connect again to reauthorize.")
        if patient_matches:
            session.patient = patient_body
            session.add_event("Patient context confirmed", "The Patient resource ID matched the token response context.")
        else:
            session.add_event("Patient context not confirmed", "The Patient response was an error or its resource ID did not match token context.")
            session.last_token_response = {**(session.last_token_response or {}), "patient_read_status": status,
                                           "patient_response_type": response_type or "non-FHIR"}
            session.clear_token()
            return _notice("Patient context could not be confirmed. Inspect the request details.")

        return _notice("Patient.read matched token context. Review the patient and confirm before searching.")

    @application.post("/oauth/callback")
    async def oauth_callback_post(request: Request):
        # Epic SMART callbacks use GET. Reject POST bodies rather than accepting alternate code paths.
        return Response("Callback must use GET.", status_code=405)

    @application.post("/query")
    async def query(request: Request):
        form = await _form(request)
        session = _validate_csrf(form, _get_session(request, store))
        runtime = request.state.runtime
        config, fhir_queries = runtime.config, runtime.queries
        if not session.patient or not session.patient_id or not _has_live_token(session):
            return _notice("Confirm an authorized Patient resource before searching.")
        if not session.patient_confirmed:
            if form.get("confirm_patient") != "yes":
                return _notice("Review the Patient.read result and confirm it is the intended patient before searching.")
            session.patient_confirmed = True
            session.add_event("Patient confirmation", "The user confirmed the displayed patient before a search.")
        preset_key = form.get("preset", ALL_SELECTED_PRESET_KEY)
        count = form.get("count", "50")
        if not (count.isascii() and count.isdecimal() and len(count) <= 3 and 1 <= int(count) <= 200):
            return _notice("Page size must be between 1 and 200.")
        count = str(min(int(count), config.max_records))

        enabled = session.enabled_api_variants
        if preset_key == COMPARE_OBSERVATIONS_PRESET_KEY:
            comparison_presets = observation_comparison_presets(enabled,
                                                                sandbox=not config.is_mock)
            if not comparison_presets:
                if not config.is_mock:
                    return _notice("Select an Observation API and reconnect to compare Observation searches.")
                return _notice("Select a Labs, Vitals, or Social History API and reconnect to compare Observation searches.")
            results = []
            for key in comparison_presets:
                if not _has_live_token(session):
                    break
                params = [*PRESETS[key].default_parameters, ("_count", count)]
                results.append(await fhir_queries.search(session, key, params))
            session.selected_preset_key = preset_key
            session.observation_comparison = results
            if not session.access_token:
                return _notice("Authorization expired during the Observation comparison. Reconnect to run it again.")
            return _notice("Inspect the Observation comparison and individual responses below.")

        if preset_key in {ALL_SELECTED_PRESET_KEY, ALL_AUTHORIZED_PRESET_KEY}:
            retrieve_all = preset_key == ALL_AUTHORIZED_PRESET_KEY
            batch_presets = selected_query_presets(enabled, sandbox=not config.is_mock)
            if not batch_presets:
                if selected_query_presets(session.selected_api_variants, sandbox=not config.is_mock):
                    return _notice("Search permission was not granted for the selected APIs.")
                return _notice("No searchable API variants were selected for this authorization.")
            batch_sort = "-date" if config.is_mock else form.get("sort", "")
            if batch_sort not in {"", "date", "-date"}:
                return _notice("Choose a supported date sort order.")
            session.selected_preset_key = preset_key
            session.add_event("All-selected resource request",
                              f"Started {len(batch_presets)} patient-scoped search request group(s).")
            batch_results: list[QueryResult] = []
            skipped_binary = 0
            skipped_specimens = False
            binary_selected = binary_api_keys.intersection(enabled)
            attachment_budget = MAX_BATCH_ATTACHMENTS
            rate_limited = False
            progress = RetrievalProgress(groups=len(batch_presets))
            if retrieve_all:
                session.retrieval = progress
            try:
                for batch_preset_key in batch_presets:
                    if progress.stopping or rate_limited or not _has_live_token(session):
                        break
                    if (batch_preset_key == "specimens" and not config.is_mock
                            and not linked_specimen_ids(session, config.active.fhir_base_url)):
                        skipped_specimens = True
                        progress.processed += 1
                        continue
                    batch_preset = PRESETS[batch_preset_key]
                    progress.current = batch_preset.label
                    params = [*batch_preset.default_parameters, ("_count", count)]
                    requested_sort = batch_sort if "_sort" in batch_preset.allowed_parameters else ""
                    if requested_sort:
                        params.append(("_sort", requested_sort))
                    result = await fhir_queries.search(session, batch_preset_key, params,
                                                       newest_first=config.is_mock or not requested_sort)
                    batch_results.append(result)
                    progress.pages += 1
                    while retrieve_all and not progress.stopping and result.next_url and _has_live_token(session):
                        await fhir_queries.next_page(session, result)
                        progress.pages += 1
                    if result.request_events[-1]["status"] == 429:
                        rate_limited = True
                        break

                    if batch_preset.resource_type == "DocumentReference" and binary_selected:
                        for reference, label in linked_attachments(result).items():
                            if progress.stopping or (not retrieve_all and not attachment_budget) or not _has_live_token(session):
                                break
                            attachment_budget -= 1
                            if reference in session.loaded_attachments:
                                continue
                            try:
                                progress.current = "Linked attachments"
                                binary_result = await fhir_queries.read_binary(session, reference, label)
                            except ValueError as exc:
                                skipped_binary += 1
                                session.add_event("Binary read skipped", str(exc))
                            else:
                                batch_results.append(binary_result)
                                if binary_result.request_events[-1]["status"] == 429:
                                    rate_limited = True
                                    break
                    if progress.stopping or rate_limited or not _has_live_token(session):
                        break
                    progress.processed += 1
            finally:
                session.retrieval = None

            succeeded = sum(
                item.request_events[-1]["status"] == 200 and not item.partial_reason
                for item in batch_results
            )
            failed = len(batch_results) - succeeded
            if retrieve_all:
                searches = sum(item.resource_type != "Binary" for item in batch_results)
                attachments = len(batch_results) - searches
                pages = sum(len(item.request_events) for item in batch_results) - attachments
                limited = sum(bool(item.incomplete_reason) and not item.partial_reason for item in batch_results)
                notice = (f"Requested {searches} of {len(batch_presets)} authorized searches "
                          f"({pages} page requests) and {attachments} attachments. "
                          f"{failed} failed or interrupted. {limited} with exclusions or count warnings. "
                          f"{skipped_binary} invalid links skipped. Check Retrieval status.")
            elif failed or skipped_binary:
                notice = (f"All-selected request finished: {succeeded} request(s) succeeded, "
                          f"{failed} failed or partial; {skipped_binary} linked Binary read(s) skipped. "
                          "Inspect each response below.")
            else:
                notice = f"All-selected request finished: {succeeded} FHIR GET request(s) succeeded. Inspect each response below."
            if progress.stopping:
                notice = "Retrieval stopped. Loaded records were kept. " + notice
            if rate_limited:
                notice += " Epic rate limited this session. Check Retry-After before retrying."
            if skipped_specimens:
                notice += " Specimens skipped because no loaded results or orders linked to specimens."
            if not session.access_token:
                notice += " Authorization expired, so later requests were stopped."
            return _notice(notice)
        if preset_key not in PRESETS or PRESETS[preset_key].kind != "search":
            return _notice("Choose a supported patient-scoped search preset.")
        permission_notice = _preset_permission_notice(session, preset_key)
        if permission_notice:
            return _notice(permission_notice)
        preset = PRESETS[preset_key]
        session.selected_preset_key = preset_key
        params = list(preset.default_parameters)
        code = form.get("code", "").strip()
        if code:
            if preset.resource_type == "Observation" and session.restricted_observations:
                return _notice("Epic granted specific Observation categories only. Remove the code filter.")
            if "code" not in preset.allowed_parameters:
                return _notice("This resource does not use the code filter.")
            params = [(key, value) for key, value in params if key != "code"]
            params.append(("code", code))
        date_from, date_to = form.get("date_from", "").strip(), form.get("date_to", "").strip()
        if (date_from or date_to) and "date" not in preset.allowed_parameters:
            return _notice("This resource does not use the date filter.")
        if date_from and date_to and date_from > date_to:
            return _notice("Start date must not be after end date.")
        if date_from:
            params.append(("date", f"ge{date_from}"))
        if date_to:
            params.append(("date", f"le{date_to}"))
        sort = form.get("sort", "")
        if sort and "_sort" not in preset.allowed_parameters:
            return _notice("This resource does not support date sorting in this explorer.")
        if sort in {"date", "-date"}:
            params.append(("_sort", sort))
        elif sort:
            return _notice("Choose a supported date sort order.")
        params.append(("_count", count))
        try:
            if not config.is_mock and preset_key == DEFAULT_OBSERVATION_PRESET and not code:
                categories = observation_category_presets(enabled)
                if not categories:
                    return _notice("Select an Observation API and reconnect to search by category.")
                succeeded = 0
                for key in categories:
                    if not _has_live_token(session):
                        return _notice("Authorization expired during the Observation searches. Reconnect to continue.")
                    result = await fhir_queries.search(session, key, [*PRESETS[key].default_parameters, *params])
                    status = result.request_events[-1]["status"]
                    if status == 401:
                        return _notice("Authorization expired during the Observation searches. Reconnect to continue.")
                    if status == 200 and not result.partial_reason:
                        succeeded += 1
                return _notice(f"{succeeded} of {len(categories)} Observation searches succeeded. Inspect each result below.")
            result = await fhir_queries.search(session, preset_key, params)
        except ValueError as exc:
            return _notice(str(exc))
        status = result.request_events[-1]["status"]
        if status == 401:
            notice = "FHIR GET returned 401. Connect again to reauthorize."
        elif status and status >= 400:
            notice = f"FHIR GET returned HTTP {status}. Inspect the OperationOutcome and request details."
        elif result.partial_reason:
            notice = "FHIR GET returned a partial or unexpected response. Inspect the details."
        elif result.results_limited:
            notice = "The server reported limits on this search. Review the response warnings."
        elif not result.resources:
            notice = "FHIR GET succeeded with no matching resources."
        else:
            notice = "FHIR GET completed. Inspect the request and raw response below."
        return _notice(notice)

    @application.post("/fetch-binary")
    async def fetch_binary(request: Request):
        form = await _form(request)
        session = _validate_csrf(form, _get_session(request, store))
        if not session.patient_id or not session.patient_confirmed or not _has_live_token(session):
            return _notice("Confirm the authorized patient before fetching note content.")
        source = next((item for item in session.queries if item.query_id == form.get("query_id")), None)
        if source is None or source.resource_type != "DocumentReference":
            return _notice("Choose a Binary attachment from a patient-scoped DocumentReference.")
        enabled = session.enabled_api_variants
        if not (document_api_keys.intersection(enabled) and binary_api_keys.intersection(enabled)):
            return _notice("Select a DocumentReference.Search API and the matching Binary.Read API then reconnect.")
        reference = form.get("attachment", "")
        label = linked_attachments(source).get(reference)
        if label is None:
            return _notice("The Binary reference was not present in the selected DocumentReference.")
        if reference in session.loaded_attachments:
            return _notice("This attachment is already in the session.")
        try:
            result = await request.state.runtime.queries.read_binary(session, reference, label)
        except ValueError as exc:
            return _notice(str(exc))
        status = result.request_events[-1]["status"]
        notice = ("Binary read completed. See the raw response and any available text preview below."
                  if status == 200 and not result.partial_reason else
                  f"Binary read returned HTTP {status}. Inspect the response and permissions.")
        return _notice(notice)

    @application.post("/next-page")
    async def next_page(request: Request):
        form = await _form(request)
        session = _validate_csrf(form, _get_session(request, store))
        result = next((item for item in session.queries if item.query_id == form.get("query_id")), None)
        if not result or not result.next_url or not session.patient_id or not session.patient_confirmed or not _has_live_token(session):
            return _notice("No safe continuation is available.")
        permission_notice = _preset_permission_notice(session, result.preset_key)
        if permission_notice:
            return _notice(permission_notice)
        await request.state.runtime.queries.next_page(session, result)
        if result.request_events[-1]["status"] != 200:
            return _notice("The page request did not succeed. Inspect the request and response below.")
        return _notice("One server-provided page was fetched.")

    @application.post("/disconnect")
    async def disconnect(request: Request):
        form = await _form(request)
        session = _validate_csrf(form, _get_session(request, store))
        if session.saved_manifest is not None:
            session.clear_connection()
            return _notice("Saved export closed. The files remain on disk.")
        session.clear_connection()
        session.discovery = None
        session.discovery_request = None
        session.events.clear()
        session.add_event("App disconnected", "Local credentials, OAuth state, patient context, and in-memory responses were cleared. MyChart sign-out or consent revocation was not performed.")
        return _notice("Local session cleared. This does not sign out of MyChart or revoke server consent.")

    @application.post("/export")
    async def export_data(request: Request):
        form = await _form(request)
        session = _validate_csrf(form, _get_session(request, store))
        config = request.state.runtime.config
        if config.mode == "production" and form.get("confirm_export") != "yes":
            return _notice("Confirm saving real health information to local JSON files.")
        try:
            path = write_export(session, config.mode, config.active.fhir_base_url)
        except ValueError:
            return _notice("Export requires a confirmed patient context.")
        except OSError:
            return _notice("The app could not save the export to the local data directory.")
        session.add_event("Local export", "Raw response JSON and sanitized request metadata saved after explicit user action.")
        return _notice(f"Export saved under {path.name}.")

    @application.post("/delete-export")
    async def delete_local_export(request: Request):
        form = await _form(request)
        session = _validate_csrf(form, _get_session(request, store))
        config = request.state.runtime.config
        if not session.patient_confirmed or form.get("confirm") != "yes":
            return _notice("Confirm the selected export deletion first.")
        try:
            deleted = delete_export(form.get("export_id", ""), mode=config.mode,
                                    base_url=config.active.fhir_base_url,
                                    patient_id=session.patient_id or "")
        except ValueError:
            deleted = False
        except OSError:
            return _notice("The app could not delete the selected export.")
        return _notice("Selected export deleted." if deleted else "Export not found.")

    return application


def create_app(config: AppConfig | None = None, gateway: Any | None = None,
               store: SessionStore | None = None, *, open_browser_on_start: bool = False,
               strict_loopback: bool = True) -> FastAPI:
    config = config or load_config()
    if config.mode == "production":
        raise ValueError(PRODUCTION_DISABLED)
    configs = {"mock": replace(config, mode="mock")}
    sandbox_issue = None
    try:
        config.validate_sandbox()
    except ValueError as exc:
        if not config.is_mock:
            raise
        sandbox_issue = str(exc)
    else:
        sandbox = replace(config, mode="sandbox")
        configs["sandbox"] = sandbox
        # A single listener uses the registered Epic origin for both modes.
        mock = replace(config.mock, redirect_uri=f"{sandbox.local_origin}/oauth/callback")
        configs["mock"] = replace(configs["mock"], mock=mock)

    modes = {}
    for mode, mode_config in configs.items():
        mode_gateway = gateway if mode == config.mode else None
        if mode_gateway is None:
            mode_gateway = (MockGateway(mode_config.local_origin) if mode_config.is_mock
                            else HttpGateway(mode_config.request_timeout_seconds))
        modes[mode] = _ModeRuntime(mode_config, mode_gateway, FhirQueries(mode_config, mode_gateway))
    return _make_app(modes[config.mode], modes, store or SessionStore(), sandbox_issue=sandbox_issue,
                     open_browser_on_start=open_browser_on_start, strict_loopback=strict_loopback)


def run() -> None:
    """Supported launcher: loopback-only Uvicorn with access logs disabled."""
    import uvicorn
    application = create_app(open_browser_on_start=True)
    config = application.state.config
    tls = urlsplit(config.local_origin).scheme == "https"
    uvicorn.run(application, host=config.listen_host, port=config.listen_port,
                ssl_certfile=config.tls_certfile if tls else None,
                ssl_keyfile=config.tls_keyfile if tls else None,
                access_log=False, log_level="warning", server_header=False, proxy_headers=False)
