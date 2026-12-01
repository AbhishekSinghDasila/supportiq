// SupportIQ web client. Vanilla JS, no build step.
// Security: all user/AI content is rendered with textContent (never innerHTML) → no XSS sinks.
// Tokens live in sessionStorage for the demo; production should use an httpOnly-cookie BFF.
"use strict";

const API = "/api/v1";
const state = { tokens: null, me: null, selected: null, filter: "" };
const $ = (sel) => document.querySelector(sel);

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const c of children.flat()) if (c != null) node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return node;
}

function toast(msg, isError = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast" + (isError ? " error" : "");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add("hidden"), 3500);
}

async function api(path, { method = "GET", body, headers = {}, retry = true } = {}) {
  const h = { "Content-Type": "application/json", ...headers };
  if (state.tokens) h.Authorization = `Bearer ${state.tokens.access_token}`;
  const res = await fetch(API + path, { method, headers: h, body: body ? JSON.stringify(body) : undefined });
  if (res.status === 401 && retry && state.tokens?.refresh_token) {
    const r = await fetch(API + "/auth/refresh", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: state.tokens.refresh_token }) });
    if (r.ok) { setTokens(await r.json()); return api(path, { method, body, headers, retry: false }); }
    logout();
  }
  if (res.status === 204) return null;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const e = data.error || {};
    const detail = e.details?.map((d) => `${d.loc.at(-1)}: ${d.msg}`).join("; ");
    throw new Error(detail || e.message || `HTTP ${res.status}`);
  }
  return data;
}

function setTokens(t) { state.tokens = t; sessionStorage.setItem("siq_tokens", JSON.stringify(t)); }
function logout() { state.tokens = null; state.me = null; sessionStorage.removeItem("siq_tokens"); render(); }

const formData = (form) => Object.fromEntries(new FormData(form).entries());
const isStaff = () => state.me && state.me.role !== "customer";

// ------------------------------------------------------------------ auth
document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll(".tabs button").forEach((x) => x.classList.toggle("active", x === b));
  document.querySelectorAll(".tab-pane").forEach((p) => p.classList.toggle("hidden", p.dataset.pane !== b.dataset.tab));
}));

function bindAuthForm(id, path) {
  $(id).addEventListener("submit", async (ev) => {
    ev.preventDefault();
    try { setTokens(await api(path, { method: "POST", body: formData(ev.target) })); await boot(); }
    catch (e) { toast(e.message, true); }
  });
}
bindAuthForm("#login-form", "/auth/login");
bindAuthForm("#register-form", "/auth/tenants");
bindAuthForm("#signup-form", "/auth/signup");
$("#logout").addEventListener("click", logout);

// ------------------------------------------------------------------ tickets
$("#ticket-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  try {
    const t = await api("/tickets", { method: "POST", body: formData(ev.target),
      headers: { "Idempotency-Key": crypto.randomUUID() } });
    ev.target.reset(); toast("Ticket submitted — AI triage running…");
    state.selected = t.id; await refreshTickets();
  } catch (e) { toast(e.message, true); }
});
$("#status-filter").addEventListener("change", (ev) => { state.filter = ev.target.value; refreshTickets(); });

async function refreshTickets() {
  if (!state.me) return;
  const q = state.filter ? `?status=${encodeURIComponent(state.filter)}` : "";
  const list = await api(`/tickets${q}`);
  const ul = $("#ticket-list");
  ul.replaceChildren(...list.map((t) => el("li", { class: t.id === state.selected ? "active" : "",
      onclick: () => { state.selected = t.id; refreshTickets(); } },
    el("div", { class: "subj" }, t.subject),
    el("span", { class: `badge s-${t.status}` }, t.status.replace("_", " ")),
    t.priority ? el("span", { class: `badge p-${t.priority}` }, t.priority) : null,
    t.category ? el("span", { class: "badge" }, t.category) : null)));
  if (!list.length) ul.append(el("li", { class: "muted" }, "No tickets yet."));
  if (!state.selected) return;
  const t = await api(`/tickets/${state.selected}`).catch(() => null);
  // Only re-render when the ticket actually changed, and never while the agent is typing:
  // background polling must not wipe an in-progress draft edit or reply.
  const typing = $("#detail").contains(document.activeElement) && document.activeElement.matches("textarea, input");
  const key = t ? `${t.id}:${t.version}:${t.status}` : "none";
  if (!typing && key !== state.renderedKey) { state.renderedKey = key; renderDetail(t); }
}

function renderDetail(t) {
  const pane = $("#detail");
  if (!t) { pane.replaceChildren(el("p", { class: "muted" }, "Select a ticket.")); return; }
  const parts = [
    el("div", { class: "row between" }, el("h2", {}, t.subject), el("span", { class: `badge s-${t.status}` }, t.status)),
    el("div", { class: "body-text" }, t.body),
  ];
  if (isStaff() && t.triage) parts.push(...renderTriage(t));
  else if (isStaff() && ["new", "triaging"].includes(t.status)) parts.push(el("p", { class: "muted" }, "AI triage in progress…"));

  parts.push(el("h3", {}, "Conversation"));
  if (!t.messages.length) parts.push(el("p", { class: "muted" }, "No replies yet."));
  for (const m of t.messages) parts.push(el("div", { class: "msg" + (m.is_ai_assisted ? " ai" : "") },
    m.body, el("div", { class: "muted" }, new Date(m.created_at).toLocaleString() + (m.is_ai_assisted ? " · AI-assisted" : ""))));

  const reply = el("textarea", { rows: "3", placeholder: "Write a reply…" });
  parts.push(reply, el("button", { onclick: () => act(`/tickets/${t.id}/replies`, { body: reply.value, expected_version: t.version }, "Reply sent") }, "Send reply"));
  pane.replaceChildren(...parts);
}

function renderTriage(t) {
  const tr = t.triage;
  const out = [
    el("h3", {}, "AI triage"),
    el("dl", { class: "kv" },
      el("dt", {}, "Category"), el("dd", {}, tr.category),
      el("dt", {}, "Priority"), el("dd", {}, el("span", { class: `badge p-${tr.priority}` }, tr.priority)),
      el("dt", {}, "Sentiment"), el("dd", {}, tr.sentiment),
      el("dt", {}, "Confidence"), el("dd", {}, `${Math.round(tr.confidence * 100)}%`),
      el("dt", {}, "Summary"), el("dd", {}, tr.summary),
      el("dt", {}, "Model / tokens"), el("dd", {}, `${tr.model} · ${tr.input_tokens} in / ${tr.output_tokens} out`),
      el("dt", {}, "Flags"), el("dd", {}, tr.flags.length ? tr.flags.map((f) => el("span", { class: "badge flag" }, f)) : "none")),
  ];
  if (tr.draft_reply) {
    const draft = el("textarea", { rows: "8" }); draft.value = tr.draft_reply;
    out.push(el("h3", {}, `Draft reply (${tr.citations.length} KB citation${tr.citations.length === 1 ? "" : "s"})`), draft);
    if (t.status === "awaiting_review") {
      out.push(el("div", { class: "row" },
        el("button", { onclick: () => act(`/tickets/${t.id}/approve`, { expected_version: t.version,
          edited_reply: draft.value !== tr.draft_reply ? draft.value : null }, "Approved and sent") }, "Approve & send"),
        el("button", { class: "danger", onclick: () => act(`/tickets/${t.id}/reject`,
          { expected_version: t.version, reason: "Draft not suitable" }, "Draft rejected") }, "Reject draft")));
    }
  }
  return out;
}

async function act(path, body, okMsg) {
  try { await api(path, { method: "POST", body }); toast(okMsg); await refreshTickets(); }
  catch (e) { toast(e.message, true); }
}

// ------------------------------------------------------------------ admin
$("#kb-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  try { await api("/kb", { method: "POST", body: formData(ev.target) }); ev.target.reset(); toast("Article indexed"); refreshAdmin(); }
  catch (e) { toast(e.message, true); }
});
$("#user-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  try { await api("/admin/users", { method: "POST", body: formData(ev.target) }); ev.target.reset(); toast("User created"); refreshAdmin(); }
  catch (e) { toast(e.message, true); }
});

async function refreshAdmin() {
  if (state.me?.role !== "admin") return;
  const [articles, users] = await Promise.all([api("/kb"), api("/admin/users")]);
  $("#kb-list").replaceChildren(...articles.map((a) => el("li", {}, a.title,
    el("button", { class: "ghost", onclick: async () => { await api(`/kb/${a.id}`, { method: "DELETE" }); refreshAdmin(); } }, "Delete"))));
  $("#user-list").replaceChildren(...users.map((u) => el("li", {}, u.email, el("span", { class: "badge" }, u.role))));
}

// ------------------------------------------------------------------ boot
function render() {
  const authed = !!state.me;
  $("#auth-view").classList.toggle("hidden", authed);
  $("#app-view").classList.toggle("hidden", !authed);
  $("#whoami").classList.toggle("hidden", !authed);
  $("#admin-tools").classList.toggle("hidden", state.me?.role !== "admin");
  if (authed) $("#role-badge").textContent = state.me.role;
}

async function boot() {
  const saved = sessionStorage.getItem("siq_tokens");
  if (saved && !state.tokens) state.tokens = JSON.parse(saved);
  if (!state.tokens) return render();
  try { state.me = await api("/auth/me"); } catch { return logout(); }
  render(); await refreshTickets(); await refreshAdmin();
}

setInterval(() => { if (state.me && document.visibilityState === "visible") refreshTickets().catch(() => {}); }, 4000);
boot();
