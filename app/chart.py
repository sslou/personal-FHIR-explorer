"""Read-only chart review for the current browser session."""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from html import escape
from typing import Any

from .presets import ALL_AUTHORIZED_PRESET_KEY, ALL_SELECTED_PRESET_KEY, selected_query_presets
from .queries import document_attachments
from .record_fields import (binary_text, date_order, format_fhir_value, overview_fields,
                            patient_name, resource_summary)
from .records import LabPoint, Record, lab_trends
from .session_store import BrowserSession


def _title(record: Record) -> str:
    resource = record.resource
    title = resource.get("description") if record.section in {"Notes", "Appointments"} else None
    return str(title or format_fhir_value(resource.get("code")) or resource_summary(resource)[2]
               or resource.get("title") or record.section)


def _display_date(value: str) -> str:
    if value == "—":
        return "Undated"
    try:
        date = datetime.fromisoformat(value)
    except ValueError:
        return value
    day = date.strftime("%b %d, %Y")
    if "T" not in value:
        return day
    zone = date.tzname() or ""
    return f"{day} · {date:%H:%M} {zone}".strip()


def _trend_plot(points: list[LabPoint]) -> str:
    """Use elapsed time on the horizontal axis. The table retains all exact values."""
    start, end = points[0].instant, points[-1].instant
    if start == end:
        return '<p class="muted">A graph needs results from at least two different times.</p>'
    values = [p.value for p in points]
    low, high = min(values), max(values)
    span = high - low
    line, dots = [], []
    for point in points:
        x = 78 + 482 * ((point.instant - start) / (end - start))
        y = 108 if not span else 184 - 152 * (point.value - low) / span
        line.append(f"{x:.2f},{y:.2f}")
        tooltip = escape(f"{point.date} · {point.value} {point.unit}")
        dots.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="5"><title>{tooltip}</title></circle>')
    ticks = [(108, low)] if not span else [(32, high), (108, low + span / 2), (184, low)]
    grid = "".join(f'<line x1="78" x2="560" y1="{y}" y2="{y}"/>'
                   f'<text x="68" y="{y + 5}" text-anchor="end">{value:.7g}</text>'
                   for y, value in ticks)
    return f'''<svg viewBox="0 0 600 235" class="trend-plot" role="img"
        aria-label="Result over time. Exact dates and values follow in the table.">
        {grid}<polyline points="{' '.join(line)}"/>{''.join(dots)}
        <text x="78" y="218">{escape(points[0].date[:10])}</text>
        <text x="560" y="218" text-anchor="end">{escape(points[-1].date[:10])}</text></svg>'''


def _trends(series: list[list[LabPoint]]) -> str:
    options, charts = [], []
    for index, points in enumerate(series):
        name = escape(_title(points[-1].record))
        unit = escape(points[-1].unit)
        options.append(f'<option value="{index}">{name} · {unit} ({len(points)})</option>')
        rows = "".join(f'<tr><td>{escape(_display_date(p.date))}</td><td>{p.value} {unit}</td>'
                       f'<td><a href="#{escape(p.record.anchor)}">FHIR details</a></td></tr>'
                       for p in reversed(points))
        charts.append(f'''<article class="trend" hidden>
          {_trend_plot(points)}<table><thead><tr><th>Observation date</th><th>Result</th>
          <th>Source</th></tr></thead><tbody>{rows}</tbody></table></article>''')
    chooser = (f'<label>Lab test<select id="trend-test">{"".join(options)}</select></label>'
               if options else '<p>No eligible numeric lab results loaded.</p>')
    return f'''<div id="trend-view" hidden>{chooser}{"".join(charts)}
      <p class="muted">Trends use final, amended or corrected results with a date, test code and unit.
      Text, missing units, ranges and values such as &lt;5 stay in Results.</p></div>'''


def _note(record: Record, binaries: dict[str, dict[str, Any]], session: BrowserSession, can_read: bool) -> str:
    sections = []
    attachments = dict(document_attachments(record.resource))
    previews = {url: binary_text(binaries[url]) for url in attachments if url in binaries}
    default_url = None
    for url, text in previews.items():
        if not text:
            continue
        media_type = str(binaries[url].get("contentType", "")).partition(";")[0].strip().lower()
        if media_type in {"text/rtf", "application/rtf", "application/x-rtf"}:
            default_url = url
            break
        if default_url is None:
            default_url = url
    for url, label in attachments.items():
        if url in binaries:
            text = previews[url]
            content = escape(text) if text else "This format has no text preview."
            expanded = " open" if url == default_url else ""
            sections.append(f'<details class="note-copy"{expanded}><summary>{escape(label)}</summary>'
                            f'<div>{content}</div></details>')
        elif can_read and session.retrieval:
            sections.append(f'<p>{escape(label)} · Not loaded yet</p>')
        elif can_read:
            sections.append(f'''<form method="post" action="/fetch-binary">
              <input type="hidden" name="csrf" value="{escape(session.csrf_token)}">
              <input type="hidden" name="query_id" value="{escape(record.query.query_id)}">
              <input type="hidden" name="attachment" value="{escape(url)}">
              <button class="secondary" type="submit">Load {escape(label)}</button></form>''')
        else:
            message = "Not saved in this export" if session.saved_manifest else "Attachment access unavailable"
            sections.append(f'<p>{escape(label)} · {message}</p>')
    return "".join(sections) or '<p class="muted">No linked content in this document.</p>'


def render_chart_browser(records: list[Record], session: BrowserSession, can_read: bool) -> str:
    binaries = {q.attachment_reference: q.resources[0]["resource"] for q in session.queries
                if q.attachment_reference and q.resources}
    records.sort(key=lambda r: date_order(resource_summary(r.resource)[1]), reverse=True)
    series = lab_trends(records)
    series.sort(key=lambda points: len(points), reverse=True)
    trend_index = {p.record.anchor: i for i, points in enumerate(series) for p in points}
    counts = Counter(r.section for r in records)
    counts["Timeline"] = len(records)
    tabs = []
    for name in ("Timeline", "Notes", "Labs", "Vitals", "Medications", "Encounters",
                 "Problems", "Reports", "Appointments", "Other"):
        if name in {"Timeline", "Notes", "Labs"} or counts[name]:
            tabs.append(f'<button type="button" data-section="{name}" aria-pressed="{str(name == "Timeline").lower()}">'
                        f'{name} <span>{counts[name]}</span></button>')
    buttons, panels = [], []
    for record in records:
        resource = record.resource
        _, date, _, value = resource_summary(resource)
        title = escape(_title(record))
        section = record.section
        caption = escape(record.query.label) if section == "Other" else section
        short_date = escape(_display_date(date[:10]))
        anchor = escape(record.anchor)
        fields = overview_fields(resource, value)
        subtitle = value
        if section == "Notes":
            value = str(resource.get("docStatus") or resource.get("status") or "—")
            if resource.get("status") in {"entered-in-error", "superseded"}:
                value = resource["status"]
            fields = [(k, v) for k, v in fields if k == "Author"]
            author = format_fhir_value(resource.get("author"))
            links = document_attachments(resource)
            loaded = any(url in binaries for url, _ in links)
            availability = "Loaded" if loaded else "Not loaded"
            subtitle = " · ".join(filter(None, (author, availability if links else "No attachment")))
        if resource.get("resourceType") == "Observation":
            quantity = resource.get("valueQuantity")
            if isinstance(quantity, dict) and "value" in quantity and not (quantity.get("unit") or quantity.get("code")):
                value += " · Unit not supplied"
            components = [f'{format_fhir_value(c.get("code"))} {format_fhir_value(c["valueQuantity"])}'
                          for c in resource.get("component", []) if "valueQuantity" in c]
            if components and value == resource.get("status"):
                value = " · ".join(components)
            subtitle = value
            for ref in resource.get("referenceRange", []):
                bounds = " · ".join(f"{k.title()} {format_fhir_value(ref[k])}" for k in ("low", "high") if k in ref)
                if ref.get("text") or bounds:
                    fields.append(("Reference range", str(ref.get("text") or bounds)))
        extra = "".join(f'<div><dt>{escape(k)}</dt><dd>{escape(v)}</dd></div>' for k, v in fields)
        body = _note(record, binaries, session, can_read) if section == "Notes" else ""
        trend = (f'<button type="button" class="secondary" data-trend="{trend_index[record.anchor]}">'
                 'View trend</button>' if record.anchor in trend_index else "")
        buttons.append(f'''<button type="button" class="record-row" data-category="{section}"
            aria-controls="detail-{anchor}" aria-pressed="false">
            <span><b>{caption}</b><time>{short_date}</time></span>
            <strong>{title}</strong><span>{escape(subtitle)}</span></button>''')
        panels.append(f'''<article class="record-detail" id="detail-{anchor}" hidden>
          <div class="detail-label"><span>{caption}</span><a href="#{anchor}">FHIR details ↗</a></div>
          <h2>{title}</h2><time>{escape(_display_date(date))}</time>
          <div class="record-value">{escape(value)} {trend}</div>
          <dl class="record-fields">{extra}</dl>{body}</article>''')
    return f'''<div class="chart-browser">
      <nav class="chart-tabs" aria-label="Record categories">{"".join(tabs)}</nav>
      <div class="chart-tools">
        <label id="chart-filter">Search <input type="search" placeholder="Search loaded records" autocomplete="off"></label>
        <span id="chart-count" aria-live="polite"></span>
        <div id="lab-options" hidden>
          <button type="button" aria-pressed="true">Results</button>
          <button type="button" aria-pressed="false">Trends</button>
        </div>
      </div>
      <div id="chart-results"><div class="record-list">{"".join(buttons)}</div>
        <div class="chart-reader">{"".join(panels)}</div></div>
      <p id="chart-empty" hidden></p>{_trends(series)}</div>'''


def render_chart(session: BrowserSession, collected: list[Record], can_read: bool,
                 sandbox: bool, coverage: str) -> str:
    patient = session.patient or {}
    name = patient_name(patient)
    initials = "".join(word[0].upper() for word in name.split()[:2])
    groups = selected_query_presets(session.enabled_api_variants, sandbox=sandbox)
    heading = f'''<div class="patient-strip"><span class="initials" aria-hidden="true">{escape(initials)}</span>
        <div><h2>{escape(name)}</h2><span>DOB {escape(str(patient.get("birthDate", "—")))}</span></div>
        <div class="chart-id">Patient ID <strong>{escape(session.patient_id or "")}</strong></div>
        <form method="post" action="/disconnect"><input type="hidden" name="csrf" value="{escape(session.csrf_token)}">
        <button class="secondary" type="submit">{"Close export" if session.saved_manifest else "Disconnect"}</button></form></div>'''
    if session.saved_manifest:
        records = [r for r in collected if r.resource.get("resourceType") != "Binary"]
        warnings = sum(bool(q.incomplete_reason) for q in session.queries)
        status = f"Retrieval status · {len(records)} records saved"
        if warnings:
            status += f" · {warnings} incomplete requests"
        browser = render_chart_browser(records, session, False) if records else '<p>No chart records in this export.</p>'
        return f'{heading}<div class="chart-progress"><details><summary>{status}</summary>{coverage}</details></div>{browser}'
    if not session.access_token:
        load = '<p class="warning">Session expired. Disconnect and sign in again to load more records.</p>'
    elif not groups:
        load = '<p class="warning">No searches available. Disconnect to select APIs and review consent.</p>'
    else:
        confirmation = "" if session.patient_confirmed else '''<label class="patient-confirm">
            <input type="checkbox" name="confirm_patient" value="yes" required>
            I checked the name and patient ID above.</label>'''
        load = f'''<form method="post" action="/query" class="chart-load">
          <input type="hidden" name="csrf" value="{escape(session.csrf_token)}">
          {confirmation}<label>Page size <input name="count" type="number" min="1" max="200" value="50"></label>
          <button type="submit" name="preset" value="{ALL_SELECTED_PRESET_KEY}">Load selected records</button>
          <button type="submit" name="preset" value="{ALL_AUTHORIZED_PRESET_KEY}">Retrieve all authorized records</button></form>'''
    if not session.queries:
        return f'''{heading}<section class="card chart-start"><h2>Review patient and load records</h2>
          <p>Load selected records fetches one page per search and up to five attachments.
          Retrieve all follows pages and linked attachments for authorized selections within session limits.
          Check Retrieval status for exclusions and remaining pages.</p>{load}{coverage}</section>'''
    paging = []
    for query in session.queries:
        if query.next_url and session.access_token:
            paging.append(f'<button class="secondary" form="next-{escape(query.query_id)}" type="submit">'
                          f'Load more · {escape(query.label)}</button>')
    failed = sum(bool(q.partial_reason) for q in session.queries)
    limited = sum(not q.partial_reason and bool(q.results_limited or (q.incomplete_reason and not q.next_url))
                  for q in session.queries)
    records = [r for r in collected if r.resource.get("resourceType") != "Binary"]
    summary = [f"{len(records)} record{'s' if len(records) != 1 else ''} loaded"]
    if paging:
        summary.append(f"{len(paging)} with more pages")
    if limited:
        summary.append(f"{limited} with warnings")
    if failed:
        summary.append(f"{failed} failed or interrupted")
    skipped = set(selected_query_presets(session.selected_api_variants, sandbox=sandbox)) - set(groups)
    if skipped:
        summary.append(f"{len(skipped)} without permission")
    return f'''{heading}
      <div class="chart-progress"><details><summary>Retrieval status · {" · ".join(summary)}</summary>
        {coverage}<p class="muted">Run the selected searches again for one page or all available pages.</p>{load}</details>
        <div class="chart-pages">{"".join(paging)}</div></div>
      {render_chart_browser(records, session, can_read)}'''
