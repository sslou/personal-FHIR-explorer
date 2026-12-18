"""HTML rendering helpers; all untrusted text is escaped before display."""

from __future__ import annotations

import json
import time
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .config import AppConfig
from .presets import (ALL_AUTHORIZED_PRESET_KEY, ALL_SELECTED_PRESET_KEY, ALL_SELECTED_PRESET_LABEL,
                      ALL_SELECTED_PRESET_NOTE, API_OPTIONS, COMPARE_OBSERVATIONS_PRESET_KEY,
                      COMPARE_OBSERVATIONS_PRESET_LABEL, COMPARE_OBSERVATIONS_PRESET_NOTE,
                      DEFAULT_API_OPTIONS, DEFAULT_OBSERVATION_PRESET, DEFAULT_SANDBOX_API_OPTIONS,
                      PRESETS, SANDBOX_ALL_OBSERVATIONS_NOTE,
                      SANDBOX_ALL_SELECTED_PRESET_NOTE, SANDBOX_COMPARE_OBSERVATIONS_PRESET_NOTE,
                      api_keys_for_resource, observation_comparison_presets, preset_is_available,
                      selected_query_presets)
from .queries import document_attachments, linked_attachments
from .chart import render_chart
from .record_fields import (binary_text, date_order, format_fhir_value, overview_fields,
                            patient_name, resource_summary)
from .records import Record, collect_records
from .session_store import BrowserSession, QueryResult
from .sandbox_patients import (DEFAULT_SANDBOX_TEST_PATIENT_ID,
                               EPIC_SANDBOX_TEST_PATIENTS_URL,
                               SANDBOX_TEST_PATIENTS)


def _e(value: Any) -> str:
    return escape(str(value), quote=True)


def _json(value: Any) -> str:
    return escape(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=False), quote=False)


def _readable_binary_panel(resource: dict[str, Any]) -> str:
    text = binary_text(resource)
    content_type = str(resource.get("contentType", "unknown"))
    if not text:
        return f'<p class="muted">No text preview available for {_e(content_type)}.</p>'
    return f'''<details class="readable-attachment"><summary>Readable note text (converted from {_e(content_type)})</summary>
      <p class="muted">Markup is shown as escaped plain text; the attachment is not executed or rendered as HTML.</p>
      <pre>{_e(text)}</pre></details>'''


def _patient_overview(patient: dict[str, Any] | None, patient_id: str | None) -> str:
    if not patient:
        return ""
    fields = [("FHIR ID", patient_id or patient.get("id", "—")),
              ("Birth date", patient.get("birthDate")), ("Gender", patient.get("gender")),
              ("Marital status", patient.get("maritalStatus")),
              ("Identifiers", patient.get("identifier")),
              ("Contact", patient.get("telecom")), ("Address", patient.get("address"))]
    labels: list[str] = []
    values: list[str] = []
    for label, value in fields:
        formatted = format_fhir_value(value)
        if formatted:
            labels.append(label)
            values.append(formatted)
    headings = "".join(f"<th>{_e(label)}</th>" for label in labels)
    cells = "".join(f"<td>{_e(value)}</td>" for value in values)
    return f'''<section class="overview-patient"><h3>{_e(patient_name(patient))}</h3>
      <div class="table-wrap"><table class="overview-table"><thead><tr>{headings}</tr></thead>
      <tbody><tr>{cells}</tr></tbody></table></div></section>'''


def _patient_overview_html(session: BrowserSession, collected: list[Record]) -> str:
    groups: dict[str, list[Record]] = {}
    for record in collected:
        resource_type = str(record.resource.get("resourceType", "Unknown"))
        groups.setdefault(resource_type, []).append(record)

    group_html: list[str] = []
    for resource_type in sorted(groups):
        records = groups[resource_type]
        prepared: list[dict[str, Any]] = []
        field_columns: list[str] = []
        for record in records:
            resource = record.resource
            resource_id, when, display, value = resource_summary(resource)
            fields = dict(overview_fields(resource, value))
            for label in fields:
                if label not in field_columns:
                    field_columns.append(label)
            prepared.append({"id": resource_id, "when": when, "display": display or resource_type,
                             "value": value, "fields": fields,
                             "requests": ", ".join(record.requests)})
        headers = ["Date", "Record", "Value / status", *field_columns, "FHIR ID", "Request(s)"]
        header_html = "".join(f"<th>{_e(label)}</th>" for label in headers)
        rows: list[str] = []
        for record in prepared:
            cells = [record["when"], record["display"], record["value"]]
            cells.extend(record["fields"].get(label, "") for label in field_columns)
            cells.extend((record["id"], record["requests"]))
            rows.append("<tr>" + "".join(f"<td>{_e(value)}</td>" for value in cells) + "</tr>")
        group_html.append(f'''<section class="overview-group"><h3>{_e(resource_type)} <span>{len(records)}</span></h3>
          <div class="table-wrap"><table class="overview-table"><thead><tr>{header_html}</tr></thead>
          <tbody>{"".join(rows)}</tbody></table></div></section>''')

    request_count = sum(len(query.request_events) for query in session.queries)
    resource_count = len(collected)
    if resource_count:
        result_content = f'<div class="overview-groups">{"".join(group_html)}</div>'
    else:
        result_content = '<p class="muted">No resource records have been returned by these requests yet.</p>'
    return f'''<details class="patient-overview">
      <summary>Collected patient overview <span class="muted">{resource_count} unique resource(s) · {request_count} request(s)</span></summary>
      <p class="muted">Key fields from the collected FHIR resources; no clinical interpretation is added. Expand each request below for its original response and full resource JSON.</p>
      {_patient_overview(session.patient, session.patient_id)}{result_content}
      </details>'''


def _table(result: QueryResult, session: BrowserSession, can_fetch_binary: bool) -> str:
    rows: list[str] = []
    details: list[str] = []
    records = [(index, entry["resource"], resource_summary(entry["resource"]))
               for index, entry in enumerate(result.resources)]
    if result.newest_first:
        records.sort(key=lambda record: date_order(record[2][1]), reverse=True)
    for index, resource, (rid, date, display, value) in records:
        words = f"{rid} {date} {display} {value}".lower()
        attachments = []
        for attachment_url, attachment_label in document_attachments(resource):
            if attachment_url in session.loaded_attachments:
                attachments.append(f'<div>Loaded {_e(attachment_label)}</div>')
                continue
            if not can_fetch_binary:
                attachments.append(f'<div>{_e(attachment_label)} (Binary read unavailable)</div>')
                continue
            attachments.append(f'''<form method="post" action="/fetch-binary" class="inline-form">
              <input type="hidden" name="csrf" value="{_e(session.csrf_token)}">
              <input type="hidden" name="query_id" value="{_e(result.query_id)}">
              <input type="hidden" name="attachment" value="{_e(attachment_url)}">
              <button class="secondary" type="submit">Fetch {_e(attachment_label)}</button></form>''')
        rows.append(
            f'<tr data-search="{_e(words)}"><td>{_e(resource.get("resourceType", "—"))}</td>'
            f'<td>{_e(rid)}</td><td>{_e(date)}</td><td>{_e(display)}</td><td>{_e(value)}{"".join(attachments)}</td></tr>'
        )
        details.append(f'<details id="record-{_e(result.query_id)}-{index}"><summary>{_e(resource.get("resourceType", "FHIR resource"))}/{_e(rid)} — {_e(display or "raw resource")}</summary><pre>{_json(resource)}</pre></details>')
    if not rows:
        status = result.request_events[-1].get("status") if result.request_events else None
        if status is not None and (status >= 400 or status <= 0):
            return '<p class="muted">No resource entries were returned with this unsuccessful request.</p>'
        return '<p class="muted">This successful response contains no resources.</p>'
    return ('<label class="filter">Filter these results <input class="resource-filter" type="search" placeholder="code, display, date"></label>'
            '<div class="table-wrap"><table><thead><tr><th>Type</th><th>ID</th><th>Date</th><th>Code / display</th><th>Value / status</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div><details class="resource-details"><summary>Individual resource details</summary>{"".join(details)}</details>')


def _request_table(events: list[dict[str, Any]], title: str) -> str:
    if not events:
        return ""
    rows = []
    for event in events:
        headers = json.dumps(event.get("response_headers", {}), ensure_ascii=False)
        rows.append(f'''<tr><td>{_e(event.get("method", "GET"))}</td><td class="url-cell">{_e(event.get("url", ""))}</td>
          <td>{_e(event.get("status", ""))}</td><td>{_e(event.get("content_type", ""))}</td>
          <td>{_e(event.get("elapsed_ms", ""))} ms / {_e(event.get("bytes", ""))} B</td>
          <td>{_e(headers)}</td></tr>''')
    return f'''<details><summary>{_e(title)}</summary><div class="table-wrap"><table><thead>
      <tr><th>Method</th><th>Exact local request URL</th><th>Status</th><th>Content type</th><th>Time / size</th><th>Sanitized response headers</th></tr>
      </thead><tbody>{"".join(rows)}</tbody></table></div></details>'''


def _server_sort_html(result: QueryResult) -> str:
    requested = parse_qs(urlsplit(result.request_url).query).get("_sort")
    if not requested or result.newest_first:
        return ""
    details = ""
    if result.pages and result.pages[0].get("resourceType") == "Bundle":
        links = result.pages[0].get("link")
        for link in links if isinstance(links, list) else []:
            if not isinstance(link, dict) or link.get("relation") != "self" or not isinstance(link.get("url"), str):
                continue
            try:
                reported = parse_qs(urlsplit(link["url"]).query).get("_sort")
            except ValueError:
                break
            if reported == requested:
                details = " The server included that sort in the Bundle self link."
            elif reported:
                details = f" The Bundle self link reported a different sort ({', '.join(reported)})."
            else:
                details = " The Bundle self link omitted the sort parameter."
            break
        if not details:
            details = " The response had no usable Bundle self link to verify the sort parameter."
    return (f'<p class="muted">Requested server sort <code>{_e("_sort=" + requested[0])}</code>. '
            f'Fetched records are shown in server order.{_e(details)}</p>')


def _search_coverage(session: BrowserSession, *, sandbox: bool) -> str:
    if not session.patient:
        return ""
    profile = SANDBOX_TEST_PATIENTS.get(session.patient_id or "") if sandbox and session.mode != "production" else None
    examples = ""
    if profile:
        examples = f'''<p><a href="{EPIC_SANDBOX_TEST_PATIENTS_URL}">Epic’s examples</a> for
          {_e(profile["name"])} include {_e(profile["data"].lower())}.
          Actual access depends on registration and consent.</p>'''
    rows = []
    searched = set()
    for result in session.queries:
        if result.resource_type == "Binary":
            continue
        searched.add(result.preset_key)
        label = _e(result.label)
        params = parse_qs(urlsplit(result.request_url).query)
        filters = [f"{key}={value}" for key in ("code", "date") for value in params.get(key, [])]
        if filters:
            label += f'<br><small>{_e(", ".join(filters))}</small>'
        loaded = result.unique_resource_count
        reported = str(result.total) if result.total is not None else "Unknown"
        if result.total_conflict:
            reported = "Conflicting"
        if session.saved_manifest and result.partial_reason:
            status = _e(result.partial_reason)
        elif result.partial_reason:
            status = "Stopped" if loaded else "Failed"
            if result.request_events and result.request_events[-1]["status"] >= 400:
                status += f' · HTTP {result.request_events[-1]["status"]}'
        elif result.next_url:
            status = f'<a href="#next-{_e(result.query_id)}">More pages</a>'
        elif result.total_conflict or (result.total is not None and loaded < result.total):
            status = "Count mismatch · no next link"
        elif result.total is None:
            status = "No next link"
        elif not loaded:
            status = "None returned"
        else:
            status = "Reported count reached"
        if result.results_limited and not result.partial_reason:
            status += f' · <a href="#result-{_e(result.query_id)}">Server exclusions or errors</a>'
        if result.resource_type == "DocumentReference":
            links = linked_attachments(result)
            fetched = len(session.loaded_attachments.intersection(links))
            status += f"<br>{fetched} of {len(links)} linked attachments loaded"
        rows.append(f'<tr><td><a href="#result-{_e(result.query_id)}">{label}</a></td>'
                    f'<td>{loaded}</td><td>{reported}</td><td>{status}</td></tr>')
    enabled = selected_query_presets(session.enabled_api_variants, sandbox=sandbox)
    for key in selected_query_presets(session.selected_api_variants, sandbox=sandbox):
        if key not in searched:
            status = "Not searched" if key in enabled else "No matching scope"
            rows.append(f'<tr><td>{_e(PRESETS[key].label)}</td><td>—</td><td>—</td><td>{status}</td></tr>')
    if not rows:
        return f'<section class="card">{examples}</section>' if examples else ""
    guidance = ("Only saved pages are available." if session.saved_manifest else
                "Follow <strong>More pages</strong> even if the server total looks complete.")
    return f'''<section class="card coverage"><p class="eyebrow">{"Saved export" if session.saved_manifest else "Current session"}</p>
      <h2>What was retrieved</h2>{examples}
      <p class="muted">Only selected searches appear here. Each search counts distinct records.
      Rows can overlap. {guidance}
      The last page can still omit chart data.</p>
      <div class="table-wrap"><table><thead><tr><th>Search</th><th>Loaded</th>
      <th>Server total</th><th>Progress</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>
      </section>'''


def _query_html(result: QueryResult, session: BrowserSession, can_fetch_binary: bool) -> str:
    returned = len(result.resources)
    total = f"{result.total} reported by Bundle.total" if result.total is not None else "Bundle.total not supplied"
    if result.total_conflict:
        total = f"Total unknown. Bundle.total ({result.total}) conflicts with the retrieved records or paging links"
    if result.resource_type == "Binary":
        total = "Single attachment read"
    reason = result.incomplete_reason
    partial = f'<p class="warning">Partial result: {_e(reason)}</p>' if reason else ""
    last_status = result.request_events[-1].get("status") if result.request_events else None
    if last_status is not None and (last_status >= 400 or last_status <= 0):
        status = "error"
    elif reason:
        status = "partial"
    elif result.pages and returned == 0:
        status = "empty"
    else:
        status = "success"
    pages = f"{len(result.pages)} page(s) · {returned} resources fetched · {result.unique_resource_count} unique resource(s) · {total}."
    readable_attachments = "".join(
        _readable_binary_panel(entry["resource"])
        for entry in result.resources
        if entry["resource"].get("resourceType") == "Binary"
    )
    next_button = ""
    if result.next_url:
        next_button = f'''<form id="next-{_e(result.query_id)}" method="post" action="/next-page" class="inline-form">
          <input type="hidden" name="csrf" value="{_e(session.csrf_token)}"><input type="hidden" name="query_id" value="{_e(result.query_id)}">
          <button type="submit">Fetch next page</button></form>'''
    rendered_pages = []
    messages = []
    for issue in result.issues:
        details = issue.get("details")
        detail_text = details.get("text", "") if isinstance(details, dict) else ""
        message = str(issue.get("diagnostics") or detail_text or issue.get("code", "FHIR issue"))
        if message not in messages:
            messages.append(message)
    operation_outcomes = ""
    if messages:
        items = "".join(f"<li>{_e(message)}</li>" for message in messages)
        operation_outcomes = f'<aside class="callout"><strong>OperationOutcome</strong><ul>{items}</ul></aside>'
    for number, body in enumerate(result.pages, start=1):
        rendered_pages.append(f'''<details class="raw-json">
          <summary>Raw JSON response, page {number}</summary><pre>{_json(body)}</pre></details>''')
    return f'''<section class="card query-result" id="result-{_e(result.query_id)}">
      <div class="section-heading"><div><p class="eyebrow">FHIR response</p><h3>{_e(result.label)}</h3></div><span class="badge">{_e(status)}</span></div>
      <p>{_e(pages)}</p>{_server_sort_html(result)}{partial}{operation_outcomes}{readable_attachments}{_table(result, session, can_fetch_binary)}{next_button}
      {_request_table(result.request_events, "Request inspector")}
      {"".join(rendered_pages)}</section>'''


def _event_list(session: BrowserSession) -> str:
    if not session.events:
        return '<p class="muted">No authorization or FHIR events yet.</p>'
    items = []
    for event in reversed(session.events):
        items.append(f'<li><time>{_e(event.get("time", ""))}</time><strong>{_e(event.get("name", ""))}</strong><span>{_e(event.get("detail", ""))}</span></li>')
    return f'<ol class="events">{"".join(items)}</ol>'


def _observation_comparison_html(session: BrowserSession, *, sandbox: bool) -> str:
    results = session.observation_comparison
    if not results:
        return ""

    ids_by_query = [
        {rid for entry in result.resources if isinstance(rid := entry["resource"].get("id"), str) and rid}
        for result in results
    ]
    expected = len(observation_comparison_presets(session.enabled_api_variants, sandbox=sandbox))
    incomplete = len(results) != expected or any(result.incomplete_reason for result in results)
    status_note = (
        '<p class="warning">This comparison is incomplete. Check failed requests and fetch available pages for a fuller comparison.</p>'
        if incomplete else ""
    )
    rows = "".join(
        f'<tr><td><a href="#result-{_e(result.query_id)}">{_e(result.label)}</a></td>'
        f'<td>{_e(result.request_events[-1]["status"] or "No response")}</td>'
        f'<td>{len(ids)}</td><td>{_e(result.total if result.total is not None and not result.total_conflict else "—")}</td></tr>'
        for result, ids in zip(results, ids_by_query)
    )
    if sandbox:
        counts = f'<div><dt>Unique observations across categories</dt><dd>{len(set().union(*ids_by_query))}</dd></div>'
    else:
        broad_ids = ids_by_query[0]
        category_ids = set().union(*ids_by_query[1:])
        counts = f'''
        <div><dt>In both sets</dt><dd>{len(broad_ids & category_ids)}</dd></div>
        <div><dt>Only in All observations</dt><dd>{len(broad_ids - category_ids)}</dd></div>
        <div><dt>Only in category searches</dt><dd>{len(category_ids - broad_ids)}</dd></div>'''
    return f'''<section class="card" aria-labelledby="observation-comparison-heading">
      <h2 id="observation-comparison-heading">Observation comparison</h2>
      <dl class="facts">{counts}</dl>
      <p class="muted">Counts use the pages fetched so far.</p>
      {status_note}
      <div class="table-wrap"><table><thead><tr><th>Search</th><th>Last HTTP status</th>
      <th>Unique Observation IDs</th><th>Server-reported total</th></tr></thead><tbody>{rows}</tbody></table></div>
      </section>'''


_SOURCE_NAMES = {"mock": "Offline Simulation", "sandbox": "Epic Sandbox", "production": "Production Server"}


def _saved_picker(session: BrowserSession, snapshots: list[tuple[str, str, str]]) -> str:
    rows = "".join(f'''<li><strong>{_SOURCE_NAMES[mode]}</strong> · Modified {_e(modified)}
        <button type="submit" name="export_id" value="{_e(identifier)}">Open export</button></li>'''
        for identifier, mode, modified in snapshots)
    return f'''<section class="card"><h2>Saved exports</h2>
      <p>Open a read-only copy on this device without signing in. Exports may contain private health records.</p>
      <form method="post" action="/open-export"><input type="hidden" name="csrf" value="{_e(session.csrf_token)}">
      <ul class="export-list">{rows or "<li>No saved exports found.</li>"}</ul></form></section>'''


def _page_shell(mode_switch: str, content: str, navigation: str = "") -> str:
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
      <title>Personal FHIR Explorer</title><link rel="stylesheet" href="/static/app.css">
      <link rel="stylesheet" href="/static/chart.css"><script src="/static/app.js" defer></script></head>
      <body><header class="topbar"><h1>Personal FHIR Explorer</h1>{navigation}{mode_switch}</header>
      <main>{content}</main><footer>Runs on loopback only. No external fonts, scripts, analytics, or data service.</footer></body></html>'''


def render_page(session: BrowserSession, config: AppConfig, notice: str = "",
                export_paths: list[tuple[str, str]] | None = None, *,
                snapshots: list[tuple[str, str, str]] | None = None,
                sandbox_issue: str | None = None) -> str:
    active = config.active
    production = config.mode == "production"
    mode_label = _SOURCE_NAMES[config.mode].upper()
    mode_class = config.mode
    client_suffix = active.client_id[-8:] if len(active.client_id) > 8 else active.client_id
    expires = "—"
    if session.token_expires_at is not None:
        remaining = max(0, int(session.token_expires_at - time.time()))
        expires = f"{remaining // 60}m {remaining % 60}s remaining"
    patient_status = ("Confirmed by you" if session.patient_confirmed else "Patient ID matched; awaiting your confirmation") if session.patient else "Not confirmed"
    banner = f'<div class="notice" role="status">{_e(notice)}</div>' if notice else ""
    if production:
        banner = '<div class="production-banner">Production Server · Real patient records</div>' + banner
    source = session.mode or config.mode
    confirm_switch = source != "saved" and (session.patient_id or session.pending or session.access_token)
    mode_switch = f'''<form class="mode-switch" method="post" action="/mode" aria-label="Data source"{" data-confirm-switch" if confirm_switch else ""}>
      <input type="hidden" name="csrf" value="{_e(session.csrf_token)}">
      <button type="submit" name="mode" value="sandbox" aria-pressed="{str(source == 'sandbox').lower()}"{" disabled" if sandbox_issue else ""}>Epic Sandbox</button>
      <button type="submit" name="mode" value="mock" aria-pressed="{str(source == 'mock').lower()}">Offline Simulation</button>
      <button type="submit" name="mode" value="production" aria-pressed="{str(source == 'production').lower()}">Production Server</button>
      <button type="submit" name="mode" value="saved" aria-pressed="{str(source == 'saved').lower()}">Saved Exports</button>
      </form>'''
    if snapshots is not None:
        return _page_shell(mode_switch, banner + _saved_picker(session, snapshots))
    mode_note = f'<p class="warning">Epic Sandbox is unavailable. {_e(sandbox_issue)}</p>' if sandbox_issue else ""
    if session.patient_id or session.pending:
        mode_note += '<p class="muted">Switching data sources clears the current connection and in-memory results.</p>'
    search_behavior = ("The synthetic server filters its fixtures and returns FHIR searchset Bundles."
                       if config.is_mock else
                       "Epic applies the parameters accepted by each named API variant; inspect the actual response if a query is rejected or access is denied.")
    disconnect = ""
    if session.patient_id:
        disconnect = f'''<form method="post" action="/disconnect"><input type="hidden" name="csrf" value="{_e(session.csrf_token)}">
          <button class="secondary" type="submit">Disconnect and clear this session</button></form>'''
    connect = ""
    enabled = session.enabled_api_variants
    can_fetch_binary = bool(session.access_token and api_keys_for_resource("Binary").intersection(enabled))
    queries = "".join(_query_html(result, session, can_fetch_binary) for result in reversed(session.queries))
    collected = collect_records(session.queries)
    overview_html = _patient_overview_html(session, collected) if session.queries else ""
    saved = session.saved_manifest
    sandbox = not config.is_mock and not saved
    comparison_html = _observation_comparison_html(session, sandbox=sandbox)
    if session.patient_id and session.patient and session.access_token:
        grouped_presets: dict[str, list[str]] = {}
        batch_presets = {
            ALL_AUTHORIZED_PRESET_KEY: (
                "Retrieve all authorized records",
                "Searches every selected and granted group, follows pages and retrieves linked attachments within session limits. Check for exclusions.",
                selected_query_presets(enabled, sandbox=sandbox), "no authorized searches",
            ),
            ALL_SELECTED_PRESET_KEY: (
                ALL_SELECTED_PRESET_LABEL,
                SANDBOX_ALL_SELECTED_PRESET_NOTE if sandbox else ALL_SELECTED_PRESET_NOTE,
                selected_query_presets(enabled, sandbox=sandbox), "no authorized searches",
            ),
            COMPARE_OBSERVATIONS_PRESET_KEY: (
                COMPARE_OBSERVATIONS_PRESET_LABEL,
                SANDBOX_COMPARE_OBSERVATIONS_PRESET_NOTE if sandbox else COMPARE_OBSERVATIONS_PRESET_NOTE,
                observation_comparison_presets(enabled, sandbox=sandbox),
                "requires an Observation API" if sandbox else "requires Labs, Vitals, or Social History",
            ),
        }
        selected_preset = session.selected_preset_key
        restricted_observations = session.restricted_observations
        if selected_preset not in PRESETS and selected_preset not in batch_presets:
            selected_preset = ALL_SELECTED_PRESET_KEY
        preset_note = ""
        for key, preset in PRESETS.items():
            if preset.kind != "search":
                continue
            selected = " selected" if key == selected_preset else ""
            available = session.has_search_scope(key) and preset_is_available(
                key, enabled, selection_made=session.api_selection_made)
            disabled = " disabled" if not available else ""
            label = preset.label if available else f"{preset.label} — reconnect to enable API"
            if not available and preset_is_available(key, session.selected_api_variants):
                label = f"{preset.label} — search permission not granted"
            supports_code = "code" in preset.allowed_parameters
            supports_date = "date" in preset.allowed_parameters
            supports_sort = "_sort" in preset.allowed_parameters
            note = SANDBOX_ALL_OBSERVATIONS_NOTE if sandbox and key == DEFAULT_OBSERVATION_PRESET else preset.note
            if restricted_observations and preset.resource_type == "Observation":
                supports_code = False
                note = "Epic granted specific Observation categories only. Code searches require broader permission."
            if selected:
                preset_note = note
            attrs = (f' data-code="{str(supports_code).lower()}" data-date="{str(supports_date).lower()}"'
                     f' data-sort="{str(supports_sort).lower()}" data-note="{_e(note)}"')
            grouped_presets.setdefault(preset.resource_type, []).append(
                f'<option value="{_e(key)}"{selected}{disabled}{attrs}>{_e(label)}</option>')
        batch_options = []
        for key, (label, note, query_keys, disabled_reason) in batch_presets.items():
            selected = " selected" if key == selected_preset else ""
            if selected:
                preset_note = note
            disabled = "" if query_keys else " disabled"
            label = f"{label} ({len(query_keys)} search groups)" if query_keys else f"{label} — {disabled_reason}"
            supports_sort = (sandbox and key == ALL_SELECTED_PRESET_KEY
                             and any("_sort" in PRESETS[item].allowed_parameters for item in query_keys))
            batch_options.append(
                f'<option value="{_e(key)}"{selected}{disabled} data-code="false" data-date="false" '
                f'data-sort="{str(supports_sort).lower()}" data-note="{_e(note)}">{_e(label)}</option>'
            )
        grouped_options = "".join(
            f'<optgroup label="{_e(resource_type)}">{"".join(options)}</optgroup>'
            for resource_type, options in grouped_presets.items())
        presets = f'<optgroup label="Batch requests">{"".join(batch_options)}</optgroup>{grouped_options}'
        patient_confirmation = "" if session.patient_confirmed else '''<div class="patient-confirmation">
            <label class="patient-confirm"><input type="checkbox" name="confirm_patient" value="yes" required>
              I checked the patient name and FHIR ID above and confirm this is the intended patient for the Observation search and any other patient-scoped request.</label>
            <p class="muted">Authorization identifies a patient context, but cannot tell whether you selected the account you intended. Review it here before reading any chart resource.</p>
          </div>'''
        note_panel = f'<p class="muted preset-note" id="preset-note">{_e(preset_note)}</p>' if preset_note else '<p class="muted preset-note" id="preset-note"></p>'
        selected_api_names = [API_OPTIONS[key].label for key in session.selected_api_variants if key in API_OPTIONS]
        if session.api_selection_made:
            api_summary = f"Selected API variants ({len(selected_api_names)})"
            api_list = (f'<ul>{"".join(f"<li>{_e(name)}</li>" for name in selected_api_names)}</ul>'
                        if selected_api_names else
                        '<p class="muted">No optional resource APIs selected. Patient.Read remains included.</p>')
        else:
            api_summary = "API selection not recorded"
            api_list = '<p class="muted">This session does not have a recorded API checklist.</p>'
        api_details = f'<details class="query-api-selection"><summary>{_e(api_summary)}</summary>{api_list}</details>'
        denied = [API_OPTIONS[key].label for key in session.selected_api_variants if key not in enabled]
        scope_notice = (f'<p class="warning">Scope not granted. Skipping {_e(", ".join(denied))}.</p>'
                        if denied else "")
        connect = f'''<section class="card"><p class="eyebrow">Patient-scoped GET</p><h2>Query explorer</h2>
          {scope_notice}
          <p class="muted">Switch resource requests with this menu and send another GET. The same authorization is reused. To add a resource type, disconnect, select its API before reconnecting, and authorize once with the combined selection.</p>
          <form method="post" action="/query" class="query-form">
            <input type="hidden" name="csrf" value="{_e(session.csrf_token)}">
            {patient_confirmation}
            <label>Resource / query preset<select name="preset">{presets}</select></label>
            <label class="query-parameter" data-parameter="code">Code (optional)<input name="code" maxlength="256" placeholder="http://loinc.org|718-7"></label>
            <label class="query-parameter" data-parameter="date">Start date (optional)<input name="date_from" type="date"></label>
            <label class="query-parameter" data-parameter="date">End date (optional)<input name="date_to" type="date"></label>
            <label class="query-parameter" data-parameter="sort">Server date sort<select name="sort"><option value="">Server default</option><option value="-date">Newest first</option><option value="date">Oldest first</option></select></label>
            <label>Page size<input name="count" type="number" min="1" max="200" value="50"></label>
            <button type="submit">Send FHIR GET</button>
          </form>{note_panel}<p class="muted">The app inserts the current patient reference using the resource's patient search parameter. Only selected API variants are enabled in this explorer; Epic can still deny access based on client registration or health-system settings. {search_behavior}</p>{api_details}</section>'''
    elif not saved:
        api_groups = {
            "Observation": {"obs_labs", "obs_vitals", "obs_social", "obs_smartdata", "obs_assessments"},
            "Problems and encounters": {"condition_history", "condition_problems", "condition_diagnoses", "encounters"},
            "Medications and allergies": {"medication_requests", "medication_dispenses", "allergies", "medication_administrations"},
            "Surgery and procedures": {"procedures", "service_requests", "scheduled_surgeries", "scheduled_surgeries_read", "appointments"},
            "Notes and reports": {"document_references", "document_labs", "document_handoff", "document_radiology",
                                  "binary_notes", "binary_labs", "binary_radiology_results", "diagnostic_reports"},
            "Other resources": {"specimens", "immunizations", "devices", "device_lines", "coverage", "care_plans", "care_teams", "goals"},
        }
        default_options = DEFAULT_SANDBOX_API_OPTIONS if config.mode == "sandbox" else DEFAULT_API_OPTIONS
        checked_api_options = session.selected_api_variants if session.api_choices_configured else default_options

        def render_api_options(keys: set[str]) -> str:
            controls = []
            for key, option in API_OPTIONS.items():
                if key not in keys or (production and key not in DEFAULT_SANDBOX_API_OPTIONS):
                    continue
                checked = " checked" if key in checked_api_options else ""
                note = f'<span class="muted">{_e(option.note)}</span>' if option.note else ""
                default = " data-api-default" if key in default_options else ""
                controls.append(f'<label class="api-choice"><input type="checkbox" name="api_{_e(key)}" value="yes"{checked}{default}><span><code>{_e(option.label)}</code>{note}</span></label>')
            return "".join(controls)

        option_rows = []
        for group, keys in api_groups.items():
            controls = render_api_options(keys)
            option_rows.append(f'<fieldset><legend>{_e(group)}</legend>{"".join(controls)}</fieldset>')
        outside_keys = {key for key in API_OPTIONS if key.startswith("outside_")}
        outside_api_options = f'''<details class="outside-api-options"><summary>Outside record APIs (USCDI v3)</summary>
          <p class="muted">Outside records are still standard FHIR resource types. Select the matching Epic Outside Record API variant as well as the resource search you want. These APIs share the resource's SMART scope but are separate client-ID selections.</p>
          <fieldset><legend>Choose applicable outside-record variants</legend>{render_api_options(outside_keys)}</fieldset></details>'''
        appointment_warning = '''<p class="warning"><strong>Upcoming surgeries:</strong> this is the standard FHIR <code>Appointment</code> resource through Epic's specific <code>Appointment.Search (Scheduled Surgeries) (R4)</code> API variant. Epic says it can include projected times, procedure, and staff. It is not on the automatic distribution list, so the health system must enable it for this client ID. A regular appointment API is a different variant.</p>'''
        connection_options = ""
        registered_shortcut = ""
        if not config.is_mock:
            action = "select-all" if production else "defaults"
            registered_shortcut = (f'<button type="button" class="secondary" data-api-action="{action}">'
                                   f'Select all {len(DEFAULT_SANDBOX_API_OPTIONS) + 1} registered APIs</button>')
        connect_label = "Run synthetic OAuth demo" if config.is_mock else "Connect to Epic sandbox"
        if production:
            connect_label = "Connect to MyChart"
            appointment_warning = ""
            terms = (Path(__file__).resolve().parents[1] / "TERMS.md").read_text(encoding="utf-8")
            connection_options = f'''<p>Start with demographics and labs or select all registered APIs. Review what MyChart allows before granting access.</p>
              <details><summary>Read the Terms of Use and Privacy Policy</summary>
                <div class="terms-text">{_e(terms)}</div></details>
              <label class="confirm"><input type="checkbox" name="accept_production_terms" value="yes" required>
              I agree to the Terms of Use and Privacy Policy and confirm that I want to access real patient records on the production server.</label>'''
        if config.mode == "sandbox":
            selected_test_patient_id = (session.selected_sandbox_test_patient_id
                                        if session.selected_sandbox_test_patient_id in SANDBOX_TEST_PATIENTS
                                        else DEFAULT_SANDBOX_TEST_PATIENT_ID)
            test_patient_options = "".join(
                f'<option value="{_e(patient_id)}"{" selected" if patient_id == selected_test_patient_id else ""}>'
                f'{_e(profile["name"])} — {_e(profile["data"])}</option>'
                for patient_id, profile in SANDBOX_TEST_PATIENTS.items()
            )
            connection_options = f'''<label>Epic sandbox test patient
              <select name="sandbox_test_patient_id" required>{test_patient_options}</select></label>
              <p class="muted">Choose the same synthetic MyChart account you will sign in with. Epic's patient list and current sign-in details are on <a href="{_e(EPIC_SANDBOX_TEST_PATIENTS_URL)}">Sandbox Test Data</a>. The app does not store or request your MyChart password. It checks Epic's returned patient context against this selection before reading Patient.</p>'''
        connect = f'''<section class="card"><p class="eyebrow">Connection / OAuth</p><h2>Discover and connect</h2>
          <p>Discovery runs against the selected base URL. Connect opens the authorization endpoint in this browser; you sign in directly on the official Epic page. This app never asks for a MyChart password.</p>
          <form method="post" action="/discover" class="inline-form"><input type="hidden" name="csrf" value="{_e(session.csrf_token)}"><button class="secondary" type="submit">Discover SMART metadata</button></form>
          <form method="post" action="/connect" class="api-connect-form"><input type="hidden" name="csrf" value="{_e(session.csrf_token)}"><input type="hidden" name="api_selection" value="custom">
            {connection_options}
            <div class="api-shortcut">{registered_shortcut}<button type="button" class="secondary" data-api-action="chart">Select labs and notes only</button>
              <span class="muted" id="api-count" aria-live="polite"></span></div>
            <details class="api-checklist"><summary>Choose the read/search APIs to request</summary>
              <p class="muted">Patient.Read is always requested. These checkboxes set SMART read scopes. The same named R4 APIs must also be attached to your Epic client ID; patient authorization and health-system settings can further limit access.</p>
              <div class="api-selection-actions"><button class="secondary" type="button" data-api-action="defaults">Restore default APIs</button><button class="secondary" type="button" data-api-action="select-all">Select all API variants</button><button class="secondary" type="button" data-api-action="clear-all">Clear all API variants</button></div>
              <p class="muted">Select all includes the collapsed Outside Record group. Clear all leaves the required Patient.Read scope in place.</p>
              {appointment_warning}{"".join(option_rows)}{outside_api_options}
            </details><button type="submit">{connect_label}</button>
          </form></section>'''

    discovery_json = '<p class="muted">Not yet discovered.</p>'
    if session.discovery_request:
        is_capability_statement = (isinstance(session.discovery, dict)
                                   and session.discovery.get("resourceType") == "CapabilityStatement")
        title = "Raw FHIR CapabilityStatement" if is_capability_statement else "Raw SMART discovery response"
        discovery_json = f'<details><summary>{title}</summary><pre>{_json(session.discovery)}</pre></details>'
    discovery_request = ""
    if session.discovery_request:
        discovery_request = f'<details><summary>Discovery GET request and response metadata</summary><pre>{_json(session.discovery_request)}</pre></details>'
    token_panel = ""
    if session.last_token_request:
        token_panel = f'''<details><summary>Token exchange (credential values redacted)</summary>
          <h4>POST endpoint and redacted form fields</h4><pre>{_json(session.last_token_request)}</pre>
          <h4>Safe response metadata</h4><pre>{_json(session.last_token_response)}</pre></details>'''
    authorization_panel = ""
    if session.last_authorization_request:
        authorization_panel = f'<details><summary>Authorization request parameters (state hidden)</summary><pre>{_json(session.last_authorization_request)}</pre></details>'
    patient_response_panel = ""
    if session.patient_response is not None:
        patient_response_panel = f'<details><summary>Raw Patient.read response</summary><pre>{_json(session.patient_response)}</pre></details>'
    exports = ""
    if session.patient and session.patient_confirmed:
        paths = export_paths or []
        export_rows = "".join(f'''<li><code>{_e(path)}</code>
          <form method="post" action="/delete-export" class="inline-form"><input type="hidden" name="csrf" value="{_e(session.csrf_token)}">
          <input type="hidden" name="export_id" value="{_e(export_id)}"><label class="confirm"><input type="checkbox" name="confirm" value="yes" required> Confirm deletion</label>
          <button class="danger" type="submit">Delete this export</button></form></li>''' for export_id, path in paths)
        remaining = sum(bool(query.next_url) for query in session.queries)
        export_confirmation = ('''<label class="confirm"><input type="checkbox" name="confirm_export" value="yes" required>
          Save identifiable health records as unencrypted JSON on this device. Anyone with access to the running
          viewer can reopen them without signing in. Files may be included in backups.</label>''' if production else "")
        exports = f'''<section class="card"><p class="eyebrow">Optional local storage</p><h2>Export or delete local data</h2>
          <p>Export saves only the responses already fetched. {remaining} search(es) have more pages available.</p>
          <form method="post" action="/export"><input type="hidden" name="csrf" value="{_e(session.csrf_token)}">{export_confirmation}<button class="secondary" type="submit">Save raw responses to private local data folder</button></form>
          <p class="muted">Nothing is saved until you choose Export. Files contain health information, are written with owner-only permissions under the app's local data directory, and are not stored in the repository.</p>
          {f'<h3>Existing app exports</h3><ul class="export-list">{export_rows}</ul>' if export_rows else '<p class="muted">No app exports found.</p>'}</section>'''

    selected_sandbox_profile = SANDBOX_TEST_PATIENTS.get(session.selected_sandbox_test_patient_id or "")
    sandbox_profile_row = (f'<div><dt>Selected sandbox profile</dt><dd>{_e(selected_sandbox_profile["name"])}</dd></div>'
                           if config.mode == "sandbox" and selected_sandbox_profile else "")
    patient_card = f'''<section class="card"><p class="eyebrow">Authorized patient context</p><h2>{_e(patient_name(session.patient))}</h2>
      <dl class="facts"><div><dt>FHIR Patient ID</dt><dd><code>{_e(session.patient_id or "—")}</code></dd></div>
      {sandbox_profile_row}<div><dt>Identity check</dt><dd>{_e(patient_status)}</dd></div><div><dt>Granted scopes</dt><dd>{_e(session.granted_scope or "—")}</dd></div>
      <div><dt>Requested scopes</dt><dd>{_e(session.requested_scope or "—")}</dd></div>
      <div><dt>Token type</dt><dd>{_e(session.token_type or "—")}</dd></div><div><dt>Token time remaining</dt><dd>{_e(expires)}</dd></div></dl>
      {patient_response_panel}{disconnect}</section>''' if session.patient_id else ""

    summary = f'''<section class="card"><p class="eyebrow">Current connection</p><dl class="facts">
      <div><dt>Environment</dt><dd><span class="badge {mode_class}">{_e(mode_label)}</span></dd></div>
      <div><dt>FHIR base</dt><dd><code>{_e(active.fhir_base_url)}</code></dd></div>
      <div><dt>Client ID suffix</dt><dd><code>…{_e(client_suffix)}</code></dd></div>
      <div><dt>Redirect URI</dt><dd><code>{_e(active.redirect_uri)}</code></dd></div>
      </dl></section>'''

    request_history = _request_table(session.request_history[-20:], "Patient and recent FHIR requests")
    coverage = _search_coverage(session, sandbox=sandbox)
    controls = connect + patient_card if session.queries else patient_card + connect
    technical_notice = ""
    if session.patient and (notice.startswith("Patient.read matched") or
                            (notice.startswith("All-selected request finished") and "failed" not in notice)
                            or notice.startswith("Binary read completed")):
        technical_notice, banner = banner, ""
    navigation = chart = ""
    progress = ""
    if session.patient:
        progress = f'''<section class="card" id="retrieval" hidden data-running="{int(session.retrieval is not None)}">
          <div class="retrieval-heading"><h2 role="status">Preparing retrieval…</h2>
            <span id="elapsed"></span><button type="button" class="secondary" disabled>Stop retrieval</button></div>
          <progress aria-label="Search groups processed"></progress>
          <div class="retrieval-counts"></div>
          <div class="muted">The bar tracks search groups, which vary in size. Total download size is unknown.
          Stopping keeps loaded records. Leave this tab open.</div>
        </section>'''
        navigation = '''<nav class="view-switch" aria-label="Patient views">
          <button type="button" data-view="chart" aria-pressed="true">Chart review</button>
          <button type="button" data-view="technical" aria-pressed="false">FHIR details</button></nav>'''
        chart = render_chart(session, collected, can_fetch_binary, sandbox, coverage)
    else:
        controls += coverage
    sidebar = f'''<aside class="sidebar"><section class="card"><p class="eyebrow">SMART discovery</p><h2>Server metadata</h2>{discovery_request}{discovery_json}</section>
      {authorization_panel}{token_panel}<section class="card"><p class="eyebrow">Redacted event trace</p><h2>OAuth and FHIR steps</h2>{_event_list(session)}</section>
      <section class="card"><p class="eyebrow">How this flow works</p><ol><li>Discover server endpoints and capabilities.</li><li>Send a standalone authorization request with state and a PKCE S256 challenge.</li><li>Validate the callback state, then redeem the one-time code with its verifier.</li><li>Use the in-memory bearer token for patient-scoped FHIR GET requests.</li></ol><p class="muted">Codes, state values, verifiers, tokens, cookies, and authorization headers are never displayed.</p></section></aside>'''
    if saved:
        mode_label = "SAVED EXPORT"
        mode_note = progress = controls = ""
        date = datetime.fromisoformat(saved["exported_at"]).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
        banner += f'''<div class="notice">Saved export · {_SOURCE_NAMES[saved["environment"]]} · {_e(date)}
          · Read-only · No live connection</div>'''
        summary = f'''<section class="card"><h2>{_e(patient_name(session.patient))}</h2>
          {patient_response_panel}<details><summary>Export manifest</summary><pre>{_json(saved)}</pre></details>
          <form method="post" action="/disconnect"><input type="hidden" name="csrf" value="{_e(session.csrf_token)}">
          <button class="secondary" type="submit">Close export</button></form></section>'''
        sidebar = f'<aside class="sidebar">{coverage}</aside>'
    content = f'''{banner}{progress}
      {f'<section id="chart">{chart}</section>' if chart else ""}
      <div id="technical">{technical_notice}{mode_note}<p class="privacy-note">Local session · Read-only FHIR access · {_e(mode_label)}</p>
      <div class="layout"><div class="primary">{exports}{summary}{overview_html}{controls}{comparison_html}{request_history}{queries}</div>
      {sidebar}</div>
      </div>'''
    return _page_shell(mode_switch, content, navigation)


def render_epic_authorization(authorization_url: str, *, production: bool = False) -> str:
    site = "MyChart (production)" if production else "Epic sandbox"
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
      <title>{site} sign-in</title><link rel="stylesheet" href="/static/app.css"><script src="/static/app.js" defer></script></head>
      <body><main><section class="card"><h1>Opening {site} sign-in</h1>
      <a id="epic-authorization-link" href="{_e(authorization_url)}">Continue to {site}</a>
      </section></main></body></html>'''


def render_mock_authorization(parameters: dict[str, object], csrf: str) -> str:
    safe = {**parameters, "code_challenge": "[PKCE challenge hidden]", "state": "[STATE HIDDEN]"}
    inputs = "".join(
        f'<input type="hidden" name="{_e(key)}" value="{_e(value)}">'
        for key, value in parameters.items()
    )
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Synthetic authorization</title><link rel="stylesheet" href="/static/app.css"></head>
      <body><main class="mock-page"><section class="card"><span class="badge mock">SYNTHETIC AUTHORIZATION SERVER</span><h1>Approve the local demo</h1>
      <p>This page stands in for an Epic authorization server. It uses only a synthetic patient and does not ask for credentials.</p>
      <h2>Authorization request parameters</h2><pre>{_json(safe)}</pre>
      <form method="post" action="/mock/authorize/approve"><input type="hidden" name="csrf" value="{_e(csrf)}">
      {inputs}<button type="submit">Authorize synthetic patient</button></form></section></main></body></html>'''
