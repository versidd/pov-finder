"use strict";

// Twitch's embed only accepts a real hostname as "parent", so always use localhost.
if (location.hostname === "127.0.0.1" || location.hostname === "[::1]") {
  location.replace(location.href.replace(location.hostname, "localhost"));
}

// ------------------------------------------------------------------ helpers
const $ = (sel) => document.querySelector(sel);

function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid != null && kid !== false) el.append(kid instanceof Node ? kid : String(kid));
  }
  return el;
}
const ext = (href, text) => h("a", { href, target: "_blank", rel: "noopener noreferrer", text });

async function api(path, body) {
  const opts = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-POV": "1" },
    body: JSON.stringify(body),
  };
  const res = await fetch(path, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(data.error || res.statusText), { status: res.status });
  return data;
}

let toastTimer = null;
function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), 4000);
}

function fmtClock(sec) {
  sec = Math.max(0, Math.round(sec));
  const hh = Math.floor(sec / 3600), mm = Math.floor((sec % 3600) / 60), ss = sec % 60;
  return (hh ? hh + ":" + String(mm).padStart(2, "0") : mm) + ":" + String(ss).padStart(2, "0");
}
function twitchT(sec) {
  sec = Math.max(0, Math.round(sec));
  return `${Math.floor(sec / 3600)}h${Math.floor((sec % 3600) / 60)}m${sec % 60}s`;
}
function ago(ms) {
  const d = (Date.now() - ms) / 1000;
  if (d < 3600) return Math.max(1, Math.round(d / 60)) + " min ago";
  if (d < 86400) return Math.round(d / 3600) + " h ago";
  return Math.round(d / 86400) + " d ago";
}
function when(ms) {
  return new Date(ms).toLocaleString([], { weekday: "short", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

// ------------------------------------------------------------------ state
const S = {
  config: null, status: null, demo: false,
  mode: "local", user: null, // server mode: { name, admin }
  results: null, resultsAt: null,
  maps: { links: {}, rejected: {}, delays: {} },
  tab: "matches", matchId: null,
  play: null, // { matchId, login, eventId (null = match start), nudge }
};

const KIND = {
  you_killed: (s) => ["You killed " + s.riot, "their reaction"],
  killed_you: (s) => [s.riot + " killed you", "their POV"],
  team_view: (s, e) => ["Your kill on " + e.victim, "teammate " + s.riot + "'s stream"],
};

const confClass = (c) => (c >= 75 ? "hi" : c >= 50 ? "mid" : "lo");
const delayOf = (login) => Number(S.maps.delays[login] || 0);
const findMatch = (id) => (S.results ? S.results.matches.find((m) => m.id === id) : null);
const findStreamer = (m, login) => (m ? m.streamers.find((s) => s.login === login) : null);
const needsSetup = (c) => S.mode === "server"
  ? !c.riot_id
  : !c.riot_id || !c.secrets_set.henrik_api_key || !c.twitch_client_id || !c.secrets_set.twitch_client_secret;

function visibleStreamers(m) {
  const min = $("#fLowConf").checked ? 0 : S.config ? S.config.min_confidence : 50;
  return m.streamers.filter((s) => s.confidence >= min);
}

function clipStart(s, e) {
  const c = S.config || {};
  const base = (e ? e.raw_s - Number(c.preroll_seconds || 0) : s.match_raw_s) + delayOf(s.login);
  return Math.max(0, base + Number(c.global_offset_seconds || 0));
}

function summaryText() {
  const R = S.results;
  if (!R) return "";
  const st = R.stats;
  return `Last scan ${ago(R.generated_at)} · ${st.matches} matches · ${st.with_streamers} with streamers · ${st.clips} clips`;
}

// ------------------------------------------------------------------ list
function renderList() {
  const list = $("#list");
  list.replaceChildren();
  const R = S.results;
  if (!R) return list.append(h("div", { class: "empty", text: "No scan yet." }));
  if (S.tab === "matches") {
    const only = $("#fStreamersOnly").checked;
    const shown = R.matches.filter((m) => !only || visibleStreamers(m).length);
    if (!shown.length) {
      list.append(h("div", { class: "empty", text: only
        ? `No streamers found in ${R.matches.length} matches. Untick the filter to browse every match.`
        : "No matches in this period." }));
    }
    for (const m of shown) list.append(matchItem(m));
  } else {
    const clips = [];
    for (const m of R.matches) for (const s of visibleStreamers(m)) for (const e of s.events) clips.push([m, s, e]);
    if (!clips.length) list.append(h("div", { class: "empty", text: "No clips yet." }));
    for (const [m, s, e] of clips) list.append(clipItem(m, s, e));
  }
}

function matchItem(m) {
  const vs = visibleStreamers(m);
  const clips = vs.reduce((n, s) => n + s.events.length, 0);
  const res = { win: "W", loss: "L", draw: "D" }[m.result];
  return h("button", { type: "button", class: "item" + (m.id === S.matchId ? " active" : ""), onclick: () => selectMatch(m.id) },
    h("div", { class: "top" },
      h("span", { class: "title", text: m.map }),
      res ? h("span", { class: "pill " + m.result, text: `${res} ${m.score}` }) : null,
      vs.length ? h("span", { class: "pill live", text: `${vs.length} streamer${vs.length > 1 ? "s" : ""}` }) : null),
    h("div", { class: "meta", text: `${m.mode} · ${ago(m.start_ms)} · ${m.me.agent} ${m.me.k}/${m.me.d}/${m.me.a}`
      + (clips ? ` · ${clips} clip${clips > 1 ? "s" : ""}` : "") }));
}

function clipItem(m, s, e) {
  const [title, sub] = KIND[e.kind](s, e);
  const active = S.play && S.play.eventId === e.id;
  return h("button", { type: "button", class: "item" + (active ? " active" : ""), onclick: () => play(m.id, s.login, e.id) },
    h("div", { class: "top" },
      h("span", { class: "title", text: title }),
      h("span", { class: "pill " + confClass(s.confidence), text: s.confidence + "%" })),
    h("div", { class: "meta", text: `${m.map} · R${e.round} · ${e.weapon || "?"} · ${sub} · ${ago(m.start_ms)}` }));
}

function selectMatch(id) {
  S.matchId = id;
  renderList();
  renderDetail();
}

// ------------------------------------------------------------------ detail
function renderDetail() {
  const box = $("#detail");
  box.replaceChildren();
  if (S.config && !S.demo && needsSetup(S.config)) box.append(setupCard());
  const m = findMatch(S.matchId);
  if (!m) {
    if (S.results) box.append(h("div", { class: "card" }, h("h2", { text: "Pick a match" }), h("p", { class: "muted", text: summaryText() })));
    return;
  }
  const res = m.result ? `${m.result.toUpperCase()} ${m.score}` : "";
  box.append(h("div", { class: "card" },
    h("div", { class: "headline" },
      h("h2", { text: `${m.map} · ${m.mode}` }),
      res ? h("span", { class: "pill " + m.result, text: res }) : null),
    h("div", { class: "muted", text: `${when(m.start_ms)} · ${Math.round(m.length_ms / 60000)} min · you played ${m.me.agent} (${m.me.k}/${m.me.d}/${m.me.a})` })));

  const vs = visibleStreamers(m);
  const hidden = m.streamers.length - vs.length;
  if (!vs.length) {
    box.append(h("div", { class: "card" }, h("p", { class: "muted", text: hidden
      ? `${hidden} low-confidence guess${hidden > 1 ? "es" : ""} hidden. Tick "Include low-confidence guesses" to see ${hidden > 1 ? "them" : "it"}.`
      : "Nobody in this match was found streaming. If you know someone was, link their Twitch channel below, then scan again." })));
  }
  for (const s of vs) box.append(streamerCard(m, s));
  box.append(playersCard(m));
}

function setupCard() {
  if (S.mode === "server") {
    return h("div", { class: "card setup" },
      h("h2", { text: `Welcome${S.user && S.user.name ? ", " + S.user.name : ""}!` }),
      h("p", { class: "muted", text: "Enter your Riot ID (Name#TAG) in Settings, then press Scan. Scans are shared with friends, so yours may wait in a short queue." }),
      h("button", { type: "button", class: "btn primary", onclick: openSettings, text: "Open Settings" }));
  }
  return h("div", { class: "card setup" },
    h("h2", { text: "One-time setup (about 5 minutes)" }),
    h("ol", {},
      h("li", {}, "Get a free HenrikDev API key: log in with Discord at ", ext("https://api.henrikdev.xyz/dashboard/", "api.henrikdev.xyz/dashboard"), ", open API Keys and generate a Basic key."),
      h("li", {}, "Register a Twitch app at ", ext("https://dev.twitch.tv/console/apps/create", "dev.twitch.tv/console"),
        " (your Twitch account needs 2FA). OAuth redirect URL: http://localhost, category: Analytics Tool, client type: Confidential. Copy the Client ID, then press New Secret."),
      h("li", {}, "Open Settings, paste both, enter your Riot ID (Name#TAG) and press Scan.")),
    h("button", { type: "button", class: "btn primary", onclick: openSettings, text: "Open Settings" }));
}

function streamerCard(m, s) {
  const linked = (S.maps.links[s.puuid] || {}).login === s.login;
  const delay = delayOf(s.login);
  const events = s.events.map((e) => {
    const [title, sub] = KIND[e.kind](s, e);
    const playing = S.play && S.play.eventId === e.id;
    return h("div", { class: "event" + (playing ? " playing" : "") },
      h("div", { class: "txt" }, title,
        h("small", { text: `R${e.round}${e.score ? ` (score ${e.score} on their HUD)` : ""} · ${fmtClock(e.rt / 1000)} into the round · ${e.weapon || "?"} · ${sub}`
          + (e.muted ? " · VOD audio muted here" : "") })),
      h("button", { type: "button", class: "btn small primary", onclick: () => play(m.id, s.login, e.id), text: "▶ Watch" }));
  });
  return h("div", { class: "card" },
    h("div", { class: "streamer" },
      s.image ? h("img", { class: "avatar", src: s.image, alt: "" }) : h("div", { class: "avatar" }),
      h("div", { class: "body" },
        h("div", { class: "headline" },
          ext("https://www.twitch.tv/" + s.login, s.display_name),
          h("span", { class: "pill " + s.rel, text: s.rel === "enemy" ? "Enemy" : "Teammate" }),
          h("span", { class: "pill " + confClass(s.confidence), title: s.why.join("\n"), text: linked ? "Linked by you" : `${s.confidence}% sure` }),
          s.verified && !linked ? h("span", { class: "pill hi", title: "Confirmed by clips or by their match history", text: "✓ Verified" }) : null,
          delay ? h("span", { class: "pill", text: `delay ${delay > 0 ? "+" : ""}${delay}s` }) : null),
        h("div", { class: "muted", text: `${s.riot} · ${s.agent}` + (s.vod.title ? ` · "${s.vod.title}"` : "") }),
        h("div", { class: "why", text: s.why.join(" · ") }),
        events.length
          ? h("div", { class: "events" }, events)
          : h("div", { class: "muted", text: "No kills between you two, but you can still watch the match from their side." }),
        h("div", { class: "actions-row" },
          h("button", { type: "button", class: "btn small", onclick: () => play(m.id, s.login, null), text: "Watch from match start" }),
          linked ? null : h("button", { type: "button", class: "btn small ok", onclick: () => confirmLink(s), text: "✓ It's them" }),
          h("button", { type: "button", class: "btn small danger", onclick: () => rejectLink(s), text: "✕ Not them" })))));
}

function playersCard(m) {
  const rows = m.players.map((p) => {
    const link = (S.maps.links[p.puuid] || {}).login || "";
    const input = h("input", { placeholder: "twitch name", value: link, "aria-label": "Twitch channel of " + p.riot });
    const linkCell = p.rel === "me" ? h("td", { class: "muted", text: "you" }) : h("td", {},
      h("form", { class: "linkform", onsubmit: (ev) => { ev.preventDefault(); linkPlayer(p, input.value); } },
        input,
        h("button", { type: "submit", class: "btn small", text: link ? "Update" : "Link" }),
        link ? h("button", { type: "button", class: "btn small", onclick: () => unlinkPlayer(p), text: "Unlink" }) : null));
    return h("tr", { class: p.rel === "me" ? "me" : "" },
      h("td", {}, p.riot, p.hint ? h("span", { class: "pill live", title: "Name suggests they stream", text: " TTV? " }) : null),
      h("td", { text: p.agent }),
      h("td", {}, h("span", { class: "pill " + (p.rel === "me" ? "" : p.rel), text: { me: "You", team: "Team", enemy: "Enemy" }[p.rel] })),
      h("td", { text: p.kda }),
      linkCell);
  });
  return h("div", { class: "card" },
    h("details", {},
      h("summary", { text: "All players in this match: link a Twitch channel by hand" }),
      h("div", { class: "tablewrap" },
        h("table", { class: "players" },
          h("thead", {}, h("tr", {}, ["Riot ID", "Agent", "Side", "K/D/A", "Twitch"].map((t) => h("th", { text: t })))),
          h("tbody", {}, rows)))));
}

// ------------------------------------------------------------------ player
function play(matchId, login, eventId) {
  S.matchId = matchId;
  S.play = { matchId, login, eventId, nudge: 0 };
  renderPlayer();
  renderList();
  renderDetail();
  $("#frame").scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function renderPlayer() {
  const m = S.play && findMatch(S.play.matchId);
  const s = m && findStreamer(m, S.play.login);
  const frame = $("#frame");
  let iframe = frame.querySelector("iframe");
  if (!s) {
    if (iframe) iframe.remove();
    $("#placeholder").hidden = false;
    $("#nowbar").hidden = true;
    return;
  }
  const e = S.play.eventId ? s.events.find((x) => x.id === S.play.eventId) : null;
  const start = Math.max(0, clipStart(s, e) + S.play.nudge);
  const src = `https://player.twitch.tv/?video=v${encodeURIComponent(s.vod.id)}`
    + `&parent=${encodeURIComponent(location.hostname)}&time=${twitchT(start)}&autoplay=true`;
  if (!iframe) {
    iframe = h("iframe", { title: "Twitch player", allow: "autoplay; fullscreen", allowfullscreen: true });
    frame.append(iframe);
  }
  if (iframe.getAttribute("src") !== src) iframe.setAttribute("src", src);
  $("#placeholder").hidden = true;
  $("#nowbar").hidden = false;
  const [title, sub] = e ? KIND[e.kind](s, e) : [`${s.display_name}'s side of the match`, "from match start"];
  $("#nowText").replaceChildren(title + " ",
    h("span", { class: "sub", text: `· ${sub} · ${m.map}${e ? " R" + e.round : ""} · ${fmtClock(start)} into the VOD` }));
  $("#syncHint").textContent = e
    ? `Check the stream: it should be round ${e.round}${e.score ? ` with ${e.score} on the scoreboard (their team first)` : ""}, `
      + `about ${Math.round(e.rt / 1000)}s after the barriers drop. If it's a different round, the streamer has a stream delay `
      + `(pros often use 1–3 min): shift until it matches, then save it once for this streamer.`
    : "";
  const nudge = S.play.nudge;
  $("#nudgeText").textContent = nudge ? `shifted ${nudge > 0 ? "+" : ""}${nudge}s` : "";
  const save = $("#saveDelay");
  save.hidden = !nudge || S.demo;
  save.textContent = `Always shift ${s.display_name} by ${delayOf(s.login) + nudge}s`;
  $("#openTwitch").href = `https://www.twitch.tv/videos/${encodeURIComponent(s.vod.id)}?t=${twitchT(start)}`;
}

for (const b of document.querySelectorAll("[data-nudge]")) {
  b.addEventListener("click", () => {
    if (!S.play) return;
    S.play.nudge += Number(b.dataset.nudge);
    renderPlayer();
  });
}

$("#saveDelay").addEventListener("click", async () => {
  const s = findStreamer(findMatch(S.play.matchId), S.play.login);
  if (!s) return;
  const seconds = delayOf(s.login) + S.play.nudge;
  try {
    S.maps = await api("/api/delay", { login: s.login, seconds });
    S.play.nudge = 0;
    renderPlayer();
    renderDetail();
    toast(`Saved: ${s.display_name}'s clips are now shifted ${seconds > 0 ? "+" : ""}${seconds}s (their stream delay).`);
  } catch (err) { toast(err.message); }
});

// ------------------------------------------------------------------ actions
async function startScan() {
  try {
    const r = await api("/api/scan", {});
    if (!r.started) toast(r.message || "A scan is already running.");
    poll();
  } catch (err) { toast(err.message); }
}

async function confirmLink(s) {
  try {
    S.maps = await api("/api/link", { puuid: s.puuid, login: s.login, riot: s.riot });
    s.confidence = 100;
    renderAll();
    toast(`Linked ${s.riot} to twitch.tv/${s.login}`);
  } catch (err) { toast(err.message); }
}

async function rejectLink(s) {
  try {
    S.maps = await api("/api/reject", { puuid: s.puuid, login: s.login });
    for (const m of S.results.matches) {
      m.streamers = m.streamers.filter((x) => !(x.puuid === s.puuid && x.login === s.login));
    }
    if (S.play && S.play.login === s.login) S.play = null;
    renderAll();
    toast("Got it. That channel won't be matched to this player again.");
  } catch (err) { toast(err.message); }
}

async function linkPlayer(p, value) {
  try {
    S.maps = await api("/api/link", { puuid: p.puuid, login: value, riot: p.riot });
    toast(`Linked ${p.riot}. Scanning for their VODs…`);
    renderDetail();
    startScan();
  } catch (err) { toast(err.message); }
}

async function unlinkPlayer(p) {
  try {
    S.maps = await api("/api/unlink", { puuid: p.puuid });
    renderDetail();
  } catch (err) { toast(err.message); }
}

// ------------------------------------------------------------------ settings
function openSettings() {
  const c = S.config || {};
  const server = S.mode === "server";
  $("#fsKeys").hidden = server; // keys and auto-check live on the server, not with friends
  $("#fsAuto").hidden = server;
  for (const [name, cap] of Object.entries(c.limits || {})) {
    const input = $("#settingsForm").elements[name];
    if (input) input.max = cap;
  }
  for (const el of $("#settingsForm").elements) {
    if (!el.name) continue;
    if (el.name.startsWith("clear_")) el.checked = false;
    else if (el.type === "checkbox") el.checked = !!c[el.name];
    else if (el.type === "password") {
      el.value = "";
      if (c.secrets_set && c.secrets_set[el.name]) el.placeholder = "saved (leave empty to keep it)";
    } else if (el.name === "modes") el.value = (c.modes || []).join(", ");
    else el.value = c[el.name] ?? "";
  }
  $("#settingsMsg").textContent = "";
  $("#settings").showModal();
}

$("#settingsForm").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const body = { clear: [] };
  for (const el of ev.target.elements) {
    if (!el.name) continue;
    if (el.name.startsWith("clear_")) { if (el.checked) body.clear.push(el.name.slice(6)); }
    else body[el.name] = el.type === "checkbox" ? el.checked : el.value;
  }
  if (!/^.+#.+$/.test(body.riot_id.trim())) {
    $("#settingsMsg").textContent = "Riot ID must look like Name#TAG.";
    return;
  }
  try {
    S.config = await api("/api/config", body);
    $("#settings").close();
    renderAll();
    toast("Settings saved.");
  } catch (err) { $("#settingsMsg").textContent = err.message; }
});
$("#settingsCancel").addEventListener("click", () => $("#settings").close());
$("#settingsBtn").addEventListener("click", openSettings);
$("#scanBtn").addEventListener("click", startScan);
$("#fStreamersOnly").addEventListener("change", renderList);
$("#fLowConf").addEventListener("change", () => { renderList(); renderDetail(); });
for (const t of document.querySelectorAll(".tab")) {
  t.addEventListener("click", () => {
    S.tab = t.dataset.tab;
    for (const x of document.querySelectorAll(".tab")) x.classList.toggle("active", x === t);
    renderList();
  });
}

// ------------------------------------------------------------------ server mode: admin + logout
function linkBox(link, note) {
  const input = h("input", { readonly: true, value: link, "aria-label": "Invite link" });
  return h("div", { class: "linkbox" },
    h("p", { class: "muted", text: note }),
    h("div", { class: "linkform" }, input,
      h("button", { type: "button", class: "btn small primary", text: "Copy", onclick: async () => {
        try { await navigator.clipboard.writeText(link); toast("Link copied."); }
        catch { input.select(); toast("Press Ctrl+C to copy."); }
      } })));
}

async function adminAction(path, body, after) {
  try {
    const r = await api(path, body);
    if (after) after(r);
    else renderAdmin(r);
  } catch (err) { toast(err.message); }
}

async function renderAdmin(data, newLink) {
  try { data = data || await api("/api/admin"); } catch (err) { return toast(err.message); }
  const date = (s) => new Date(s * 1000).toLocaleDateString();
  const nameInput = h("input", { placeholder: "Friend's name", maxlength: "40" });
  const users = data.users.map((u) => h("tr", {},
    h("td", { text: u.name + (u.admin ? " (admin)" : "") }),
    h("td", { text: date(u.created) }),
    h("td", { text: u.disabled ? "removed" : `${u.devices} login${u.devices === 1 ? "" : "s"}` }),
    h("td", {}, u.disabled
      ? h("button", { type: "button", class: "btn small", text: "Restore", onclick: () => adminAction("/api/admin/restore", { uid: u.uid }) })
      : h("span", { class: "actions-row" },
          h("button", { type: "button", class: "btn small", text: "New login link",
            onclick: () => adminAction("/api/admin/login_link", { uid: u.uid },
              (r) => renderAdmin(null, linkBox(r.link, `One-time login link for ${u.name} (e.g. a new device). It logs them into their existing profile.`))) }),
          h("button", { type: "button", class: "btn small danger", text: "Remove",
            onclick: () => confirm(`Remove ${u.name}? Their logins stop working (their data is kept).`)
              && adminAction("/api/admin/revoke", { uid: u.uid }) })))));
  const invites = data.invites.map((i) => h("li", {},
    `${i.name}${i.admin ? " (admin)" : ""}${i.for_existing ? " · login link" : ""} · created ${date(i.created)} `,
    h("button", { type: "button", class: "btn small", text: "Cancel",
      onclick: () => adminAction("/api/admin/revoke_invite", { id: i.id }) })));
  const q = data.queue;
  $("#adminBody").replaceChildren(
    h("form", { class: "card", onsubmit: (ev) => {
      ev.preventDefault();
      const name = nameInput.value.trim();
      if (!name) return toast("Give the invite a name so you know who it's for.");
      adminAction("/api/admin/invite", { name }, (r) => renderAdmin(null,
        linkBox(r.link, `Send this to ${name}. It works once: opening it logs them in on that browser.`)));
    } },
      h("h3", { text: "Invite a friend" }),
      h("div", { class: "linkform" }, nameInput, h("button", { type: "submit", class: "btn primary small", text: "Create invite link" }))),
    newLink || null,
    h("div", { class: "card" }, h("h3", { text: "Friends" }),
      h("div", { class: "tablewrap" }, h("table", { class: "players" },
        h("thead", {}, h("tr", {}, ["Name", "Joined", "Status", ""].map((t) => h("th", { text: t })))),
        h("tbody", {}, users)))),
    h("div", { class: "card" }, h("h3", { text: "Unused invite links" }),
      invites.length ? h("ul", {}, invites) : h("p", { class: "muted", text: "None." })),
    h("p", { class: "muted", text: `Scan queue: ${q.running ? "scanning for " + q.running : "idle"}`
      + (q.waiting.length ? ` · waiting: ${q.waiting.join(", ")}` : "")
      + ` · cooldown ${data.cooldown}s · max ${data.limits.lookback_days} days / ${data.limits.max_matches} matches per scan` }));
}

$("#adminBtn").addEventListener("click", async () => { await renderAdmin(); $("#admin").showModal(); });
$("#adminClose").addEventListener("click", () => $("#admin").close());
$("#logoutBtn").addEventListener("click", async () => {
  if (!confirm("Log out on this browser? You'll need a new link from the admin to log back in.")) return;
  try { await api("/api/logout", {}); } catch { /* already logged out */ }
  location.reload();
});

// ------------------------------------------------------------------ status + polling
function renderStatus() {
  const st = S.status;
  if (!st) return;
  const phase = $("#phase");
  phase.classList.toggle("error", !!st.error && !st.running);
  if (st.running) phase.textContent = st.phase + (st.total ? ` (${st.done}/${st.total})` : "…");
  else if (st.error) phase.textContent = st.error;
  else if (S.results) phase.textContent = summaryText();
  else if (S.config && needsSetup(S.config)) {
    phase.textContent = S.mode === "server" ? "Add your Riot ID in Settings to get started." : "Add your keys in Settings to get started.";
  } else phase.textContent = "Ready. Press Scan.";
  $("#bar").hidden = !st.running;
  $("#barFill").style.width = st.total ? Math.round((100 * st.done) / st.total) + "%" : "12%";
  const btn = $("#scanBtn");
  btn.disabled = st.running || S.demo;
  btn.textContent = st.running ? "Scanning…" : "Scan";
  const log = $("#log");
  const text = st.log.join("\n");
  if (log.textContent !== text) {
    log.textContent = text;
    log.scrollTop = log.scrollHeight;
  }
  const c = S.config || {};
  const who = [S.user && S.user.name, c.riot_id, c.watch_interval_minutes ? `auto-check every ${c.watch_interval_minutes} min` : ""];
  $("#who").textContent = who.filter(Boolean).join(" · ");
  $("#adminBtn").hidden = !(S.user && S.user.admin);
  $("#logoutBtn").hidden = S.mode !== "server";
  const banner = $("#banner");
  banner.hidden = !S.demo;
  banner.textContent = "Demo mode: made-up players and fake VOD ids, so the Twitch player will show an error. Start without --demo for real scans.";
}

function renderAll() {
  renderStatus();
  renderList();
  renderDetail();
  renderPlayer();
}

async function refreshResults() {
  const r = await api("/api/results");
  S.results = r.results;
  S.maps = r.mappings || S.maps;
  S.resultsAt = r.results ? r.results.generated_at : null;
  if (S.results && !findMatch(S.matchId)) {
    const first = S.results.matches.find((m) => visibleStreamers(m).length) || S.results.matches[0];
    S.matchId = first ? first.id : null;
  }
}

let pollTimer = null, polling = false, firstPoll = true;
async function poll() {
  if (polling) return;
  polling = true;
  clearTimeout(pollTimer);
  try {
    const st = await api("/api/state");
    S.status = st.status;
    S.config = st.config;
    S.demo = st.demo;
    S.mode = st.mode || "local";
    S.user = st.user || null;
    if ((st.results_at || null) !== S.resultsAt || firstPoll) {
      await refreshResults();
      renderAll();
    } else {
      renderStatus();
    }
    firstPoll = false;
  } catch (err) {
    const phase = $("#phase");
    phase.textContent = err.status === 401 ? err.message
      : "Can't reach POV Finder. Is its window (start.bat) still open?";
    phase.classList.add("error");
    if (err.status === 401) { location.reload(); return; } // shows the invite-only page
  } finally {
    polling = false;
    pollTimer = setTimeout(poll, S.status && S.status.running ? 1000 : 5000);
  }
}
poll();
