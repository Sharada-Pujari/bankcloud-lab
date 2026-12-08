"use strict";

const $ = (id) => document.getElementById(id);
const emptyWorkspace = () => ({ services: [], drafts: [], changes: [], audit: [] });
const state = { actor: null, identities: [], mode: "offline", tab: "desk", busy: false, data: emptyWorkspace() };
const tabs = { desk: "Operations desk", queue: "Change queue", audit: "Audit trail" };
const events = {
  draft_prepared: "Draft prepared", draft_discarded: "Draft discarded",
  change_submitted: "Change submitted", change_approved: "Change approved", change_rejected: "Change rejected",
};
const labels = {
  healthy: "Healthy", degraded: "Degraded", unknown: "No telemetry", pending: "Awaiting submission",
  pending_review: "Pending review", approved: "Approved", rejected: "Rejected", ok: "OK",
  blocked: "Blocked", denied: "Not available", unavailable: "Unavailable",
  answered: "Answered", clarify: "Needs clarification", incomplete: "Incomplete",
  awaiting_submission: "Awaiting submission",
};
const prompts = [
  ["Prepare Payments API change", "Prepare a production change for Payments API."],
  ["Check Core Ledger health", "Check the health of Core Ledger."],
  ["Find a runbook", "Show the Identity Gateway runbook."],
  ["Look up CHG-1042", "What is the status of CHG-1042?"],
];
const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" });
const formatTime = (date) => `${dateFormat.format(new Date(date))} UTC`;
const initials = (actor) => actor.name.split(" ").map((word) => word[0]).join("");

function el(tag, className = "", text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function icon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const node = document.createElementNS(ns, "svg");
  const use = document.createElementNS(ns, "use");
  node.setAttribute("class", "icon");
  node.setAttribute("aria-hidden", "true");
  use.setAttribute("href", `#i-${name}`);
  node.append(use);
  return node;
}

function button(text, className, action) {
  const node = el("button", className, text);
  node.type = "button";
  if (action) node.addEventListener("click", action);
  return node;
}

function pill(status) {
  const node = el("span", `status ${status}`);
  node.append(el("span", "dot"), document.createTextNode(labels[status] || status));
  return node;
}

async function call(path, { body, asCurrent = true } = {}) {
  const headers = {};
  if (asCurrent && state.actor) headers["X-BankCloud-Actor"] = state.actor.id;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch(`/api/${path}`, {
    method: body === undefined ? "GET" : "POST", headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(42000),
  });
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.error || "The lab did not complete that request.");
    error.status = response.status;
    error.code = result.code;
    throw error;
  }
  return result;
}

function notice(text = "", error = false) {
  const bar = $("notice");
  bar.textContent = text;
  bar.hidden = !text;
  bar.classList.toggle("error", error);
}

function setBusy(busy) {
  state.busy = busy;
  $("identity-button").disabled = busy;
  $("send-button").disabled = busy;
  $("message").disabled = busy || !state.actor;
  $("identity-close").disabled = busy;
  $("sign-out").disabled = busy;
  $("identities").querySelectorAll("button").forEach((item) => { item.disabled = busy; });
  $("starter-prompts").querySelectorAll("button").forEach((item) => { item.disabled = busy; });
}

function activate(tab) {
  state.tab = tab;
  for (const id of Object.keys(tabs)) $(`view-${id}`).hidden = id !== tab;
  document.querySelectorAll("[data-tab]").forEach((node) => {
    if (node.dataset.tab === tab) node.setAttribute("aria-current", "page");
    else node.removeAttribute("aria-current");
  });
  $("breadcrumb").textContent = tabs[tab];
}

function toggleIdentityDialog(open) {
  const dialog = $("identity-dialog");
  $("identity-close").hidden = !state.actor;
  $("sign-out").hidden = !state.actor;
  $("identity-error").hidden = true;
  if (open && !dialog.open) dialog.showModal();
  if (!open && dialog.open) dialog.close();
}

function setActor(actor) {
  state.actor = actor;
  state.data = emptyWorkspace();
  $("actor-initials").textContent = actor ? initials(actor) : "—";
  $("actor-name").textContent = actor ? actor.name : "Choose identity";
  $("actor-role").textContent = actor ? actor.team : "Demo workspace";
  $("identity-button").setAttribute("aria-label", actor ? `Switch demo identity, signed in as ${actor.name}` : "Choose demo identity");
  $("message").value = "";
  $("conversation").replaceChildren();
  showDraft(null);
  if (actor) {
    const intro = actor.role === "reviewer"
      ? "Review submitted requests in the Change queue. You can also ask me for service health, runbooks, or a request by reference."
      : "Ask me to check a service, find a runbook, or prepare a change draft. I’ll show the evidence I used and wait for you to submit.";
    addMessage("assistant", `Welcome, ${actor.name.split(" ")[0]}. ${intro}`);
  }
  renderPrompts();
  showTrace(null);
  renderWorkspace();
  setBusy(state.busy);
  toggleIdentityDialog(!actor);
}

function renderIdentities() {
  const entries = state.identities.map((actor) => {
    const node = button("", "identity-option", () => runSessionAction(actor));
    const content = el("span");
    content.append(el("strong", "", actor.name), el("small", "", `${actor.team} · ${actor.role === "reviewer" ? "Reviewer" : "Operator"}`));
    node.append(el("span", "avatar", initials(actor)), content, icon("arrow"));
    return node;
  });
  $("identities").replaceChildren(...entries);
}

async function runSessionAction(actor) {
  if (state.busy) return;
  setBusy(true);
  try {
    if (actor) {
      const { actor: signedIn } = await call("session", { body: { actor: actor.id }, asCurrent: false });
      setActor(signedIn);
      activate(signedIn.role === "reviewer" ? "queue" : "desk");
      notice();
      await syncWorkspace();
    } else {
      await call("logout", { body: {}, asCurrent: false });
      setActor(null);
      activate("desk");
      notice();
    }
  } catch (error) {
    $("identity-error").textContent = error.message;
    $("identity-error").hidden = false;
  } finally {
    setBusy(false);
  }
}

function renderPrompts() {
  const set = state.actor?.role === "reviewer" ? prompts.slice(1) : prompts;
  $("starter-prompts").replaceChildren(...set.map(([label, message]) => {
    const node = button(label, "prompt", () => sendMessage(message));
    node.append(icon("arrow"));
    return node;
  }));
}

function addMessage(role, text, reply) {
  const row = el("div", `message ${role}`);
  if (role === "assistant") {
    const marker = el("span", "chat-mark");
    marker.append(icon("spark"));
    row.append(marker);
  }
  const body = el("div", "message-body");
  body.append(el("p", "message-text", text));
  if (reply?.sources.length) {
    for (const source of reply.sources) {
      const details = el("details", "sources");
      const list = el("ul");
      list.append(...source.checks.map((check) => el("li", "", check)));
      details.append(el("summary", "", `${source.ref} · ${source.title}`), list);
      body.append(details);
    }
  }
  row.append(body);
  const conversation = $("conversation");
  conversation.append(row);
  conversation.scrollTop += row.getBoundingClientRect().top - conversation.getBoundingClientRect().top - 15;
  return row;
}

function showTrace(reply) {
  const trace = $("trace");
  trace.replaceChildren();
  if (!reply?.trace.length) {
    const wrapper = el("div", "trace-empty");
    wrapper.append(icon("sliders"), el("span", "", reply
      ? `${labels[reply.outcome] || "Finished"}. No tools ran for this request.`
      : "Run a prompt to see its tool calls, results, and policy checks here."));
    trace.append(wrapper);
    return;
  }
  const list = el("ol");
  for (const step of reply.trace) {
    const item = el("li");
    item.append(el("code", "", `${step.step}. ${step.tool}`), pill(step.status), el("p", "", `${step.detail} · ${step.ms} ms`));
    list.append(item);
  }
  const count = `${reply.trace.length} ${reply.trace.length === 1 ? "tool" : "tools"}`;
  trace.append(el("p", "trace-summary", `${count} · ${labels[reply.outcome]} · ${reply.duration_ms} ms`), list);
}

async function recover(error) {
  if (error.status === 401 || error.code === "identity_changed") {
    setActor(null);
    if (error.code === "identity_changed") {
      $("identity-error").textContent = "The demo identity changed in another tab. Choose an identity to continue here.";
      $("identity-error").hidden = false;
    }
    return true;
  }
  return false;
}

async function sendMessage(message) {
  const prompt = message.trim();
  if (!prompt || state.busy) return;
  if (!state.actor) { toggleIdentityDialog(true); return; }
  if (state.tab !== "desk") activate("desk");
  setBusy(true);
  $("message").value = "";
  addMessage("user", prompt);
  const wait = addMessage("assistant", "Checking the available sources…");
  try {
    const reply = await call("assistant", { body: { message: prompt } });
    wait.remove();
    addMessage("assistant", reply.text, reply);
    showTrace(reply);
    if (reply.draft) {
      showDraft(reply.draft);
      await syncWorkspace();
    }
  } catch (error) {
    wait.remove();
    if (!await recover(error)) {
      addMessage("assistant", `The request did not complete: ${error.message}`);
      showTrace(null);
    }
  } finally {
    setBusy(false);
  }
}

async function syncWorkspace() {
  if (!state.actor) return;
  try {
    state.data = await call("workspace");
    renderWorkspace();
  } catch (error) {
    if (!await recover(error)) notice(`Workspace could not refresh: ${error.message}`, true);
  }
}

function renderWorkspace() {
  const { services, drafts, changes, audit } = state.data;
  const activeDraft = $("next-action").firstElementChild?.dataset.draft;
  if (activeDraft && !drafts.some((draft) => draft.id === activeDraft)) showDraft(null);
  const review = changes.filter((change) => change.status === "pending_review").length;
  $("metric-services").textContent = state.actor ? services.length : "—";
  $("metric-degraded").textContent = state.actor ? services.filter((item) => item.health === "degraded").length : "—";
  $("metric-review").textContent = state.actor ? review : "—";
  $("nav-count").textContent = review;
  $("nav-count").hidden = !review;
  $("inventory-list").replaceChildren(...services.map((service) => {
    const li = el("li");
    const checker = button("", "service", () => sendMessage(`Check the health of ${service.name}.`));
    const detail = el("span");
    detail.append(el("span", "service-name", service.name), el("span", "service-group", service.group));
    checker.append(detail, pill(service.health));
    li.append(checker);
    return li;
  }));
  $("queue-intro").textContent = state.actor?.role === "reviewer"
    ? "Evaluate submitted requests from both operators and record an independent decision."
    : "Pick up saved drafts and track requests you submitted.";
  $("drafts-panel").hidden = state.actor?.role !== "operator";
  $("drafts-list").replaceChildren(...(drafts.length ? drafts.map((draft) => draftCard(draft, false))
    : [el("p", "empty", "No saved drafts. Ask the assistant to prepare a production change.")]));
  $("changes-list").replaceChildren(...(changes.length ? changes.map(changeCard)
    : [el("p", "empty", "No submitted requests are visible to this identity yet.")]));
  if (audit.length) {
    $("audit-list").replaceChildren(...audit.map((entry) => {
      const row = el("li", "audit-item");
      const top = el("div", "row-top");
      const time = el("time", "", formatTime(entry.timestamp));
      time.dateTime = entry.timestamp;
      top.append(el("strong", "", `${events[entry.event]} · ${entry.reference}`), time);
      row.append(top, el("p", "row-details", `${entry.actor} · ${entry.summary}`));
      return row;
    }));
  } else {
    $("audit-list").replaceChildren(el("li", "empty", "No events have been recorded for this identity yet."));
  }
}

function showDraft(draft) {
  const slot = $("next-action");
  slot.hidden = !draft;
  if (draft) slot.replaceChildren(draftCard(draft, true));
  else slot.replaceChildren();
}

function draftCard(draft, pinned) {
  const card = el("div", pinned ? "draft-card" : "queue-item");
  if (pinned) card.dataset.draft = draft.id;
  const heading = el("div", "row-top");
  heading.append(el("h3", "", `${draft.name} · Production change`), pill(draft.status));
  const evidence = draft.evidence;
  const actions = el("div", "action-row");
  const submit = button("Submit for review", "button primary", () => actOnDraft(draft.id, "submit", actions));
  const discard = button("Discard draft", "button secondary", () => actOnDraft(draft.id, "discard", actions));
  actions.append(submit, discard);
  card.append(heading, el("p", "row-details", evidence.plan),
    el("p", "row-details", `Risk: ${evidence.risk} · ${evidence.window} · ${evidence.runbook}`),
    el("p", "row-details", `Expires ${formatTime(draft.expires_at)}`), actions);
  return card;
}

function changeCard(change) {
  const row = el("article", "queue-item");
  const top = el("div", "row-top");
  const title = el("div");
  title.append(el("h3", "", `${change.id} · ${change.name}`), el("p", "", `${change.owner} · ${formatTime(change.created_at)}`));
  top.append(title, pill(change.status));
  const evidence = change.evidence;
  row.append(top, el("p", "row-details", evidence.plan),
    el("p", "row-details", `Risk: ${evidence.risk} · ${evidence.window} · ${evidence.runbook}`));
  if (change.reviewer) {
    row.append(el("p", "row-details", `Reviewed by ${change.reviewer} · ${formatTime(change.decided_at)}`));
    if (change.reason) row.append(el("p", "row-details", change.reason));
  }
  if (change.status === "pending_review" && state.actor?.role === "reviewer") {
    const form = el("form", "review-form");
    const label = el("label", "", "Review note (required for rejection)");
    const note = el("input");
    note.maxLength = 280;
    note.id = `note-${change.id}`;
    label.htmlFor = note.id;
    const actions = el("div", "action-row");
    for (const [decision, text, style] of [["approved", "Approve request", "primary"], ["rejected", "Reject request", "danger"]]) {
      const control = el("button", `button ${style}`, text);
      control.type = "submit";
      control.value = decision;
      actions.append(control);
    }
    const error = el("p", "field-error");
    error.setAttribute("role", "alert");
    error.hidden = true;
    form.append(label, note, actions, error);
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const outcome = event.submitter?.value;
      if (outcome) reviewChange(change.id, outcome, note.value, actions, error);
    });
    note.addEventListener("keydown", (event) => { if (event.key === "Enter") event.preventDefault(); });
    row.append(form);
  }
  return row;
}

function lockActions(box, lock) {
  box.querySelectorAll("button").forEach((control) => { control.disabled = lock; });
}

async function actOnDraft(id, action, actions) {
  if (state.busy) return;
  setBusy(true);
  lockActions(actions, true);
  try {
    const result = await call(`drafts/${id}/${action}`, { body: {} });
    const text = result.change ? `${result.change.id} submitted for independent review.` : "Draft discarded.";
    if ($("next-action").firstElementChild?.dataset.draft === id) showDraft(null);
    notice(text);
    if (result.change) activate("queue");
    await syncWorkspace();
  } catch (error) {
    if (!await recover(error)) notice(error.message, true);
  } finally {
    lockActions(actions, false);
    setBusy(false);
  }
}

async function reviewChange(id, outcome, reason, actions, errorNode) {
  if (state.busy) return;
  setBusy(true);
  lockActions(actions, true);
  errorNode.hidden = true;
  try {
    const { change } = await call(`changes/${id}/decision`, { body: { outcome, reason } });
    notice(`${change.id} ${change.status}. No deployment was run.`);
    await syncWorkspace();
  } catch (error) {
    if (!await recover(error)) {
      errorNode.textContent = error.message;
      errorNode.hidden = false;
    }
  } finally {
    lockActions(actions, false);
    setBusy(false);
  }
}

async function boot() {
  setBusy(true);
  try {
    const session = await call("session", { asCurrent: false });
    state.mode = session.mode;
    state.identities = session.identities;
    $("planner-text").textContent = state.mode === "nim" ? "NVIDIA NIM planner" : "Offline planner";
    $("hosted-demo-note").hidden = !session.hosted;
    renderIdentities();
    setActor(session.actor);
    if (session.actor?.role === "reviewer") activate("queue");
    await syncWorkspace();
  } catch (error) {
    notice(`Could not connect to the lab: ${error.message} Refresh this page to retry.`, true);
  } finally {
    setBusy(false);
  }
}

document.querySelectorAll("[data-tab]").forEach((nav) => nav.addEventListener("click", async () => {
  activate(nav.dataset.tab);
  if (!state.busy) await refresh();
}));
$("identity-button").addEventListener("click", () => toggleIdentityDialog(true));
$("identity-close").addEventListener("click", () => toggleIdentityDialog(false));
$("identity-dialog").addEventListener("cancel", (event) => { if (!state.actor || state.busy) event.preventDefault(); });
$("sign-out").addEventListener("click", () => runSessionAction(null));
$("composer").addEventListener("submit", (event) => { event.preventDefault(); sendMessage($("message").value); });

async function refresh() {
  if (state.busy) return;
  setBusy(true);
  try { await syncWorkspace(); } finally { setBusy(false); }
}

$("refresh-queue").addEventListener("click", refresh);
$("refresh-audit").addEventListener("click", refresh);
boot();
