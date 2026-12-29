// SaltyBet web UI: one screen for the roster, match setup, bets and the
// result, plus Leaderboard and History tabs. All rules live in the Python
// backend; this file only renders the state it returns and sends what the
// user clicks.

const THEMES = [
  ["nord", "Nord"],
  ["catppuccin-latte", "Catppuccin Latte"],
  ["catppuccin-frappe", "Catppuccin Frappé"],
  ["catppuccin-macchiato", "Catppuccin Macchiato"],
  ["catppuccin-mocha", "Catppuccin Mocha"],
  ["gruvbox-dark", "Gruvbox Dark"],
  ["gruvbox-light", "Gruvbox Light"],
  ["dracula", "Dracula"],
  ["tokyo-night", "Tokyo Night"],
  ["tokyo-night-storm", "Tokyo Night Storm"],
  ["tokyo-night-day", "Tokyo Night Day"],
];
const THEME_KEY = "saltybet.theme";

// ------------------------------------------------------------------ helpers

/** h("div", {class: "x", onclick: fn}, "text", childNode, [more]) */
function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "dataset") Object.assign(el.dataset, v);
    else if (k === "value") el.value = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat(Infinity)) {
    if (c == null || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

const fmt = (n) => Number(n).toLocaleString("en-US");
const bucks = (n) => `$${fmt(n)}`;
const enc = (s) => encodeURIComponent(s);

async function api(method, url, json) {
  const init = { method, headers: { Accept: "application/json" } };
  if (json !== undefined) {
    init.body = JSON.stringify(json);
    init.headers["Content-Type"] = "application/json";
  }
  let res;
  try {
    res = await fetch(url, init);
  } catch {
    throw Object.assign(new Error("Can't reach the SaltyBet server. Is it still running?"), { offline: true });
  }
  let body = null;
  try { body = await res.json(); } catch { /* empty body */ }
  if (!res.ok) {
    const detail = body && body.detail;
    const err = new Error(typeof detail === "string" ? detail : `Request failed (HTTP ${res.status})`);
    err.state = body && body.state;
    throw err;
  }
  return body;
}

// -------------------------------------------------------------------- state

let S = null;                 // last state from the server
const drafts = {};            // per user: {wrestler, amount} not yet a bet
const ui = {
  confirmDelete: null,        // user name whose delete is waiting for a confirm
  confirmStartOver: false,
  editingMatch: false,
  setupType: null,
  setupNames: [],             // wrestler names typed in setup (kept for rematches)
  dismissed: new Set(),       // banner keys closed by the user
  busy: false,
  // Hidden edit mode (5 quick clicks on the logo/title). Never persisted, so
  // a reload always turns it off.
  editMode: false,
  editBalance: null,          // user whose balance input is open
  balanceDraft: "",           // what was typed in that input
  balanceNote: null,          // {name, text}: inline message under a player
  tab: "match",               // match | leaderboard | history (kept in the URL hash)
  confirmHistoryReset: false,
  confirmQuit: false,
  stopped: false,             // the server was stopped with Quit
};
const TABS = ["match", "leaderboard", "history"];
let flashTimer = null;

function flash(text, kind = "ok") {
  const el = document.getElementById("flash");
  el.replaceChildren(h("div", { class: `flash-msg ${kind}` }, text));
  clearTimeout(flashTimer);
  flashTimer = setTimeout(() => el.replaceChildren(), kind === "error" ? 7000 : 3500);
}

/** Run an API call, update the page from its state, report errors inline. */
async function act(method, url, json, okText) {
  if (ui.busy) return null;
  ui.busy = true;
  document.body.classList.add("busy");
  try {
    const out = await api(method, url, json);
    if (out && out.state) setState(out.state);
    const text = okText ? (typeof okText === "function" ? okText(out) : okText) : null;
    if (out && out.saved === false) flash(`Not saved! ${out.save_error || ""}`, "error");
    else if (out && out.history_saved === false) {
      const what = url === "/api/match/resolve" ? "The match was settled, but it"
        : "A finished match that was waiting for this save";
      flash(`${text ? `${text} ` : ""}${what} could not be saved to the match history.`, "error");
    } else if (text) flash(text);
    return out;
  } catch (e) {
    if (e.state) setState(e.state);
    flash(e.message, "error");
    return null;
  } finally {
    ui.busy = false;
    document.body.classList.remove("busy");
  }
}

function setState(state) {
  S = state;
  // Drop drafts for users that are gone; drafts that became bets are kept in
  // sync with the server.
  const names = new Set(S.users.map((u) => u.name));
  for (const n of Object.keys(drafts)) if (!names.has(n) || !S.match) delete drafts[n];
  if (S.match) for (const u of S.users) if (u.bet) drafts[u.name] = { ...u.bet };
  if (ui.confirmDelete && !names.has(ui.confirmDelete)) ui.confirmDelete = null;
  if (ui.editBalance && !names.has(ui.editBalance)) ui.editBalance = null;
  if (ui.balanceNote && !names.has(ui.balanceNote.name)) ui.balanceNote = null;
  if (!S.match) ui.editingMatch = false;
  // Anything may have changed: the other tabs fetch again when shown.
  board.stale = true;
  hist.stale = true;
  render();
}

// ------------------------------------------------------------------- themes

function setupThemes() {
  const select = document.getElementById("theme");
  for (const [key, name] of THEMES) select.append(h("option", { value: key }, name));
  let current = null;
  try { current = localStorage.getItem(THEME_KEY); } catch { /* storage blocked */ }
  if (!THEMES.some(([k]) => k === current)) current = "nord";
  document.documentElement.dataset.theme = current;
  select.value = current;
  select.addEventListener("change", () => {
    document.documentElement.dataset.theme = select.value;
    try { localStorage.setItem(THEME_KEY, select.value); } catch { /* ignore */ }
  });
}

// ---------------------------------------------------------------- edit mode

const EDIT_CLICKS = 5;        // clicks on the logo/title that toggle edit mode
const EDIT_CLICK_GAP = 2000;  // ms allowed between one click and the next

function setupEditToggle() {
  let count = 0;
  let last = 0;
  const onClick = () => {
    const now = Date.now();
    count = now - last <= EDIT_CLICK_GAP ? count + 1 : 1;
    last = now;
    if (count >= EDIT_CLICKS) {
      count = 0;
      setEditMode(!ui.editMode);
    }
  };
  for (const el of document.querySelectorAll(".brand .logo, .brand h1")) el.addEventListener("click", onClick);
}

function setEditMode(on) {
  ui.editMode = on;
  ui.editBalance = null;
  ui.balanceDraft = "";
  ui.balanceNote = null;
  document.body.classList.toggle("edit-mode", on);
  if (S) render();
}

function startBalanceEdit(u) {
  if (u.balance_blocked) {
    ui.editBalance = null;
    ui.balanceNote = { name: u.name, text: u.balance_blocked };
    render();
    return;
  }
  ui.editBalance = u.name;
  ui.balanceDraft = String(u.wrestlebucks);
  ui.balanceNote = null;
  render();
  const input = document.querySelector(`[data-key="${CSS.escape(`bal:${u.name}`)}"]`);
  if (input) { input.focus(); input.select(); }
}

function cancelBalanceEdit() {
  ui.editBalance = null;
  ui.balanceNote = null;
  render();
}

async function saveBalance(name) {
  if (ui.busy) return;
  const raw = ui.balanceDraft.trim().replace(/[$,\s_]/g, "");
  if (!/^[0-9]+$/.test(raw)) {
    ui.balanceNote = { name, text: "Please enter a whole number of WrestleBucks, 0 or more." };
    render();
    return;
  }
  const amount = Number(raw);
  if (amount > S.max_balance) {
    ui.balanceNote = { name, text: `WrestleBucks can be at most ${fmt(S.max_balance)}.` };
    render();
    return;
  }
  ui.busy = true;
  document.body.classList.add("busy");
  try {
    const out = await api("PUT", `/api/balances/${enc(name)}`, { amount });
    ui.editBalance = null;
    ui.balanceNote = null;
    setState(out.state);
    if (out.saved === false) flash(`Not saved! ${out.save_error || ""}`, "error");
    else flash(amount === 0
      ? `${name} now has ${bucks(0)}. They get a bankruptcy hand-out after the next match.`
      : `${name} now has ${bucks(amount)}.`);
  } catch (e) {
    ui.balanceNote = { name, text: e.message };
    if (e.state) setState(e.state); else render();
  } finally {
    ui.busy = false;
    document.body.classList.remove("busy");
  }
}

function renderMoney(u) {
  if (!ui.editMode) return h("div", { class: "money" }, bucks(u.wrestlebucks));
  if (ui.editBalance === u.name) {
    return h("input", {
      type: "text", inputmode: "numeric", class: "money-input", value: ui.balanceDraft,
      "aria-label": `${u.name}'s WrestleBucks (Enter saves, Esc cancels)`, "data-key": `bal:${u.name}`,
      autocomplete: "off", maxlength: 20,
      oninput: (e) => { ui.balanceDraft = e.target.value; },
      onkeydown: (e) => {
        if (e.key === "Enter") { e.preventDefault(); saveBalance(u.name); }
        else if (e.key === "Escape") { e.preventDefault(); cancelBalanceEdit(); }
      },
    });
  }
  const blocked = !!u.balance_blocked;
  return h("button", {
    type: "button", class: `money editable${blocked ? " locked" : ""}`, "data-key": `money:${u.name}`,
    title: blocked ? u.balance_blocked : `Change ${u.name}'s WrestleBucks`,
    "aria-label": `${u.name}: ${bucks(u.wrestlebucks)}. ${blocked ? "Can't be changed right now." : "Click to change."}`,
    "aria-disabled": blocked ? "true" : null,
    onclick: () => startBalanceEdit(u),
  }, bucks(u.wrestlebucks));
}

function renderBalanceNote(u) {
  const note = ui.balanceNote && ui.balanceNote.name === u.name ? ui.balanceNote.text : null;
  const editing = ui.editMode && ui.editBalance === u.name;
  if (!note && !editing) return null;
  return h("div", { class: `balance-note${note ? " bad" : ""}`, role: note ? "alert" : null },
    note ? h("span", {}, note) : null,
    editing ? h("span", { class: "muted" }, "Enter saves · Esc cancels") : null);
}

// ------------------------------------------------------------------- render

function render() {
  if (ui.stopped) return;
  const st = S.status;
  document.getElementById("data-file").textContent = st.data_file;
  document.getElementById("quit").hidden = !st.can_quit;
  const pill = document.getElementById("save-pill");
  pill.hidden = !st.ready;
  pill.className = `pill ${st.saving_enabled ? "good" : "bad"}`;
  pill.textContent = st.saving_enabled ? "Saving on" : "Not saving";
  pill.title = st.saving_enabled ? `Saving to ${st.data_file}` : "Saving is disabled: the data file could not be loaded";

  renderBanners();
  renderTabs(st.ready);

  // Keep focus (and caret) across re-renders, e.g. while tabbing through bets.
  const active = document.activeElement;
  const key = active && active.dataset ? active.dataset.key : null;
  const caret = key && "selectionStart" in active ? [active.selectionStart, active.selectionEnd] : null;

  const app = document.getElementById("app");
  app.classList.toggle("no-users", st.ready && ui.tab === "match" && !S.users.length);
  if (!st.ready) app.replaceChildren(renderBlocked());
  else if (ui.tab === "leaderboard") app.replaceChildren(renderLeaderboard());
  else if (ui.tab === "history") app.replaceChildren(renderHistory());
  else app.replaceChildren(
    h("div", { class: "col-main" }, renderRing(), renderLastResult()),
    h("aside", { class: "col-side" }, renderRoster()),
  );

  if (key) {
    const el = app.querySelector(`[data-key="${CSS.escape(key)}"]`);
    if (el) {
      el.focus();
      if (caret && el.setSelectionRange) try { el.setSelectionRange(...caret); } catch { /* not a text input */ }
    }
  }
}

function banner(key, kind, title, body, actions = [], dismissable = true) {
  if (dismissable && ui.dismissed.has(key)) return null;
  return h("section", { class: `banner ${kind}`, role: kind === "bad" ? "alert" : null },
    h("div", { class: "banner-text" }, h("strong", {}, title), ...body),
    h("div", { class: "banner-actions" },
      ...actions,
      dismissable ? h("button", {
        class: "icon-btn", title: "Dismiss", "aria-label": "Dismiss",
        onclick: () => { ui.dismissed.add(key); renderBanners(); },
      }, "✕") : null),
  );
}

function renderBanners() {
  if (ui.stopped) return;
  const st = S.status;
  const out = [];
  if (ui.confirmQuit && st.can_quit) out.push(quitBanner());
  if (ui.editMode) {
    out.push(banner("edit-mode", "edit", "✏️ Edit mode", [
      h("p", {}, "Click a player's WrestleBucks in the roster to change it. Enter saves, Esc cancels."),
      h("p", { class: "muted" }, "Players with an open bet can't be changed until the match is resolved or cancelled. Edit mode turns off when the page is reloaded."),
    ], [h("button", { class: "btn small", onclick: () => setEditMode(false) }, "Turn off")], false));
  }
  if (st.ready && st.load_failed) {
    const body = [
      h("p", {}, "The data file could not be loaded:"),
      h("p", {}, h("code", {}, st.data_file)),
      h("p", { class: "detail" }, st.load_error),
    ];
    const actions = [];
    if (st.can_start_over) {
      body.push(h("p", {}, "A copy of the file was saved as: ", h("code", {}, st.corrupt_backup)));
      body.push(h("p", {}, "Nothing can be played or saved until you choose to start over."));
      if (!ui.confirmStartOver) {
        actions.push(h("button", { class: "btn danger", onclick: () => { ui.confirmStartOver = true; renderBanners(); } },
          "Start over…"));
      } else {
        body.push(h("p", { class: "confirm-text" },
          "Start with an empty user list and allow saving? The next save replaces the data file (the copy above is kept)."));
        actions.push(
          h("button", { class: "btn danger", "data-key": "start-over-yes", onclick: async () => {
            const ok = await act("POST", "/api/session/start-over", { confirm: true }, "Started over with an empty user list. Saving is on.");
            if (ok) ui.confirmStartOver = false;
          } }, "Yes, start over"),
          h("button", { class: "btn", onclick: () => { ui.confirmStartOver = false; renderBanners(); } }, "Keep file as is"),
        );
      }
    } else {
      body.push(h("p", {}, h("strong", {}, "A backup copy could NOT be made"),
        ", so saving stays disabled for this session and starting over is not offered."));
      body.push(h("p", {}, "Nothing can be played until then. Close SaltyBet, copy the data file above somewhere safe (or fix it), move it out of the way, then restart."));
    }
    out.push(banner("load-failed", "bad", "Could not load your user data", body, actions, false));
  }
  if (st.ready && st.saving_enabled && st.last_save_error) {
    out.push(banner(`save:${st.last_save_error}`, "bad", "Could not save your data",
      [h("p", {}, "Your progress may be lost!"), h("p", { class: "detail" }, st.last_save_error)]));
  }
  if (st.migrated_from) {
    out.push(banner("migrated", "info", "Your user data was moved", [
      h("p", {}, "It was copied from ", h("code", {}, st.migrated_from), " to ", h("code", {}, st.data_file), "."),
      h("p", {}, "From now on it is saved there. The old file was left as is."),
    ]));
  }
  if (st.ready && st.history) out.push(...historyBanners(st.history));
  if (st.startup_refills.length) {
    out.push(banner("startup-refills", "info", "Bankruptcy protection",
      st.startup_refills.map(refillLine)));
  }
  document.getElementById("banners").replaceChildren(...out.filter(Boolean));
}

function refillLine(r) {
  return h("p", { class: "refill" }, "💸 ", h("strong", {}, r.user),
    ` went broke! The wrestling federation gave them ${bucks(r.amount)} to keep them in the game. They now have ${bucks(r.balance)}.`);
}

function renderBlocked() {
  const st = S.status;
  const locked = !!st.lock_error;
  const noLock = !locked && !!st.lock_unavailable;
  return h("section", { class: "card blocked" },
    h("div", { class: "blocked-icon", "aria-hidden": "true" }, locked || noLock ? "🔒" : "⚠️"),
    h("h2", {}, locked ? "SaltyBet is already running"
      : noLock ? "SaltyBet can't lock its data file" : "SaltyBet could not start"),
    h("p", {}, locked
      ? "Another copy of SaltyBet is using this data file. Only one copy can use it at a time, so the two don't overwrite each other's changes."
      : noLock
        ? "SaltyBet uses a lock file to make sure only one copy uses the data file at a time. It could not be created, so nothing is loaded or saved: running without it could lose changes."
        : "The data file could not be opened."),
    h("p", { class: "detail" }, st.lock_error || st.startup_error),
    h("p", {}, "Data file: ", h("code", {}, st.data_file)),
    locked ? h("p", { class: "muted" }, "Quit the other copy (its Quit button, or Ctrl+C in its terminal), then try again.") : null,
    noLock ? h("p", { class: "muted" }, "Make sure the folder of the data file (and the .lock file in it) can be written to, then try again.") : null,
    h("button", { class: "btn primary", onclick: () => act("POST", "/api/session/retry", undefined,
      (o) => o.state.status.ready ? "Data file opened." : null).then((o) => {
        if (o && !o.state.status.ready) flash(locked ? "Still in use by another copy." : "Still can't open the data file.", "error");
      }) }, "Try again"),
  );
}

// --------------------------------------------------------------------- quit

function quitBanner() {
  const openBets = !!S.match && S.users.some((u) => u.bet);
  return banner("quit", "info", "Quit SaltyBet?", [
    h("p", {}, "This stops SaltyBet. Start it again to keep playing."),
    openBets ? h("p", {}, "The open bets on this match are called off (no money was taken).") : null,
  ], [
    h("button", { class: "btn danger", "data-key": "quit-yes", onclick: quit }, "Quit"),
    h("button", { class: "btn", onclick: () => { ui.confirmQuit = false; renderBanners(); } }, "Keep playing"),
  ], false);
}

async function quit() {
  if (ui.busy) return;
  ui.busy = true;
  try {
    await api("POST", "/api/quit");
  } catch (e) {
    flash(e.message, "error");
    return;
  } finally {
    ui.busy = false;
  }
  ui.stopped = true;
  document.getElementById("quit").hidden = true;
  document.getElementById("tabs").hidden = true;
  document.getElementById("banners").replaceChildren();
  document.getElementById("save-pill").hidden = true;
  document.getElementById("app").replaceChildren(h("section", { class: "card blocked" },
    h("div", { class: "blocked-icon", "aria-hidden": "true" }, "👋"),
    h("h2", {}, "SaltyBet has stopped"),
    h("p", {}, "You can close this tab."),
    h("p", { class: "muted" }, "To play again, start SaltyBet again.")));
}

function setupQuit() {
  document.getElementById("quit").addEventListener("click", () => {
    if (!S || ui.stopped) return;
    ui.confirmQuit = true;
    renderBanners();
    window.scrollTo(0, 0);
    const yes = document.querySelector('[data-key="quit-yes"]');
    if (yes) yes.focus();
  });
}

// ------------------------------------------------------------------- roster

function renderRoster() {
  const card = h("section", { class: "card roster", "aria-labelledby": "roster-h" },
    h("div", { class: "card-head" }, h("h2", { id: "roster-h" }, "Roster"),
      h("span", { class: "count" }, S.users.length ? `${S.users.length}` : "")));

  const blocked = S.status.play_blocked;
  const form = h("form", { class: "add-user", onsubmit: async (e) => {
    e.preventDefault();
    if (blocked) { flash(blocked, "error"); return; }
    const input = form.querySelector("input");
    const out = await act("POST", "/api/users", { name: input.value }, (o) => `${o.name} joined with ${bucks(1000)}!`);
    if (out) { const i = document.querySelector('[data-key="new-user"]'); if (i) { i.value = ""; i.focus(); } }
  } },
  h("input", { type: "text", placeholder: "New player name", "aria-label": "New player name",
    maxlength: S.max_name_length, autocomplete: "off", "data-key": "new-user" }),
  h("button", { class: "btn primary", type: "submit", "aria-disabled": blocked ? "true" : null, title: blocked || null }, "Add"),
  blocked ? playBlockedNote(blocked) : null);

  if (!S.users.length) {
    card.append(h("div", { class: "empty" }, h("div", { class: "big" }, "🧑‍🤝‍🧑"),
      h("p", {}, "No players yet."), h("p", { class: "muted" }, "Add a player to start betting. Everyone starts with $1,000.")));
    card.append(form);
    return card;
  }

  const richest = Math.max(...S.users.map((u) => u.wrestlebucks), 1);
  const list = h("ul", { class: "players" });
  for (const u of S.users) {
    const games = u.wins + u.losses;
    const confirming = ui.confirmDelete === u.name;
    list.append(h("li", { class: `player${confirming ? " confirming" : ""}` },
      h("div", { class: "avatar", style: `--hue:${hue(u.name)}`, "aria-hidden": "true" }, initials(u.name)),
      h("div", { class: "who" },
        h("div", { class: "name" }, u.name, u.bet ? h("span", { class: "tag" }, "betting") : null),
        h("div", { class: "record muted" },
          games ? `${u.wins}W – ${u.losses}L · ${u.win_rate}%` : "No bets yet"),
        h("div", { class: "meter", "aria-hidden": "true" },
          h("span", { style: `width:${Math.max(2, (u.wrestlebucks / richest) * 100)}%` }))),
      renderMoney(u),
      confirming
        ? h("div", { class: "confirm-del" },
            h("span", { class: "confirm-del-text" }, `Delete ${u.name} (${bucks(u.wrestlebucks)})?`),
            h("div", { class: "confirm-del-actions" },
              h("button", { class: "btn danger small", "data-key": `del-yes:${u.name}`,
                onclick: async () => {
                  ui.confirmDelete = null;
                  await act("DELETE", `/api/users/${enc(u.name)}`, undefined, `${u.name} was deleted.`);
                } }, "Delete"),
              h("button", { class: "btn small", onclick: () => { ui.confirmDelete = null; render(); } }, "Keep")))
        : h("button", {
            class: "icon-btn del", "aria-label": `Delete ${u.name}`,
            title: u.delete_blocked || `Delete ${u.name}`,
            "aria-disabled": u.delete_blocked ? "true" : null,
            onclick: () => {
              if (u.delete_blocked) { flash(u.delete_blocked, "error"); return; }
              ui.confirmDelete = u.name; render();
            },
          }, TRASH_ICON()),
      renderBalanceNote(u),
    ));
  }
  card.append(list, form);
  return card;
}

function TRASH_ICON() {
  const span = h("span", { "aria-hidden": "true" });
  span.innerHTML = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14H6L5 6"/><path d="M10 11v6M14 11v6"/></svg>`;
  return span;
}

function initials(name) {
  const parts = name.trim().split(/\s+/);
  const first = (w) => [...w][0] || "";
  return (parts.length > 1 ? first(parts[0]) + first(parts[1]) : first(name)).toUpperCase();
}

function hue(name) {
  let x = 0;
  for (const ch of name) x = (x * 31 + ch.codePointAt(0)) % 360;
  return x;
}

// --------------------------------------------------------------------- ring

function renderRing() {
  if (!S.match || ui.editingMatch) return renderSetup();
  return renderMatch();
}

/** Why nothing can be played (the users file could not be loaded). */
function playBlockedNote(reason) {
  return h("p", { class: "blocked-note", role: "alert" }, "⛔ ", reason);
}

function renderSetup() {
  const types = Object.keys(S.match_types);
  if (!ui.setupType) ui.setupType = types[0];
  const n = S.match_types[ui.setupType];
  const editing = !!S.match;

  const card = h("section", { class: "card ring", "aria-labelledby": "ring-h" },
    h("div", { class: "card-head" }, h("h2", { id: "ring-h" }, editing ? "Edit match" : "New match")));

  const chips = h("div", { class: "chips", role: "radiogroup", "aria-label": "Match type" },
    types.map((t) => h("button", {
      type: "button", role: "radio", "aria-checked": String(t === ui.setupType),
      class: `chip${t === ui.setupType ? " on" : ""}`, "data-key": `type:${t}`,
      onclick: () => { ui.setupType = t; render(); },
    }, t, h("small", {}, ` ${S.match_types[t]}`))));

  const inputs = h("div", { class: "wrestler-inputs" });
  for (let i = 0; i < n; i++) {
    inputs.append(h("label", { class: "corner", style: `--corner:var(--c${i + 1})` },
      h("span", { class: "corner-n" }, String(i + 1)),
      h("input", {
        type: "text", placeholder: `Wrestler / team ${i + 1}`, "aria-label": `Wrestler or team ${i + 1}`,
        value: ui.setupNames[i] || "", autocomplete: "off", "data-key": `w:${i}`,
        oninput: (e) => { ui.setupNames[i] = e.target.value; },
      })));
  }

  const blocked = S.status.play_blocked;
  const form = h("form", { class: "setup", onsubmit: async (e) => {
    e.preventDefault();
    if (blocked) { flash(blocked, "error"); return; }
    const wrestlers = ui.setupNames.slice(0, n).concat(Array(n).fill("")).slice(0, n);
    const out = await act("POST", "/api/match", { type: ui.setupType, wrestlers }, "Match is set. Place your bets!");
    if (out) ui.editingMatch = false, render();
  } },
  chips, inputs,
  h("div", { class: "row-end" },
    editing ? h("button", { type: "button", class: "btn", onclick: () => { ui.editingMatch = false; render(); } }, "Back") : null,
    h("button", { type: "submit", class: "btn primary big", "aria-disabled": blocked ? "true" : null, title: blocked || null },
      editing ? "Update match" : "Start match")));

  if (blocked) card.append(playBlockedNote(blocked));
  card.append(form);
  if (!S.users.length && !blocked) card.append(h("p", { class: "hint muted" }, "Tip: add players in the roster so they can bet."));
  return card;
}

function renderMatch() {
  const m = S.match;
  const corner = (w) => `--corner:var(--c${m.wrestlers.indexOf(w) + 1})`;
  const card = h("section", { class: "card ring live", "aria-labelledby": "ring-h" });
  card.append(h("div", { class: "card-head" },
    h("h2", { id: "ring-h" }, m.type),
    h("span", { class: "pot" }, m.bets ? `${m.bets} bet${m.bets > 1 ? "s" : ""} · pot ${bucks(m.pot)}` : "No bets yet"),
    m.bets ? null : h("button", { class: "btn small ghost", onclick: () => {
      ui.editingMatch = true; ui.setupType = m.type; ui.setupNames = [...m.wrestlers]; render();
    } }, "Edit")));

  const vs = h("div", { class: "versus" });
  m.wrestlers.forEach((w, i) => {
    if (i) vs.append(h("span", { class: "vs" }, "vs"));
    vs.append(h("span", { class: "fighter", style: corner(w) }, w));
  });
  card.append(vs);

  // Bets: one row per player, side + stake inline.
  const bets = h("div", { class: "bets" }, h("h3", {}, "Bets"));
  if (!S.users.length) {
    bets.append(h("div", { class: "empty slim" }, h("p", {}, "No players to bet. Add some in the roster.")));
  }
  for (const u of S.users) bets.append(renderBetRow(u, m, corner));
  card.append(bets);

  // Resolve: one click on the winner, or call it off.
  const backing = {};
  for (const u of S.users) if (u.bet) {
    const b = (backing[u.bet.wrestler] ||= { n: 0, amount: 0 });
    b.n += 1; b.amount += u.bet.amount;
  }
  card.append(h("div", { class: "resolve" },
    h("h3", {}, "Who won?"),
    h("div", { class: "winners" }, m.wrestlers.map((w) => h("button", {
      class: "btn winner", style: corner(w), "data-key": `win:${w}`,
      onclick: () => act("POST", "/api/match/resolve", { winner: w }, `🏆 ${w} wins!`),
    }, h("span", { class: "trophy", "aria-hidden": "true" }, "🏆"), h("span", { class: "wname" }, w),
    h("small", {}, backing[w] ? `${backing[w].n} backer${backing[w].n > 1 ? "s" : ""} · ${bucks(backing[w].amount)}` : "no backers")))),
    h("button", {
      class: "btn ghost nocontest", "data-key": "cancel",
      onclick: () => act("POST", "/api/match/cancel", undefined,
        m.bets ? "No contest. All bets are off; nobody won or lost anything." : "Match cancelled."),
    }, "No contest (cancel match)")));
  return card;
}

function renderBetRow(u, m, corner) {
  const d = drafts[u.name] || {};
  const placed = !!u.bet;
  const broke = u.stakes.all_in <= 0;
  let rowAction = false;
  let rowActionTimer = null;

  const submit = (patch) => {
    // Always build on the latest draft: typing in the stake box and then
    // choosing a side/quick stake can happen before the page re-renders.
    const next = { ...(drafts[u.name] || d), ...patch };
    drafts[u.name] = next;
    if (next.wrestler && Number.isInteger(next.amount) && next.amount > 0) {
      act("PUT", `/api/bets/${enc(u.name)}`, { wrestler: next.wrestler, amount: next.amount },
        `${u.name}: ${bucks(next.amount)} on ${next.wrestler}.`);
    } else render();
  };

  const parseStake = (text) => {
    const raw = text.trim().replace(/[$,\s]/g, "");
    if (!raw) return { amount: null };
    if (!/^[0-9]+$/.test(raw)) return { error: "Please enter a whole number, e.g. 100!" };
    const amount = parseInt(raw, 10);
    if (!Number.isSafeInteger(amount)) return { error: "That stake is too big!" };
    return { amount };
  };

  const commitStake = (text) => {
    const parsed = parseStake(text);
    if (parsed.error) { flash(parsed.error, "error"); return; }
    submit({ amount: parsed.amount });
  };

  // Clicking a side or quick-stake button blurs the stake box first. Its
  // change handler must not place a bet on the old side before the click can
  // pick the new one; the click itself reads the typed stake and submits both.
  const markRowAction = () => {
    rowAction = true;
    clearTimeout(rowActionTimer);
    rowActionTimer = setTimeout(() => { rowAction = false; }, 1000);
  };
  const clearRowAction = () => {
    rowAction = false;
    clearTimeout(rowActionTimer);
  };
  const isRowActionTarget = (el) => {
    if (!el || !el.matches || !el.matches(".side, .quick")) return false;
    const row = stakeInput.closest(".bet-row");
    return !!row && el.closest(".bet-row") === row;
  };

  const sides = h("div", { class: "sides", role: "group", "aria-label": `${u.name} bets on` },
    m.wrestlers.map((w) => h("button", {
      type: "button", class: `side${d.wrestler === w ? " on" : ""}`, style: corner(w),
      "aria-pressed": String(d.wrestler === w), "data-key": `side:${u.name}:${w}`, disabled: broke,
      onpointerdown: markRowAction,
      onclick: () => {
        clearRowAction();
        const parsed = parseStake(stakeInput.value);
        if (parsed.error) { flash(parsed.error, "error"); return; }
        submit({ wrestler: w, amount: parsed.amount });
      },
    }, w)));

  const stakeInput = h("input", {
    type: "text", inputmode: "numeric", class: "stake", placeholder: "Stake",
    "aria-label": `${u.name}'s stake`, "data-key": `stake:${u.name}`, disabled: broke,
    value: d.amount != null ? String(d.amount) : "",
    onkeydown: (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        clearRowAction();
        commitStake(e.target.value);
      }
    },
    onchange: (e) => {
      if (rowAction || isRowActionTarget(document.activeElement)) return;
      commitStake(e.target.value);
    },
  });
  const quick = [["quarter", "¼"], ["half", "½"], ["all_in", "All-in"]].map(([k, label]) => h("button", {
    type: "button", class: `quick${d.amount === u.stakes[k] && d.amount ? " on" : ""}`, disabled: broke,
    title: `${label === "All-in" ? "All in" : label}: ${bucks(u.stakes[k])}`, "data-key": `q:${u.name}:${k}`,
    "aria-label": `${u.name} stake ${k.replace("_", " ")}: ${u.stakes[k]}`,
    onpointerdown: markRowAction,
    onclick: () => {
      clearRowAction();
      submit({ amount: u.stakes[k] });
    },
  }, label));

  return h("div", { class: `bet-row${placed ? " placed" : ""}` },
    h("div", { class: "bettor" },
      h("span", { class: "avatar small", style: `--hue:${hue(u.name)}`, "aria-hidden": "true" }, initials(u.name)),
      h("div", {}, h("div", { class: "name" }, u.name), h("div", { class: "muted small-text" }, `${bucks(u.wrestlebucks)} available`))),
    sides,
    h("div", { class: "stake-box" }, stakeInput, ...quick),
    h("div", { class: "bet-state" },
      placed
        ? h("span", { class: "ok-tag", title: "Bet placed" }, "✓ ", h("span", { class: "ok-text" }, "In"))
        : h("span", { class: "muted small-text" }, broke ? "Broke" : d.wrestler || d.amount ? "Pick both" : ""),
      placed || d.wrestler || d.amount ? h("button", {
        class: "icon-btn", "aria-label": `Clear ${u.name}'s bet`, title: "Clear bet", "data-key": `clear:${u.name}`,
        onclick: () => {
          delete drafts[u.name];
          if (placed) act("DELETE", `/api/bets/${enc(u.name)}`, undefined, `${u.name}'s bet was withdrawn.`);
          else render();
        },
      }, "✕") : null));
}

// ------------------------------------------------------------- last result

function renderLastResult() {
  const r = S.last_result;
  if (!r) {
    if (S.match) return null;
    return h("section", { class: "card result empty-result" },
      h("div", { class: "empty" }, h("div", { class: "big" }, "🎤"),
        h("p", {}, "No matches yet this session."),
        h("p", { class: "muted" }, "Set up a match, let everyone pick a side and a stake, then click the winner.")));
  }
  const title = r.kind === "cancelled" ? "No contest" : `🏆 ${r.winner} wins!`;
  const card = h("section", { class: `card result ${r.kind}`, "aria-labelledby": "result-h" },
    h("div", { class: "card-head" }, h("h2", { id: "result-h" }, "Last match"),
      h("span", { class: "muted small-text" }, `${r.match.type}: ${r.match.wrestlers.join(" vs ")}`)),
    h("div", { class: "result-title" }, title));

  if (r.kind === "cancelled") {
    card.append(h("p", { class: "muted" }, r.bets
      ? `${r.bets} bet${r.bets > 1 ? "s were" : " was"} called off. Nobody won or lost anything.`
      : "The match was cancelled."));
  } else if (!r.results.length) {
    card.append(h("p", { class: "muted" }, "No bets were placed on this match."));
  } else {
    card.append(h("ul", { class: "results" }, r.results.map((x) => h("li", { class: x.won ? "won" : "lost" },
      h("span", { class: "name" }, x.user),
      h("span", { class: "muted small-text" }, `${bucks(x.amount)} on ${x.wrestler}`),
      h("span", { class: "delta" }, x.won ? `+${fmt(x.net)}` : `−${fmt(x.amount)}`),
      h("span", { class: "bal" }, bucks(x.balance))))));
  }
  if (r.refills && r.refills.length) {
    card.append(h("div", { class: "refills" }, h("h3", {}, "Bankruptcy protection"), r.refills.map(refillLine)));
  }
  if (!S.match && r.match) {
    card.append(h("div", { class: "row-end" }, h("button", {
      class: "btn", onclick: () => act("POST", "/api/match", { type: r.match.type, wrestlers: r.match.wrestlers },
        "Rematch is set. Place your bets!"),
    }, "↻ Rematch")));
  }
  return card;
}

// --------------------------------------------------------------------- tabs

function tabFromHash() {
  const t = location.hash.replace(/^#/, "");
  return TABS.includes(t) ? t : "match";
}

function setupTabs() {
  ui.tab = tabFromHash();
  window.addEventListener("hashchange", () => {
    const t = tabFromHash();
    if (t === ui.tab) return;
    ui.tab = t;
    if (S) { render(); window.scrollTo(0, 0); }
  });
}

function renderTabs(ready) {
  const nav = document.getElementById("tabs");
  nav.hidden = !ready;
  for (const a of nav.querySelectorAll(".tab")) {
    const on = a.dataset.tab === ui.tab;
    a.classList.toggle("on", on);
    a.setAttribute("aria-selected", String(on));
    if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  }
  if (ready && ui.tab === "leaderboard" && board.stale && !board.loading) loadBoard();
  if (ready && ui.tab === "history" && hist.stale && !hist.loading) loadHistory();
}

const signed = (n) => (n > 0 ? `+${fmt(n)}` : n < 0 ? `−${fmt(-n)}` : "0");
const when = (iso) => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso
    : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
};

function historyBanners(hs) {
  const out = [];
  if (hs.load_failed) {
    const body = [
      h("p", {}, hs.disabled ? "The match history file can't be used:" : "The match history file could not be loaded:"),
      h("p", {}, h("code", {}, hs.file)),
      h("p", { class: "detail" }, hs.load_error),
      h("p", {}, "Betting, results and WrestleBucks work as usual (they are saved in the users file). New matches are not written to the history file."),
    ];
    const actions = [];
    if (hs.disabled) {
      body.push(h("p", {}, "The match history is turned off until SaltyBet is restarted. Nothing is written to the file, so the matches of this session are not kept."));
    } else if (hs.can_start_over) {
      body.push(h("p", {}, "A copy of the file was saved as: ", h("code", {}, hs.corrupt_backup)));
      if (!ui.confirmHistoryReset) {
        actions.push(h("button", { class: "btn danger", onclick: () => { ui.confirmHistoryReset = true; renderBanners(); } },
          "Start a new history…"));
      } else {
        body.push(h("p", { class: "confirm-text" },
          "Start a new, empty match history (keeping matches from this session)? The history file is replaced; the copy above is kept."));
        actions.push(
          h("button", { class: "btn danger", "data-key": "history-reset-yes", onclick: async () => {
            const out = await act("POST", "/api/history/start-over", { confirm: true });
            if (out) {
              ui.confirmHistoryReset = false;
              if (out.history_saved === false) flash(`New history not saved: ${out.history_error || ""}`, "error");
              else flash("Started a new match history.");
              renderBanners();
            }
          } }, "Yes, start a new history"),
          h("button", { class: "btn", onclick: () => { ui.confirmHistoryReset = false; renderBanners(); } }, "Keep file as is"),
        );
      }
    } else {
      body.push(h("p", {}, h("strong", {}, "A backup copy could NOT be made"),
        ", so the history file is left alone for this session. Close SaltyBet, copy the file somewhere safe (or fix it), move it out of the way, then restart."));
    }
    out.push(banner("history-load-failed", "bad", "Could not load the match history", body, actions, false));
  } else if (hs.last_save_error) {
    out.push(banner(`history-save:${hs.last_save_error}`, "bad", "Could not save the match history", [
      h("p", {}, "Matches still settle and WrestleBucks are saved as usual. The missing matches are kept while SaltyBet runs and written with the next match that saves, or when SaltyBet is closed. If the history still can't be saved then, they are lost."),
      h("p", { class: "detail" }, hs.last_save_error),
    ]));
  }
  return out;
}

// -------------------------------------------------------------- leaderboard

const board = {
  rows: null, note: "", since: null, loading: false, error: null, stale: true,
  sort: "wrestlebucks", asc: false,
};
const BOARD_COLS = [
  // key, label, short label (phone), numeric
  ["name", "Player", "Player", false],
  ["wrestlebucks", "WrestleBucks", "Bucks", true],
  ["wins", "Wins", "W", true],
  ["losses", "Losses", "L", true],
  ["win_rate", "Win rate", "Win %", true],
  ["net_profit", "Net profit*", "Net*", true],
];

async function loadBoard() {
  board.loading = true;
  board.stale = false;
  try {
    const out = await api("GET", "/api/leaderboard");
    board.rows = out.rows;
    board.note = out.net_profit_note;
    board.since = out.net_profit_since;
    board.error = null;
  } catch (e) {
    board.error = e.message;
    if (e.state) S = e.state;
  } finally {
    board.loading = false;
  }
  if (ui.tab === "leaderboard") render();
}

function sortBoard(key) {
  if (board.sort === key) board.asc = !board.asc;
  else { board.sort = key; board.asc = key === "name"; }
  render();
}

function sortedRows() {
  const key = board.sort;
  const dir = board.asc ? 1 : -1;
  const byName = (a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" });
  return [...board.rows].sort((a, b) => {
    if (key === "name") return dir * byName(a, b);
    return dir * (a[key] - b[key]) || (b.wrestlebucks - a.wrestlebucks) || byName(a, b);
  });
}

function renderLeaderboard() {
  const card = h("section", { class: "card board", "aria-labelledby": "board-h" },
    h("div", { class: "card-head" }, h("h2", { id: "board-h" }, "Leaderboard"),
      h("span", { class: "count" }, board.rows && board.rows.length ? `${board.rows.length}` : "")));
  if (board.error) {
    card.append(h("div", { class: "empty" }, h("p", {}, "Couldn't load the leaderboard."),
      h("p", { class: "detail" }, board.error),
      h("button", { class: "btn", onclick: loadBoard }, "Try again")));
    return card;
  }
  if (!board.rows) { card.append(h("div", { class: "skeleton" })); return card; }
  if (!board.rows.length) {
    card.append(h("div", { class: "empty" }, h("div", { class: "big" }, "🏅"),
      h("p", {}, "No players yet."), h("p", { class: "muted" }, "Add players on the Match tab; they show up here.")));
    return card;
  }

  // A sort picker too: on a phone the table header is hidden.
  card.append(h("label", { class: "sort-pick" }, h("span", { class: "muted" }, "Sort by"),
    h("select", { "aria-label": "Sort leaderboard by", "data-key": "board-sort",
      onchange: (e) => { board.sort = e.target.value; board.asc = board.sort === "name"; render(); } },
    BOARD_COLS.map(([k, label]) => h("option", { value: k, selected: k === board.sort }, label.replace("*", ""))))));

  const head = h("tr", {}, h("th", { scope: "col", class: "rank" }, "#"),
    BOARD_COLS.map(([k, label, , num]) => {
      const on = board.sort === k;
      return h("th", { scope: "col", class: num ? "num" : null,
        "aria-sort": on ? (board.asc ? "ascending" : "descending") : null },
      h("button", { type: "button", class: `sort${on ? " on" : ""}`, "data-key": `sort:${k}`,
        title: `Sort by ${label.replace("*", "").toLowerCase()}`, onclick: () => sortBoard(k) },
      label, h("span", { class: "arrow", "aria-hidden": "true" }, on ? (board.asc ? "▲" : "▼") : "↕")));
    }));
  const body = h("tbody", {}, sortedRows().map((r, i) => h("tr", {},
    h("td", { class: "rank" }, i < 3 ? ["🥇", "🥈", "🥉"][i] : String(i + 1)),
    h("td", { class: "player-cell" },
      h("span", { class: "avatar small", style: `--hue:${hue(r.name)}`, "aria-hidden": "true" }, initials(r.name)),
      h("span", { class: "name" }, r.name)),
    h("td", { class: "num money-cell", "data-label": "WrestleBucks" }, bucks(r.wrestlebucks)),
    h("td", { class: "num", "data-label": "Wins" }, fmt(r.wins)),
    h("td", { class: "num", "data-label": "Losses" }, fmt(r.losses)),
    h("td", { class: "num", "data-label": "Win rate" }, r.wins + r.losses ? `${r.win_rate}%` : "–"),
    h("td", { class: `num ${r.net_profit > 0 ? "up" : r.net_profit < 0 ? "down" : ""}`, "data-label": "Net profit*" },
      signed(r.net_profit)),
    // One summary line instead of the number columns on a phone.
    h("td", { class: "phone-stats muted" },
      `${fmt(r.wins)}W – ${fmt(r.losses)}L · ${r.wins + r.losses ? `${r.win_rate}%` : "–"} · Net* `,
      h("span", { class: r.net_profit > 0 ? "up" : r.net_profit < 0 ? "down" : null }, signed(r.net_profit))))));
  card.append(h("div", { class: "table-wrap" }, h("table", { class: "board-table" }, h("thead", {}, head), body)));
  card.append(h("p", { class: "note muted" }, "* ", board.note,
    board.since ? ` History started ${when(board.since)}.` : " No matches have been recorded yet."));
  return card;
}

// ------------------------------------------------------------------ history

const HISTORY_PAGE = 20;
const hist = {
  matches: [], nextBefore: null, names: { users: [], wrestlers: [] }, players: [], total: 0,
  user: "", wrestler: "", wrestlerDraft: "", loading: false, error: null, stale: true, loaded: false, seq: 0,
};

async function loadHistory(more = false) {
  if (more && hist.loading) return;
  // A newer request (e.g. a filter changed meanwhile) wins over older ones.
  const seq = ++hist.seq;
  hist.loading = true;
  hist.stale = false;
  if (!more) render();
  const q = new URLSearchParams({ limit: String(HISTORY_PAGE) });
  if (more && hist.nextBefore != null) q.set("before", String(hist.nextBefore));
  if (hist.user) q.set("user", hist.user);
  if (hist.wrestler) q.set("wrestler", hist.wrestler);
  try {
    const out = await api("GET", `/api/history?${q}`);
    if (seq !== hist.seq) return;
    hist.matches = more ? hist.matches.concat(out.matches) : out.matches;
    hist.nextBefore = out.next_before;
    hist.names = out.names;
    hist.players = out.players;
    hist.total = out.history.matches;
    hist.error = null;
    hist.loaded = true;
  } catch (e) {
    if (seq !== hist.seq) return;
    hist.error = e.message;
    if (!more) { hist.matches = []; hist.nextBefore = null; }
  } finally {
    if (seq === hist.seq) {
      hist.loading = false;
      if (ui.tab === "history") render();
    }
  }
}

function setHistoryFilter(patch) {
  Object.assign(hist, patch);
  hist.wrestlerDraft = hist.wrestler;
  loadHistory();
}

function renderHistory() {
  const card = h("section", { class: "card history", "aria-labelledby": "history-h" },
    h("div", { class: "card-head" }, h("h2", { id: "history-h" }, "Match history"),
      h("span", { class: "count" }, hist.total ? `${hist.total}` : "")));

  const filtering = !!(hist.user || hist.wrestler);
  if (hist.total || filtering) {
    const users = [...hist.names.users];
    if (hist.user && !users.includes(hist.user)) users.unshift(hist.user);
    const form = h("form", { class: "filters", role: "search", onsubmit: (e) => {
      e.preventDefault();
      setHistoryFilter({ wrestler: hist.wrestlerDraft.trim() });
    } },
    h("label", { class: "filter" }, h("span", { class: "muted" }, "Player"),
      h("select", { "aria-label": "Show matches of player", "data-key": "filter-user",
        onchange: (e) => setHistoryFilter({ user: e.target.value }) },
      h("option", { value: "" }, "All players"),
      users.map((n) => h("option", { value: n, selected: n === hist.user }, n)))),
    h("label", { class: "filter" }, h("span", { class: "muted" }, "Wrestler"),
      h("input", { type: "text", list: "wrestler-names", placeholder: "Any wrestler", autocomplete: "off",
        "aria-label": "Show matches of wrestler", "data-key": "filter-wrestler", value: hist.wrestlerDraft,
        oninput: (e) => { hist.wrestlerDraft = e.target.value; },
        onchange: (e) => { if (e.target.value.trim() !== hist.wrestler) setHistoryFilter({ wrestler: e.target.value.trim() }); } }),
      h("datalist", { id: "wrestler-names" }, hist.names.wrestlers.map((n) => h("option", { value: n })))),
    h("div", { class: "filter-actions" },
      h("button", { type: "submit", class: "btn" }, "Filter"),
      filtering ? h("button", { type: "button", class: "btn ghost", "data-key": "filter-clear",
        onclick: () => setHistoryFilter({ user: "", wrestler: "" }) }, "Clear") : null));
    card.append(form);
  }

  if (hist.error) {
    card.append(h("div", { class: "empty" }, h("p", {}, "Couldn't load the match history."),
      h("p", { class: "detail" }, hist.error),
      h("button", { class: "btn", onclick: () => loadHistory() }, "Try again")));
    return card;
  }
  if (!hist.loaded) { card.append(h("div", { class: "skeleton" })); return card; }
  if (!hist.matches.length) {
    card.append(filtering
      ? h("div", { class: "empty" }, h("div", { class: "big" }, "🔍"),
          h("p", {}, "No matches match these filters."),
          h("p", { class: "muted" }, [hist.user ? `Player: ${hist.user}` : null, hist.wrestler ? `Wrestler: ${hist.wrestler}` : null].filter(Boolean).join(" · ")),
          h("button", { class: "btn", onclick: () => setHistoryFilter({ user: "", wrestler: "" }) }, "Clear filters"))
      : h("div", { class: "empty" }, h("div", { class: "big" }, "📜"),
          h("p", {}, "No matches recorded yet"),
          h("p", { class: "muted" }, "Every match you resolve or call off from now on shows up here, newest first.")));
    return card;
  }

  // Names to mark as deleted (not when the users file failed to load).
  const current = S.status.load_failed ? null : new Set(hist.players);
  card.append(h("ol", { class: "matches" }, hist.matches.map((m) => renderHistoryMatch(m, current))));
  if (hist.nextBefore != null) {
    card.append(h("div", { class: "more" }, h("button", {
      class: "btn", "data-key": "load-more", disabled: hist.loading, onclick: () => loadHistory(true),
    }, hist.loading ? "Loading…" : "Load more")));
  } else if (hist.matches.length > HISTORY_PAGE) {
    card.append(h("p", { class: "more muted small-text" }, "That's every match."));
  }
  return card;
}

function renderHistoryMatch(m, current) {
  const corner = (w) => `--corner:var(--c${m.wrestlers.indexOf(w) + 1})`;
  const vs = [];
  m.wrestlers.forEach((w, i) => {
    if (i) vs.push(h("span", { class: "vs" }, "vs"));
    vs.push(h("span", { class: `hw${w === m.winner ? " won" : ""}`, style: corner(w) }, w));
  });
  const bets = m.bets.length
    ? h("ul", { class: "hbets" }, m.bets.map((b) => {
        const kind = m.cancelled ? "off" : b.net > 0 ? "won" : "lost";
        return h("li", { class: kind },
          h("span", { class: "name" }, b.user,
            !current || current.has(b.user) ? null : h("span", { class: "tag gone", title: "No longer a player" }, "deleted")),
          h("span", { class: "muted small-text" }, `${bucks(b.amount)} on ${b.wrestler}`),
          h("span", { class: "delta" }, m.cancelled ? "called off" : signed(b.net)));
      }))
    : h("p", { class: "muted small-text nobets" }, m.cancelled ? "No bets were placed." : "No bets were placed on this match.");
  return h("li", { class: `hmatch${m.cancelled ? " cancelled" : ""}` },
    h("div", { class: "hhead" },
      h("span", { class: "htype" }, m.type),
      m.cancelled ? h("span", { class: "nc-tag" }, "No contest") : h("span", { class: "win-tag" }, `🏆 ${m.winner} wins`),
      h("time", { class: "muted small-text", datetime: m.time }, when(m.time))),
    h("div", { class: "hvs" }, vs),
    bets);
}

// --------------------------------------------------------------------- boot

async function load() {
  try {
    setState(await api("GET", "/api/state"));
  } catch (e) {
    document.getElementById("app").replaceChildren(h("section", { class: "card blocked" },
      h("div", { class: "blocked-icon" }, "⚠️"), h("h2", {}, "Can't load SaltyBet"),
      h("p", { class: "detail" }, e.message),
      h("button", { class: "btn primary", onclick: load }, "Try again")));
  }
}

setupThemes();
setupEditToggle();
setupTabs();
setupQuit();
load();
