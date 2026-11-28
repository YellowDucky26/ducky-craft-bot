// Kwakkel beheer. Geen framework, geen build: alles via textContent, dus geen HTML-injectie uit berichten.
"use strict";

const $ = (id) => document.getElementById(id);

function h(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key === "text") node.textContent = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

async function getJSON(url) {
  const resp = await fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } });
  if (resp.status === 401) {
    location.reload(); // sessie verlopen: terug naar het inlogscherm
    throw new Error("niet ingelogd");
  }
  if (!resp.ok) throw new Error(`${url} gaf ${resp.status}`);
  return resp.json();
}

// --- opmaak -------------------------------------------------------------------

const SOURCES = {
  discord: "Discord", jellyseerr: "Jellyseerr", jellyfin: "Jellyfin", ai: "Lokale AI",
  webhook: "Webhook", beheer: "Beheerpagina", bot: "Kwakkel", http: "HTTP",
};
const DIRECTIONS = { in: "binnenkomend", out: "uitgaand", intern: "melding van de bot" };
const DETAIL_LABELS = {
  tekst: "Tekst", embeds: "Embeds", knoppen: "Knoppen", bijlagen: "Bijlagen", formulier: "Formulier",
  route: "Discord-API", http: "HTTP-status", fout: "Fout", reden: "Reden", opties: "Opties", id: "ID",
  keuze: "Keuze", velden: "Velden", type: "Soort", titel: "Titel", logger: "Onderdeel",
};
const ACTIONS = {
  warn: "Waarschuwing", unwarn: "Waarschuwing ingetrokken", timeout: "Time-out", untimeout: "Time-out opgeheven",
  kick: "Kick", ban: "Ban", unban: "Ban opgeheven", purge: "Opgeruimd",
};

const timeFmt = new Intl.DateTimeFormat("nl-NL", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const dateTimeFmt = new Intl.DateTimeFormat("nl-NL", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const dateFmt = new Intl.DateTimeFormat("nl-NL", { day: "numeric", month: "long", year: "numeric" });
const fullFmt = new Intl.DateTimeFormat("nl-NL", { dateStyle: "full", timeStyle: "medium" });

function when(ts) {
  const d = new Date(ts * 1000);
  return d.toDateString() === new Date().toDateString() ? timeFmt.format(d) : dateTimeFmt.format(d);
}

function plural(n, one, many) { return `${n} ${n === 1 ? one : many}`; }

function uptime(startedAt) {
  const s = Math.max(0, Date.now() / 1000 - startedAt);
  if (s < 3600) return plural(Math.floor(s / 60), "minuut", "minuten");
  if (s < 86400) return plural(Math.floor(s / 3600), "uur", "uur");
  return plural(Math.floor(s / 86400), "dag", "dagen");
}

function detailValue(value) {
  if (Array.isArray(value)) return value.join(", ");
  if (value && typeof value === "object") return h("pre", { text: JSON.stringify(value, null, 2) });
  return String(value);
}

// --- status bovenaan ----------------------------------------------------------

async function loadOverview() {
  let o;
  try {
    o = await getJSON("/admin/api/overview");
  } catch (err) {
    $("vitals").replaceChildren(h("li", {}, h("span", { class: "state-dot", dataset: { state: "fout" } }), "Bot niet bereikbaar"));
    return;
  }
  $("bot-name").textContent = o.name;
  if (o.avatar) $("bot-avatar").src = o.avatar;
  const day = o.last_24h || {};
  const members = o.members != null
    ? [h("strong", { text: o.members }), " leden", o.online != null ? `, ${o.online} online` : ""]
    : null;
  $("vitals").replaceChildren(
    h("li", {}, h("span", { class: "state-dot", dataset: { state: o.ready ? "ok" : "fout" } }),
      o.ready ? `Online in ${o.guild || "de server"}` : "Niet verbonden met Discord"),
    members && h("li", {}, ...members),
    h("li", {}, `draait ${uptime(o.started_at)}`),
    o.latency_ms != null && h("li", {}, `${o.latency_ms} ms`),
    h("li", {}, `laatste 24 uur: ${day.in || 0} binnen, ${day.out || 0} uit`,
      day.fout ? h("strong", { text: `, ${plural(day.fout, "fout", "fouten")}` }) : ""),
    h("li", {}, `versie ${o.version}`),
  );
}

// --- integraties ----------------------------------------------------------------

const openIntegrations = new Set();

async function loadIntegrations(fresh = false) {
  const list = $("integrations");
  let data;
  try {
    data = await getJSON(`/admin/api/integrations${fresh ? "?vers=1" : ""}`);
  } catch {
    list.replaceChildren(h("p", { class: "empty", text: "Integraties ophalen mislukt. Draait de bot nog?" }));
    return;
  }
  list.replaceChildren(...data.items.map((item) => {
    const node = h("details", { class: "integration", dataset: { state: item.state, id: item.id }, open: openIntegrations.has(item.id) },
      h("summary", {},
        h("span", { class: "state-dot", dataset: { state: item.state }, title: { ok: "werkt", fout: "probleem", uit: "staat uit" }[item.state] }),
        h("span", { class: "name", text: item.name }),
        h("span", { class: "summary", text: item.summary }),
      ),
      item.details.length ? h("dl", {}, item.details.flatMap(([k, v]) => [h("dt", { text: k }), h("dd", { text: v })])) : null,
    );
    node.addEventListener("toggle", () => node.open ? openIntegrations.add(item.id) : openIntegrations.delete(item.id));
    return node;
  }));
}

$("recheck").addEventListener("click", async (e) => {
  e.currentTarget.disabled = true;
  await loadIntegrations(true);
  e.currentTarget.disabled = false;
});

// --- verkeer ----------------------------------------------------------------------

const MAX_ROWS = 500;
const stream = $("stream");
const filters = { dir: "", source: "", q: "" };
let live = true;
let pending = [];
let oldestId = null;

function matches(ev) {
  if (filters.dir === "fout" ? ev.status !== "fout" : filters.dir && ev.direction !== filters.dir) return false;
  if (filters.source && ev.source !== filters.source) return false;
  if (filters.q) {
    const hay = `${ev.summary} ${ev.actor} ${JSON.stringify(ev.detail)}`.toLowerCase();
    if (!hay.includes(filters.q.toLowerCase())) return false;
  }
  return true;
}

function eventRow(ev, fresh = false) {
  const d = ev.detail || {};
  const snippet = d.tekst || (d.embeds && d.embeds.join(" / ")) || d.fout || "";
  const detail = h("div", { class: "detail", hidden: true },
    h("dl", {},
      h("dt", { text: "Richting" }), h("dd", { text: DIRECTIONS[ev.direction] || ev.direction }),
      h("dt", { text: "Bron" }), h("dd", { text: SOURCES[ev.source] || ev.source }),
      ev.actor && [h("dt", { text: "Wie of waar" }), h("dd", { text: ev.actor })],
      h("dt", { text: "Tijd" }), h("dd", { text: fullFmt.format(new Date(ev.ts * 1000)) }),
      ev.duration_ms != null && [h("dt", { text: "Duur" }), h("dd", { text: `${ev.duration_ms} ms` })],
      Object.entries(d).flatMap(([k, v]) => [h("dt", { text: DETAIL_LABELS[k] || k }), h("dd", {}, detailValue(v))]),
    ),
  );
  const card = h("button", { type: "button", class: "card", "aria-expanded": "false" },
    h("span", { class: "what", text: ev.summary }),
    snippet && h("span", { class: "snippet", text: snippet }),
    h("span", { class: "meta" },
      h("span", { class: "dir", text: DIRECTIONS[ev.direction] }),
      h("span", { class: "src", text: SOURCES[ev.source] || ev.source }),
      ev.actor && h("span", { text: ev.actor }),
      h("time", { datetime: new Date(ev.ts * 1000).toISOString(), text: when(ev.ts) }),
      ev.duration_ms != null && h("span", { text: `${ev.duration_ms} ms` }),
    ),
  );
  card.addEventListener("click", () => {
    const open = card.getAttribute("aria-expanded") === "true";
    card.setAttribute("aria-expanded", String(!open));
    detail.hidden = open;
  });
  return h("li", { class: `event${fresh ? " fresh" : ""}`, dataset: { dir: ev.direction, status: ev.status, id: ev.id } },
    h("span", { class: "node", "aria-hidden": "true" }), card, detail);
}

function showEmpty() {
  const empty = $("stream-empty");
  const none = !stream.children.length;
  empty.hidden = !none;
  if (none) {
    empty.textContent = filters.dir || filters.source || filters.q
      ? "Niets gevonden met deze filters. Zet een filter terug op Alles."
      : "Nog geen verkeer. Zodra iemand een commando gebruikt of de bot iets verstuurt, verschijnt het hier.";
  }
}

function query(extra = {}) {
  const p = new URLSearchParams({ limit: "150" });
  if (filters.dir === "fout") p.set("status", "fout");
  else if (filters.dir) p.set("direction", filters.dir);
  if (filters.source) p.set("source", filters.source);
  if (filters.q) p.set("q", filters.q);
  for (const [k, v] of Object.entries(extra)) p.set(k, v);
  return p;
}

async function loadStream() {
  pending = [];
  updatePending();
  try {
    const { events } = await getJSON(`/admin/api/activity?${query()}`);
    stream.replaceChildren(...events.map((ev) => eventRow(ev)));
    oldestId = events.length ? events[events.length - 1].id : null;
    $("older").hidden = events.length < 150;
  } catch {
    stream.replaceChildren();
    $("stream-empty").hidden = false;
    $("stream-empty").textContent = "Verkeer ophalen mislukt. Draait de bot nog?";
    return;
  }
  showEmpty();
}

$("older").addEventListener("click", async () => {
  if (oldestId == null) return;
  const { events } = await getJSON(`/admin/api/activity?${query({ before: oldestId })}`);
  stream.append(...events.map((ev) => eventRow(ev)));
  oldestId = events.length ? events[events.length - 1].id : oldestId;
  $("older").hidden = events.length < 150;
});

function addLive(ev) {
  if (!matches(ev)) return;
  if (!live) {
    pending.push(ev);
    updatePending();
    return;
  }
  stream.prepend(eventRow(ev, true));
  while (stream.children.length > MAX_ROWS) stream.lastElementChild.remove();
  showEmpty();
}

function updatePending() {
  const btn = $("pending");
  btn.hidden = pending.length === 0;
  btn.textContent = `${plural(pending.length, "nieuw bericht", "nieuwe berichten")} tonen`;
}

$("pending").addEventListener("click", () => {
  for (const ev of pending) stream.prepend(eventRow(ev, true));
  pending = [];
  updatePending();
  showEmpty();
});

$("live").addEventListener("click", (e) => {
  live = !live;
  e.currentTarget.setAttribute("aria-pressed", String(live));
  e.currentTarget.textContent = live ? "Live" : "Gepauzeerd";
  if (live) $("pending").click();
});

for (const btn of document.querySelectorAll(".segmented button")) {
  btn.addEventListener("click", () => {
    for (const other of document.querySelectorAll(".segmented button")) other.setAttribute("aria-pressed", String(other === btn));
    filters.dir = btn.dataset.filter;
    loadStream();
  });
}
$("source").addEventListener("change", (e) => { filters.source = e.target.value; loadStream(); });
let searchTimer;
$("search").addEventListener("input", (e) => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => { filters.q = e.target.value.trim(); loadStream(); }, 250);
});

function connectStream() {
  const source = new EventSource("/admin/api/activity/stream");
  source.onmessage = (msg) => {
    try { addLive(JSON.parse(msg.data)); } catch { /* kapotte regel overslaan */ }
  };
  source.onerror = () => {
    // EventSource probeert zelf opnieuw; bij een verlopen sessie (401) stopt hij, dan kijken we of we nog ingelogd zijn.
    if (source.readyState === EventSource.CLOSED) setTimeout(async () => { await loadOverview(); connectStream(); }, 5000);
  };
}

// --- accounts ---------------------------------------------------------------------

let accountsData = null;

function renderAccounts() {
  if (!accountsData) return;
  const q = $("account-search").value.trim().toLowerCase();
  const rows = accountsData.linked.filter((a) =>
    !q || [a.display_name, a.username, a.seerr_name, a.discord_id].some((v) => v && String(v).toLowerCase().includes(q)));
  $("accounts").replaceChildren(...rows.map((a) => h("tr", { dataset: { gone: String(!a.in_server) } },
    h("td", {}, h("div", { class: "person" },
      h("img", { src: a.avatar || "/admin/static/kwakkel.svg", alt: "", width: 32, height: 32, loading: "lazy" }),
      h("span", { class: "names" },
        h("span", {}, a.display_name || "Onbekend lid", !a.in_server && h("span", { class: "tag", text: a.departed ? "vertrokken" : "niet in de server" })),
        h("span", { class: "handle", text: a.username ? `@${a.username}` : a.discord_id }),
      ),
    )),
    h("td", {}, h("a", { href: a.seerr_url, target: "_blank", rel: "noopener noreferrer", text: a.seerr_name })),
    h("td", { text: a.joined_at ? dateFmt.format(new Date(a.joined_at * 1000)) : "" }),
    h("td", {}, h("span", { class: "warn-count", dataset: { n: a.warnings }, text: a.warnings })),
  )));
  $("accounts-empty").hidden = accountsData.linked.length > 0;

  const unlinked = $("unlinked");
  if (accountsData.unlinked_error) {
    unlinked.replaceChildren(h("li", { class: "unlinked-note", text: `Jellyseerr niet bereikbaar: ${accountsData.unlinked_error}` }));
  } else if (!accountsData.unlinked.length) {
    unlinked.replaceChildren(h("li", { class: "unlinked-note", text: "Elk Jellyseerr-account is aan een Discord-lid gekoppeld." }));
  } else {
    unlinked.replaceChildren(...accountsData.unlinked.map((u) =>
      h("li", {}, h("a", { href: u.url, target: "_blank", rel: "noopener noreferrer", title: "Koppel met /link in Discord", text: u.name }))));
  }
}

async function loadAccounts() {
  try {
    accountsData = await getJSON("/admin/api/accounts");
  } catch {
    $("accounts-empty").hidden = false;
    $("accounts-empty").textContent = "Accounts ophalen mislukt. Draait de bot nog?";
    return;
  }
  $("count-accounts").textContent = accountsData.linked.length;
  renderAccounts();
}
$("account-search").addEventListener("input", renderAccounts);

// --- moderatie --------------------------------------------------------------------

async function loadModeration() {
  let data;
  try {
    data = await getJSON("/admin/api/moderation");
  } catch {
    $("cases-empty").hidden = false;
    $("cases-empty").textContent = "Moderatie ophalen mislukt. Draait de bot nog?";
    return;
  }
  const c = data.counts;
  const total = Object.values(c).reduce((a, b) => a + b, 0);
  $("count-cases").textContent = total || "";
  const parts = [
    c.warn && plural(c.warn, "waarschuwing", "waarschuwingen"),
    c.timeout && plural(c.timeout, "time-out", "time-outs"),
    c.kick && plural(c.kick, "kick", "kicks"),
    c.ban && plural(c.ban, "ban", "bans"),
  ].filter(Boolean);
  $("mod-tally").replaceChildren(...(total
    ? [h("strong", { text: plural(total, "case", "cases") }), parts.length ? `: ${parts.join(", ")}.` : "."]
    : []));
  $("cases").replaceChildren(...data.cases.map((m) => h("tr", {},
    h("td", { text: `#${m.id}` }),
    h("td", {}, h("span", { class: "action", dataset: { action: m.action }, text: ACTIONS[m.action] || m.action }),
      m.minutes ? ` ${m.minutes >= 60 ? plural(Math.round(m.minutes / 60), "uur", "uur") : `${m.minutes} min`}` : ""),
    h("td", { text: m.user_name }),
    h("td", { class: "reason", text: m.reason || "geen reden opgegeven" }),
    h("td", { text: m.moderator_name }),
    h("td", { text: dateTimeFmt.format(new Date(m.ts)) }),
  )));
  $("cases-empty").hidden = data.cases.length > 0;
}

// --- tabs -------------------------------------------------------------------------

const TABS = ["verkeer", "accounts", "moderatie"];
const loaders = { accounts: loadAccounts, moderatie: loadModeration };

function selectTab(name, focus = false) {
  if (!TABS.includes(name)) name = "verkeer";
  for (const tab of TABS) {
    const btn = $(`tab-${tab}`);
    btn.setAttribute("aria-selected", String(tab === name));
    btn.tabIndex = tab === name ? 0 : -1;
    $(`panel-${tab}`).hidden = tab !== name;
  }
  if (focus) $(`tab-${name}`).focus();
  if (loaders[name]) loaders[name]();
  if (location.hash !== `#${name}`) history.replaceState(null, "", `#${name}`);
}

for (const tab of TABS) {
  const btn = $(`tab-${tab}`);
  btn.addEventListener("click", () => selectTab(tab));
  btn.addEventListener("keydown", (e) => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
    if (!step) return;
    e.preventDefault();
    selectTab(TABS[(TABS.indexOf(tab) + step + TABS.length) % TABS.length], true);
  });
}
window.addEventListener("hashchange", () => selectTab(location.hash.slice(1)));

// --- start ------------------------------------------------------------------------

selectTab(location.hash.slice(1));
loadOverview();
loadIntegrations();
loadStream().then(connectStream);
loadAccounts();
loadModeration();
setInterval(loadOverview, 15000);
setInterval(() => loadIntegrations(), 30000);
setInterval(() => {
  const current = TABS.find((t) => !$(`panel-${t}`).hidden);
  if (loaders[current]) loaders[current]();
}, 60000);
