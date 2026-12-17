"use strict";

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

document.addEventListener("submit", event => {
  const form = event.target;
  if (new URL(form.action).pathname !== "/query") return;
  if (form.getAttribute("aria-busy") === "true") {
    event.preventDefault();
    return;
  }
  const preset = form.querySelector("select[name=preset]")?.value ?? event.submitter?.value;
  if (preset !== "all-authorized") return;
  form.setAttribute("aria-busy", "true");
  const status = document.createElement("p");
  status.setAttribute("role", "status");
  status.textContent = "Retrieving authorized pages and attachments. Leave this tab open.";
  form.after(status);
});

function setupChart(chart) {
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
  });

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
  });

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
  });

  // A POST redirects to the same page. Preserve the view without storing patient data.
  document.addEventListener("submit", event => {
    const form = event.target;
    const path = new URL(form.action).pathname;
    if (!["/query", "/next-page", "/fetch-binary", "/export", "/delete-export"].includes(path)) return;
    const fragment = chart.hidden ? "fhir" : category;
    const selection = path === "/fetch-binary" && active ? "/" + active.panel.id : "";
    form.action = path + "#" + fragment + selection;
  });
  const [fragment, panelId] = location.hash.slice(1).split("/");
  showView(fragment === "fhir" ? "technical" : "chart");
  if (tabs.length) {
    selectTab(tabs.find(tab => tab.dataset.section === fragment) || tabs[0]);
    const selected = rows.find(row => row.panel.id === panelId && !row.button.hidden);
    if (selected) selectRecord(selected);
  }
}

const chart = document.querySelector("#chart");
if (chart) setupChart(chart);
