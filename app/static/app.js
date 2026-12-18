"use strict";

document.querySelector(".mode-switch[data-confirm-switch]")?.addEventListener("submit", event => {
  if (event.submitter?.value === "saved" &&
      !window.confirm("Switch to Saved Exports? This disconnects the current session and clears unsaved records.")) {
    event.preventDefault();
  }
});

const epicAuthorizationLink = document.querySelector("#epic-authorization-link");
if (epicAuthorizationLink) {
  window.location.replace(epicAuthorizationLink.href);
}

document.addEventListener("input", (event) => {
  const input = event.target;
  if (!(input instanceof HTMLInputElement) || !input.classList.contains("resource-filter")) return;
  const section = input.closest(".query-result");
  if (!section) return;
  const needle = input.value.trim().toLowerCase();
  for (const row of section.querySelectorAll("tbody tr[data-search]")) {
    row.hidden = needle !== "" && !row.dataset.search.includes(needle);
  }
});

function updateQueryParameters() {
  const preset = document.querySelector('select[name="preset"]');
  if (!preset) return;
  const selected = preset.selectedOptions[0];
  const support = {
    code: selected.dataset.code === "true",
    date: selected.dataset.date === "true",
    sort: selected.dataset.sort === "true",
  };
  for (const field of document.querySelectorAll(".query-parameter[data-parameter]")) {
    const visible = support[field.dataset.parameter] === true;
    field.hidden = !visible;
    const input = field.querySelector("input, select");
    if (input) input.disabled = !visible;
  }
  const note = document.querySelector("#preset-note");
  if (note) {
    note.textContent = selected.dataset.note || "";
    note.hidden = !note.textContent;
  }
}

document.addEventListener("change", (event) => {
  if (event.target instanceof HTMLSelectElement && event.target.name === "preset") {
    updateQueryParameters();
  }
});

const apiChoices = document.querySelectorAll('.api-connect-form input[name^="api_"][type="checkbox"]');
function updateApiCount() {
  const counter = document.querySelector("#api-count");
  if (!counter) return;
  const selected = [...apiChoices].filter(input => input.checked);
  counter.textContent = `Patient demographics + ${selected.length} API selections`;
}
updateApiCount();
document.querySelector(".api-connect-form")?.addEventListener("change", updateApiCount);

document.addEventListener("click", (event) => {
  const button = event.target instanceof Element
    ? event.target.closest("button[data-api-action]")
    : null;
  if (!button) return;
  const chart = ["api_obs_labs", "api_document_references", "api_binary_notes"];
  for (const input of apiChoices) {
    input.checked = button.dataset.apiAction === "select-all" ||
      (button.dataset.apiAction === "defaults" && input.hasAttribute("data-api-default")) ||
      (button.dataset.apiAction === "chart" && chart.includes(input.name));
  }
  updateApiCount();
});

document.addEventListener("DOMContentLoaded", updateQueryParameters);

let chartListeners;

function refreshChart(content, final = false) {
  const chart = document.querySelector("#chart");
  const category = chart.querySelector('[data-section][aria-pressed="true"]')?.dataset.section;
  const selected = chart.querySelector('.record-row[aria-pressed="true"]')?.getAttribute("aria-controls");
  const filter = chart.querySelector("#chart-filter input");
  const focus = document.activeElement;
  const listTop = chart.querySelector(".record-list")?.scrollTop ?? 0;
  const readerTop = chart.querySelector(".chart-reader")?.scrollTop ?? 0;
  const notes = [...chart.querySelectorAll(".record-detail:not([hidden]) .note-copy")].map(item => item.open);
  const trend = chart.querySelector("#trend-view:not([hidden]) .trend:not([hidden]) a")?.hash;
  if (final) {
    document.querySelector("main").replaceWith(content.querySelector("main"));
    updateQueryParameters();
  } else {
    const browser = chart.querySelector(".chart-browser");
    if (browser) browser.replaceWith(content);
    else chart.append(content);
  }
  const updated = document.querySelector("#chart");
  setupChart(updated, {category, selected, search: filter?.value, trend});
  const input = updated.querySelector("#chart-filter input");
  if (filter && focus === filter && input) {
    input.focus({preventScroll: true});
    input.setSelectionRange(filter.selectionStart, filter.selectionEnd);
  }
  const list = updated.querySelector(".record-list");
  if (list) {
    list.scrollTop = listTop;
    updated.querySelector(".chart-reader").scrollTop = readerTop;
    // A newly loaded RTF copy can change which preview opens by default.
    const copies = updated.querySelectorAll(".record-detail:not([hidden]) .note-copy");
    if (copies.length === notes.length && copies[0]?.closest(".record-detail").id === selected) {
      copies.forEach((item, index) => { item.open = notes[index]; });
    }
  }
}

async function monitorRetrieval(form, submitter) {
  const progressPanel = document.querySelector("#retrieval");
  const body = form && new URLSearchParams(new FormData(form, submitter));
  const csrf = document.querySelector('input[name="csrf"]').value;
  const stop = progressPanel.querySelector("button");
  const title = progressPanel.querySelector("h2");
  const bar = progressPanel.querySelector("progress");
  const counts = progressPanel.querySelector(".retrieval-counts");
  let run, timer, done = false, lastChart = 0, lastRequest = -1;
  progressPanel.hidden = false;
  document.querySelector("main > .notice")?.remove();
  document.querySelector('[data-view="chart"]').click();
  const buttons = document.querySelectorAll('button[type="submit"]:not(:disabled), [data-view="technical"]');
  buttons.forEach(button => button.disabled = true);
  stop.onclick = async () => {
    stop.disabled = true;
    title.textContent = "Stopping after the current request…";
    try {
      const response = await fetch("/retrieval/stop", {method: "POST", body: new URLSearchParams({csrf, run})});
      if (!response.ok) throw new Error();
    } catch {
      title.textContent = "Could not confirm stop. Check retrieval status.";
      stop.disabled = false;
    }
  };

  async function poll() {
    try {
      const update = Date.now() - lastChart >= 3000 && !document.hidden;
      const url = update ? "/retrieval?chart=true&since=" + lastRequest : "/retrieval";
      const response = await fetch(url, {headers: {"X-CSRF-Token": csrf}});
      if (done) return;
      if (response.status === 403) return location.replace("/");
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (done) return;
      if (!data.active) {
        if (!form) return location.replace("/");
      } else {
        run = data.run;
        stop.disabled = data.stopping;
        const label = data.stopping ? "Stopping after the current request…" : "Retrieving " + data.current;
        if (title.textContent !== label) title.textContent = label;
        bar.max = data.groups;
        bar.value = data.processed;
        const seconds = String(data.elapsed % 60).padStart(2, "0");
        progressPanel.querySelector("#elapsed").textContent = Math.floor(data.elapsed / 60) + ":" + seconds;
        const stats = [
          data.processed + " / " + data.groups + " groups processed",
          data.pages + " page requests",
          data.records.toLocaleString() + " records loaded",
          data.attachments + " / " + data.links + " known attachments",
          (data.bytes < 1048576 ? Math.ceil(data.bytes / 1024) + " KiB" :
            (data.bytes / 1048576).toFixed(2) + " MiB") + " received this session"
        ];
        counts.replaceChildren(...stats.map(stat => {
          const span = document.createElement("span");
          span.textContent = stat;
          return span;
        }));
        if (update) lastChart = Date.now();
        if (data.chart && data.requests !== lastRequest) {
          refreshChart(new DOMParser().parseFromString(data.chart, "text/html").querySelector(".chart-browser"));
          lastRequest = data.requests;
        }
      }
    } catch {
      title.textContent = "Progress unavailable. Retrying…";
    }
    if (!done) timer = setTimeout(poll, 1000);
  }

  if (!form) return poll();
  timer = setTimeout(poll, 350);
  let page;
  try {
    const response = await fetch("/query", {method: "POST", body});
    if (!response.ok) throw new Error();
    page = new DOMParser().parseFromString(await response.text(), "text/html");
  } catch {
    // The POST may still be running. Observe it without resubmitting.
    form = null;
    title.textContent = "Checking retrieval status…";
    return;
  }
  done = true;
  clearTimeout(timer);
  if (!page.querySelector("#chart") || page.querySelector('input[name="csrf"]')?.value !== csrf) {
    return location.replace("/");
  }
  buttons.forEach(button => button.disabled = false);
  refreshChart(page, true);
}

document.addEventListener("submit", event => {
  const form = event.target;
  if (new URL(form.action).pathname !== "/query") return;
  const preset = form.querySelector("select[name=preset]")?.value ?? event.submitter?.value;
  const panel = document.querySelector("#retrieval");
  if (preset !== "all-authorized" || !panel) return;
  event.preventDefault();
  if (panel.hidden) monitorRetrieval(form, event.submitter);
});

function setupChart(chart, previous) {
  chartListeners?.abort();
  chartListeners = new AbortController();
  const options = {signal: chartListeners.signal};
  const technical = document.querySelector("#technical");
  const views = document.querySelectorAll("[data-view]");
  const tabs = [...chart.querySelectorAll("[data-section]")];
  const rows = [...chart.querySelectorAll(".record-row")].map(button => {
    const panel = document.getElementById(button.getAttribute("aria-controls"));
    return {button, panel, search: (button.textContent + " " + panel.textContent).toLowerCase()};
  });
  const list = chart.querySelector("#chart-results");
  const filter = chart.querySelector("#chart-filter input");
  const empty = chart.querySelector("#chart-empty");
  const count = chart.querySelector("#chart-count");
  const labOptions = chart.querySelector("#lab-options");
  const trendView = chart.querySelector("#trend-view");
  const tests = chart.querySelector("#trend-test");
  let category = "Timeline";
  let active = null;

  function showView(name) {
    chart.hidden = name !== "chart";
    technical.hidden = name !== "technical";
    for (const view of views) view.setAttribute("aria-pressed", String(view.dataset.view === name));
  }
  for (const button of views) button.addEventListener("click", () => {
    showView(button.dataset.view);
    window.scrollTo(0, 0);
  }, options);

  // Only generated anchors are used for navigation. Search text and chart data stay in memory.
  chart.addEventListener("click", event => {
    const link = event.target.closest('a[href^="#"]');
    if (!link) return;
    const target = document.getElementById(link.hash.slice(1));
    if (!target || !technical.contains(target)) return;
    event.preventDefault();
    showView("technical");
    if (target instanceof HTMLDetailsElement) {
      target.open = true;
      target.closest(".resource-details").open = true;
    }
    target.tabIndex = -1;
    target.focus({preventScroll: true});
    target.scrollIntoView({block: "center"});
  }, options);

  function selectRecord(row) {
    if (active) {
      active.panel.hidden = true;
      active.button.setAttribute("aria-pressed", "false");
    }
    active = row;
    if (!active) return;
    active.panel.hidden = false;
    active.button.setAttribute("aria-pressed", "true");
    active.panel.parentElement.scrollTop = 0;
  }

  function filterRecords() {
    const needle = filter.value.trim().toLowerCase();
    const visible = rows.filter(row => {
      const match = (category === "Timeline" || row.button.dataset.category === category) &&
        row.search.includes(needle);
      row.button.hidden = !match;
      return match;
    });
    if (!visible.includes(active)) selectRecord(visible[0]);
    count.textContent = `${visible.length} ${needle ? "matching" : "loaded"}`;
    empty.textContent = needle ? "No matching records. Try another search." :
      "No records loaded here. Check Retrieval status for available searches, permissions and additional pages.";
    empty.hidden = visible.length > 0;
    list.hidden = !visible.length;
  }

  function showTrends(enabled) {
    trendView.hidden = !enabled;
    filter.parentElement.hidden = enabled;
    count.hidden = enabled;
    labOptions.firstElementChild.setAttribute("aria-pressed", String(!enabled));
    labOptions.lastElementChild.setAttribute("aria-pressed", String(enabled));
    if (!enabled) {
      filterRecords();
      return;
    }
    list.hidden = empty.hidden = true;
    trendView.querySelectorAll(".trend").forEach((view, index) => {
      view.hidden = index !== tests.selectedIndex;
    });
  }

  function selectTab(tab) {
    category = tab.dataset.section;
    tabs.forEach(item => item.setAttribute("aria-pressed", String(item === tab)));
    labOptions.hidden = category !== "Labs";
    filter.value = "";
    selectRecord(null);
    showTrends(false);
    chart.querySelector(".record-list").scrollTop = 0;
  }

  for (const tab of tabs) tab.addEventListener("click", () => selectTab(tab));
  for (const row of rows) row.button.addEventListener("click", () => selectRecord(row));
  filter?.addEventListener("input", filterRecords);
  labOptions?.firstElementChild.addEventListener("click", () => showTrends(false));
  labOptions?.lastElementChild.addEventListener("click", () => showTrends(true));
  tests?.addEventListener("change", () => showTrends(true));
  chart.addEventListener("click", event => {
    const button = event.target.closest("[data-trend]");
    if (!button) return;
    if (category !== "Labs") selectTab(tabs.find(tab => tab.dataset.section === "Labs"));
    tests.value = button.dataset.trend;
    showTrends(true);
  }, options);

  // A POST redirects to the same page. Preserve the view without storing patient data.
  document.addEventListener("submit", event => {
    const form = event.target;
    const path = new URL(form.action).pathname;
    if (!["/query", "/next-page", "/fetch-binary", "/export", "/delete-export"].includes(path)) return;
    const fragment = chart.hidden ? "fhir" : category;
    const selection = path === "/fetch-binary" && active ? "/" + active.panel.id : "";
    form.action = path + "#" + fragment + selection;
  }, options);
  const [fragment, panelId] = location.hash.slice(1).split("/");
  showView(!previous && fragment === "fhir" ? "technical" : "chart");
  if (tabs.length) {
    selectTab(tabs.find(tab => tab.dataset.section === (previous?.category || fragment)) || tabs[0]);
    if (previous?.search) {
      filter.value = previous.search;
      filterRecords();
    }
    const selected = rows.find(row => row.panel.id === (previous?.selected || panelId) && !row.button.hidden);
    if (selected) selectRecord(selected);
    if (previous?.trend && tests) {
      const index = [...trendView.querySelectorAll(".trend")].findIndex(item =>
        [...item.querySelectorAll("a")].some(link => link.hash === previous.trend));
      if (index >= 0) {
        tests.selectedIndex = index;
        showTrends(true);
      }
    }
  }
}

if (document.querySelector("#chart")) setupChart(document.querySelector("#chart"));
if (document.querySelector('#retrieval[data-running="1"]')) monitorRetrieval(null);
