"use strict";

const byId = (id) => document.getElementById(id);
const formatNumber = new Intl.NumberFormat("en").format;
const variants = ["A", "B"];
const fields = ["subject", "body"];
const audience = { group: document.body.dataset.campaignGroup, page: 1, search: "", status: "all" };
const draft = { revision: 0, generationId: null, examples: [], loaded: false };
const canEdit = byId("legacy-draft").dataset.canEdit === "yes";
let latestAudienceRequest = 0;
let searchTimer;

async function fetchJson(path, payload) {
  const init = payload === undefined ? undefined : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  };
  const response = await fetch(path, init);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status}).`);
  return data;
}

function node(tag, text, className) {
  const element = document.createElement(tag);
  element.textContent = text;
  if (className) element.className = className;
  return element;
}

function showAudience(data) {
  byId("active-group").textContent = data.name;
  byId("eligible-total").textContent = formatNumber(data.eligible);
  byId("excluded-total").textContent = formatNumber(data.excluded);
  byId("reach-fill").style.width = `${100 * data.eligible / data.total}%`;
  byId("group-profile").textContent =
    `Typical customer: ${data.days_since_order} days since last order, ${data.orders} delivered orders, ${data.visits} recent app visits.`;
  const reasons = Object.entries(data.reasons).map(([reason, count]) => {
    const item = document.createElement("li");
    item.append(node("span", reason), node("strong", formatNumber(count)));
    return item;
  });
  byId("reason-counts").replaceChildren(...reasons);
  const rows = data.members.map((customer) => {
    const row = document.createElement("tr");
    const status = document.createElement("td");
    status.append(node("span", customer.eligible ? "Eligible" : "Excluded",
      customer.eligible ? "pill eligible" : "pill excluded"));
    const reason = node("td", customer.eligible ? "Email opt-in, no open case or contact block" : customer.reasons.join(", "));
    if (customer.next_step) reason.append(node("p", customer.next_step, "helper"));
    row.append(node("td", customer.customer_id), status, reason);
    return row;
  });
  if (!rows.length) {
    const row = document.createElement("tr");
    const cell = node("td", "No customers match this filter.");
    cell.colSpan = 3;
    row.append(cell);
    rows.push(row);
  }
  byId("customer-rows").replaceChildren(...rows);
  byId("customer-matches").textContent = `${formatNumber(data.matches)} ${data.matches === 1 ? "match" : "matches"}`;
  byId("page-label").textContent = `Page ${data.page} of ${data.pages}`;
  byId("previous-page").disabled = data.page <= 1;
  byId("next-page").disabled = data.page >= data.pages;
  audience.page = data.page;
}

async function updateAudience() {
  const request = ++latestAudienceRequest;
  const params = new URLSearchParams({ page: audience.page, search: audience.search, status: audience.status });
  byId("audience-error").hidden = true;
  try {
    const data = await fetchJson(`/api/audience/${audience.group}?${params}`);
    if (request === latestAudienceRequest) showAudience(data);
  } catch (error) {
    if (request === latestAudienceRequest) {
      byId("audience-error").textContent = error.message;
      byId("audience-error").hidden = false;
    }
  }
}

function readCopy() {
  return Object.fromEntries(variants.map((variant) => [
    variant, Object.fromEntries(fields.map((field) => [field, byId(`${variant}-${field}`).value])),
  ]));
}

function writeCopy(copy) {
  for (const variant of variants) {
    for (const field of fields) byId(`${variant}-${field}`).value = copy[variant][field];
  }
}

function feedback(message, isError = false) {
  byId("draft-feedback").textContent = message;
  byId("draft-feedback").classList.toggle("error", isError);
}

function setBusy(busy) {
  for (const id of ["generate", "refresh-preview", "save"]) byId(id).disabled = !canEdit || busy || !draft.loaded;
  for (const variant of variants) {
    for (const field of fields) byId(`${variant}-${field}`).readOnly = !canEdit || busy || !draft.loaded;
  }
}

function showExample() {
  const example = draft.examples.find((row) => row.customer_id === byId("preview-customer").value);
  if (!example) return;
  byId("preview-reason").textContent = example.selected_category
    ? `${example.selected_category} leads with ${example.orders_per_top_category} orders.`
    : `General wording · ${example.wording_reason}.`;
  for (const variant of variants) {
    for (const field of fields) byId(`rendered-${variant}-${field}`).textContent = example[`${variant}_${field}`];
  }
}

function showPreview(preview) {
  const select = byId("preview-customer");
  const previous = select.value;
  draft.examples = preview.examples;
  const choices = draft.examples.map((example) => {
    const option = node("option", `${example.customer_id} · ${example.selected_category || "General wording"}`);
    option.value = example.customer_id;
    return option;
  });
  select.replaceChildren(...choices);
  if (choices.some((option) => option.value === previous)) select.value = previous;
  showExample();
  byId("preview-customer").disabled = false;
}

function showRevision() {
  byId("draft-status").textContent = draft.revision ? `Draft · Revision ${draft.revision}` : "Draft";
  byId("export").hidden = !draft.revision;
}

async function loadDraft() {
  setBusy(true);
  try {
    const data = await fetchJson("/api/draft");
    draft.revision = data.revision;
    draft.generationId = data.generation_id;
    writeCopy(data.copy);
    showPreview(data.preview);
    showRevision();
    draft.loaded = true;
    feedback(data.revision ? `Opened saved revision ${data.revision}.` : "Review the repeat-buyer email copy.");
  } catch (error) {
    feedback(error.message, true);
  } finally {
    setBusy(false);
  }
}

async function draftAction(action) {
  const copy = readCopy();
  const statusMessages = {
    generate: "Generating both versions…",
    preview: "Checking copy and updating previews…",
    save: "Validating and saving the draft…",
  };
  setBusy(true);
  feedback(statusMessages[action]);
  try {
    const payload = action === "generate" ? {} : { copy, revision: draft.revision, generation_id: draft.generationId };
    const data = await fetchJson(`/api/draft/${action}`, payload);
    if (action === "generate") {
      draft.generationId = data.generation_id;
      writeCopy(data.copy);
      feedback("Generated both versions. Review the preview before saving.");
    } else if (action === "save") {
      draft.revision = data.revision;
      showRevision();
      feedback(`Saved draft revision ${data.revision}.`);
    } else {
      feedback("Preview updated. Select a customer to compare the two versions.");
    }
    showPreview(data.preview);
  } catch (error) {
    feedback(error.message, true);
  } finally {
    setBusy(false);
  }
}

for (const button of document.querySelectorAll("[data-group]")) {
  button.addEventListener("click", () => {
    audience.group = button.dataset.group;
    audience.page = 1;
    for (const choice of document.querySelectorAll("[data-group]")) {
      choice.setAttribute("aria-pressed", String(choice === button));
    }
    updateAudience();
  });
}
byId("customer-filter").addEventListener("change", (event) => {
  audience.status = event.target.value;
  audience.page = 1;
  updateAudience();
});
byId("customer-search").addEventListener("input", (event) => {
  audience.search = event.target.value;
  audience.page = 1;
  clearTimeout(searchTimer);
  searchTimer = setTimeout(updateAudience, 220);
});
byId("previous-page").addEventListener("click", () => { audience.page -= 1; updateAudience(); });
byId("next-page").addEventListener("click", () => { audience.page += 1; updateAudience(); });
byId("preview-customer").addEventListener("change", showExample);
byId("generate").addEventListener("click", () => draftAction("generate"));
byId("refresh-preview").addEventListener("click", () => draftAction("preview"));
byId("save").addEventListener("click", () => draftAction("save"));
byId("draft-editors").addEventListener("input", () => feedback("Copy edited. Refresh the preview or save the draft."));
byId("preview-customer").disabled = true;

function updateNavigation() {
  const active = location.hash === "#draft" ? "#draft" : "#audience";
  for (const link of document.querySelectorAll(".rail nav a")) {
    if (link.hash === active) link.setAttribute("aria-current", "location");
    else link.removeAttribute("aria-current");
  }
}
window.addEventListener("hashchange", updateNavigation);
updateNavigation();
updateAudience();
loadDraft();
