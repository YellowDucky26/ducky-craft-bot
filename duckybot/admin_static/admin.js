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
  source.addEventListener("dm", (msg) => {
    try { onDirectMessage(JSON.parse(msg.data)); } catch { /* kapotte regel overslaan */ }
  });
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
    h("td", { class: "row-action" }, (() => {
      const btn = h("button", { type: "button", class: "quiet", text: "Bericht sturen" });
      btn.addEventListener("click", () => openConversation(a.discord_id));
      return btn;
    })()),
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


// --- gesprekken -------------------------------------------------------------------

const chat = { items: [], current: null, oldestId: null, sending: false, atBottom: true };

function shortWhen(ts) {
  const d = new Date(ts * 1000);
  return d.toDateString() === new Date().toDateString() ? timeFmt.format(d).slice(0, 5) : dateTimeFmt.format(d);
}
const dayFmt = new Intl.DateTimeFormat("nl-NL", { weekday: "long", day: "numeric", month: "long" });

function dayLabel(ts) {
  const d = new Date(ts * 1000);
  const today = new Date();
  const yesterday = new Date(Date.now() - 86400000);
  if (d.toDateString() === today.toDateString()) return "Vandaag";
  if (d.toDateString() === yesterday.toDateString()) return "Gisteren";
  return dayFmt.format(d);
}

function personRow({ user_id, name, avatar, sub, unread, ts }, onOpen) {
  const btn = h("button", { type: "button", class: "person-row", "aria-current": chat.current === user_id ? "true" : null },
    h("img", { src: avatar || "/admin/static/kwakkel.svg", alt: "", width: 36, height: 36, loading: "lazy" }),
    h("span", { class: "names" },
      h("span", { class: "row-top" }, h("span", { class: "who", text: name }), ts ? h("time", { text: shortWhen(ts) }) : null),
      sub != null && h("span", { class: "preview", text: sub }),
    ),
    unread ? h("span", { class: "unread-dot", title: "Ongelezen" }) : null,
  );
  btn.addEventListener("click", onOpen);
  return h("li", { dataset: { unread: String(!!unread) } }, btn);
}

function renderConversations() {
  const q = $("chat-search").value.trim().toLowerCase();
  const rows = chat.items.filter((c) => !q || (c.name || "").toLowerCase().includes(q));
  $("conversations").replaceChildren(...rows.map((c) => personRow({
    user_id: c.user_id, name: c.name, avatar: c.avatar, ts: c.last_ts, unread: c.unread,
    sub: (c.last_from === "bot" ? "Kwakkel: " : "") + (c.preview || "…"),
  }, () => openConversation(c.user_id))));
  $("conversations-empty").hidden = chat.items.length > 0 || !!q;
}

function setUnread(n) {
  $("count-unread").textContent = n ? n : "";
  $("count-unread").title = n ? `${plural(n, "ongelezen gesprek", "ongelezen gesprekken")}` : "";
}

async function loadConversations() {
  try {
    const data = await getJSON("/admin/api/conversations");
    chat.items = data.items;
    setUnread(data.unread);
    renderConversations();
  } catch { /* volgende keer opnieuw */ }
}

let memberTimer;
$("chat-search").addEventListener("input", () => {
  renderConversations();
  clearTimeout(memberTimer);
  const q = $("chat-search").value.trim();
  if (!q) {
    $("members").replaceChildren();
    $("members-head").hidden = true;
    return;
  }
  memberTimer = setTimeout(async () => {
    const { items } = await getJSON(`/admin/api/members?q=${encodeURIComponent(q)}`);
    const known = new Set(chat.items.map((c) => c.user_id));
    const fresh = items.filter((m) => !known.has(m.user_id));
    $("members-head").hidden = fresh.length === 0;
    $("members").replaceChildren(...fresh.map((m) => personRow({
      user_id: m.user_id, name: m.name, avatar: m.avatar, sub: `@${m.username}`,
    }, () => openConversation(m.user_id))));
  }, 250);
});

function messageItem(m) {
  const meta = [h("time", { datetime: new Date(m.ts * 1000).toISOString(), text: timeFmt.format(new Date(m.ts * 1000)).slice(0, 5) })];
  if (!m.from_user) meta.push(h("span", { text: m.via_admin ? "door jou via beheer" : "Kwakkel" }));
  if (m.edited) meta.push(h("span", { text: "bewerkt" }));
  if (m.buttons) meta.push(h("span", { text: "met knoppen" }));
  return h("li", { class: "bubble", dataset: { from: m.from_user ? "user" : "bot", admin: String(m.via_admin), id: m.id } },
    m.text && h("p", { class: "text", text: m.text }),
    m.embeds.map((e) => h("blockquote", { class: "embed" },
      e.title && h("strong", { text: e.title }),
      e.description && h("span", { text: e.description }))),
    m.attachments.map((a) => a.image
      ? h("a", { href: a.url, target: "_blank", rel: "noopener noreferrer", class: "attachment-img" }, (() => {
        const img = h("img", { src: a.url, alt: a.name });
        img.addEventListener("load", () => { if (chat.atBottom) scrollToBottom(); }); // afbeelding maakt het gesprek langer
        return img;
      })())
      : h("a", { href: a.url, target: "_blank", rel: "noopener noreferrer", class: "attachment", text: `📎 ${a.name}` })),
    m.stickers.map((st) => h("span", { class: "attachment", text: `Sticker: ${st}` })),
    h("span", { class: "meta" }, meta),
  );
}

function renderMessages(messages, { prepend = false } = {}) {
  const list = $("message-list");
  const items = [];
  let lastDay = prepend ? null : list.dataset.lastDay;
  for (const m of messages) {
    const day = dayLabel(m.ts);
    if (day !== lastDay) items.push(h("li", { class: "day", text: day }));
    lastDay = day;
    items.push(messageItem(m));
  }
  if (prepend) {
    // dubbele dagkop op de naad weghalen
    const firstDay = list.querySelector(".day");
    if (firstDay && lastDay === firstDay.textContent) firstDay.remove();
    list.prepend(...items);
  } else {
    list.append(...items);
    list.dataset.lastDay = lastDay || "";
  }
}

function nearBottom() {
  const box = $("messages");
  return box.scrollHeight - box.scrollTop - box.clientHeight < 80;
}

function scrollToBottom() {
  const box = $("messages");
  box.scrollTop = box.scrollHeight;
  chat.atBottom = true;
}
$("messages").addEventListener("scroll", () => { chat.atBottom = nearBottom(); });

async function openConversation(userId, { keepScroll = false } = {}) {
  if (location.hash !== "#gesprekken") selectTab("gesprekken");
  const switching = chat.current !== userId;
  chat.current = userId;
  $("chat").classList.add("open");
  let data;
  try {
    data = await getJSON(`/admin/api/conversations/${userId}`);
  } catch (err) {
    $("thread-empty").hidden = false;
    $("thread-empty").textContent = "Dit gesprek ophalen mislukt. Draait de bot nog?";
    return;
  }
  if (chat.current !== userId) return; // intussen een ander gesprek gekozen
  const stick = !switching && keepScroll && !nearBottom();
  const u = data.user;
  $("thread-empty").hidden = true;
  $("thread-head").hidden = $("messages").hidden = $("composer").hidden = false;
  $("thread-avatar").src = u.avatar;
  $("thread-name").textContent = u.name;
  $("thread-handle").replaceChildren(h("span", {}, `@${u.username}`,
    !u.in_server && h("span", { class: "tag", text: "niet in de server" })));
  const list = $("message-list");
  list.replaceChildren();
  list.dataset.lastDay = "";
  renderMessages(data.messages);
  if (!data.messages.length) list.append(h("li", { class: "day", text: "Nog geen berichten. Schrijf als eerste." }));
  chat.oldestId = data.messages.length ? data.messages[0].id : null;
  $("thread-older").hidden = !data.more;
  if (!stick) scrollToBottom();
  if (switching) $("composer-text").focus();
  loadConversations(); // gelezen-status bijwerken
}

$("thread-older").addEventListener("click", async () => {
  if (!chat.current || !chat.oldestId) return;
  const box = $("messages");
  const before = box.scrollHeight;
  const data = await getJSON(`/admin/api/conversations/${chat.current}?before=${chat.oldestId}`);
  renderMessages(data.messages, { prepend: true });
  chat.oldestId = data.messages.length ? data.messages[0].id : chat.oldestId;
  $("thread-older").hidden = !data.more;
  box.scrollTop = box.scrollHeight - before; // blijf bij hetzelfde bericht
});

$("thread-back").addEventListener("click", () => {
  $("chat").classList.remove("open");
  chat.current = null;
  renderConversations();
});

const composerText = $("composer-text");
function growComposer() {
  composerText.style.height = "auto";
  composerText.style.height = `${Math.min(composerText.scrollHeight, 200)}px`;
  const left = 2000 - composerText.value.length;
  $("composer-note").textContent = left < 200
    ? `Nog ${left} tekens.`
    : "Enter verstuurt, Shift+Enter voor een nieuwe regel. Het lid ziet het als DM van Kwakkel.";
  $("composer-note").classList.remove("error");
}
composerText.addEventListener("input", growComposer);
composerText.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    $("composer").requestSubmit();
  }
});

$("composer").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = composerText.value.trim();
  if (!text || chat.sending || !chat.current) return;
  chat.sending = true;
  $("composer-send").disabled = true;
  try {
    const resp = await fetch(`/admin/api/conversations/${chat.current}`, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ text }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || `Versturen mislukt (${resp.status}).`);
    composerText.value = "";
    growComposer();
    const list = $("message-list");
    if (!list.querySelector(`[data-id="${data.message.id}"]`)) renderMessages([data.message]);
    scrollToBottom();
  } catch (err) {
    $("composer-note").textContent = err.message;
    $("composer-note").classList.add("error");
  } finally {
    chat.sending = false;
    $("composer-send").disabled = false;
    composerText.focus();
  }
});

function onDirectMessage(update) {
  setUnread(update.unread);
  loadConversations();
  if (update.user_id === chat.current && !$("panel-gesprekken").hidden) {
    openConversation(chat.current, { keepScroll: true });
  }
}

// --- tabs -------------------------------------------------------------------------

const TABS = ["verkeer", "gesprekken", "accounts", "moderatie"];
const loaders = { gesprekken: loadConversations, accounts: loadAccounts, moderatie: loadModeration };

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
loadConversations();
setInterval(loadOverview, 15000);
setInterval(() => loadIntegrations(), 30000);
setInterval(() => {
  const current = TABS.find((t) => !$(`panel-${t}`).hidden);
  if (loaders[current]) loaders[current]();
}, 60000);
