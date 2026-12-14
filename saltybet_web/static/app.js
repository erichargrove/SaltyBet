// SaltyBet web UI: one screen for the roster, match setup, bets and the
// result. All rules live in the Python backend; this file only renders the
// state it returns and sends what the user clicks.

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
};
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
    if (out && out.saved === false) flash(`Not saved! ${out.save_error || ""}`, "error");
    else if (okText) flash(typeof okText === "function" ? okText(out) : okText);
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
  const st = S.status;
  document.getElementById("data-file").textContent = st.data_file;
  const pill = document.getElementById("save-pill");
  pill.hidden = !st.ready;
  pill.className = `pill ${st.saving_enabled ? "good" : "bad"}`;
  pill.textContent = st.saving_enabled ? "Saving on" : "Not saving";
  pill.title = st.saving_enabled ? `Saving to ${st.data_file}` : "Saving is disabled: the data file could not be loaded";

  renderBanners();

  // Keep focus (and caret) across re-renders, e.g. while tabbing through bets.
  const active = document.activeElement;
  const key = active && active.dataset ? active.dataset.key : null;
  const caret = key && "selectionStart" in active ? [active.selectionStart, active.selectionEnd] : null;

  const app = document.getElementById("app");
  app.classList.toggle("no-users", st.ready && !S.users.length);
  if (!st.ready) app.replaceChildren(renderBlocked());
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
  const st = S.status;
  const out = [];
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
      body.push(h("p", {}, "Nothing is saved until you choose to start over."));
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
      body.push(h("p", {}, "Close SaltyBet, copy the data file above somewhere safe (or fix it), move it out of the way, then restart."));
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
    locked ? h("p", { class: "muted" }, "Close the other copy (another SaltyBet window or terminal), then try again.") : null,
    noLock ? h("p", { class: "muted" }, "Make sure the folder of the data file (and the .lock file in it) can be written to, then try again.") : null,
    h("button", { class: "btn primary", onclick: () => act("POST", "/api/session/retry", undefined,
      (o) => o.state.status.ready ? "Data file opened." : null).then((o) => {
        if (o && !o.state.status.ready) flash(locked ? "Still in use by another copy." : "Still can't open the data file.", "error");
      }) }, "Try again"),
  );
}

// ------------------------------------------------------------------- roster

function renderRoster() {
  const card = h("section", { class: "card roster", "aria-labelledby": "roster-h" },
    h("div", { class: "card-head" }, h("h2", { id: "roster-h" }, "Roster"),
      h("span", { class: "count" }, S.users.length ? `${S.users.length}` : "")));

  const form = h("form", { class: "add-user", onsubmit: async (e) => {
    e.preventDefault();
    const input = form.querySelector("input");
    const out = await act("POST", "/api/users", { name: input.value }, (o) => `${o.name} joined with ${bucks(1000)}!`);
    if (out) { const i = document.querySelector('[data-key="new-user"]'); if (i) { i.value = ""; i.focus(); } }
  } },
  h("input", { type: "text", placeholder: "New player name", "aria-label": "New player name",
    maxlength: S.max_name_length, autocomplete: "off", "data-key": "new-user" }),
  h("button", { class: "btn primary", type: "submit" }, "Add"));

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
            h("span", {}, `Delete ${u.name} (${bucks(u.wrestlebucks)})?`),
            h("button", { class: "btn danger small", "data-key": `del-yes:${u.name}`,
              onclick: async () => {
                ui.confirmDelete = null;
                await act("DELETE", `/api/users/${enc(u.name)}`, undefined, `${u.name} was deleted.`);
              } }, "Delete"),
            h("button", { class: "btn small", onclick: () => { ui.confirmDelete = null; render(); } }, "Keep"))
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

  const form = h("form", { class: "setup", onsubmit: async (e) => {
    e.preventDefault();
    const wrestlers = ui.setupNames.slice(0, n).concat(Array(n).fill("")).slice(0, n);
    const out = await act("POST", "/api/match", { type: ui.setupType, wrestlers }, "Match is set. Place your bets!");
    if (out) ui.editingMatch = false, render();
  } },
  chips, inputs,
  h("div", { class: "row-end" },
    editing ? h("button", { type: "button", class: "btn", onclick: () => { ui.editingMatch = false; render(); } }, "Back") : null,
    h("button", { type: "submit", class: "btn primary big" }, editing ? "Update match" : "Start match")));

  card.append(form);
  if (!S.users.length) card.append(h("p", { class: "hint muted" }, "Tip: add players in the roster so they can bet."));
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

  const submit = (patch) => {
    const next = { ...d, ...patch };
    drafts[u.name] = next;
    if (next.wrestler && Number.isInteger(next.amount) && next.amount > 0) {
      act("PUT", `/api/bets/${enc(u.name)}`, { wrestler: next.wrestler, amount: next.amount },
        `${u.name}: ${bucks(next.amount)} on ${next.wrestler}.`);
    } else render();
  };

  const sides = h("div", { class: "sides", role: "group", "aria-label": `${u.name} bets on` },
    m.wrestlers.map((w) => h("button", {
      type: "button", class: `side${d.wrestler === w ? " on" : ""}`, style: corner(w),
      "aria-pressed": String(d.wrestler === w), "data-key": `side:${u.name}:${w}`, disabled: broke,
      onclick: () => submit({ wrestler: w }),
    }, w)));

  const stakeInput = h("input", {
    type: "text", inputmode: "numeric", class: "stake", placeholder: "Stake",
    "aria-label": `${u.name}'s stake`, "data-key": `stake:${u.name}`, disabled: broke,
    value: d.amount != null ? String(d.amount) : "",
    onkeydown: (e) => { if (e.key === "Enter") { e.preventDefault(); e.target.blur(); } },
    onchange: (e) => {
      const raw = e.target.value.trim().replace(/[$,\s]/g, "");
      if (!raw) { submit({ amount: null }); return; }
      if (!/^[0-9]+$/.test(raw)) { flash("Please enter a whole number, e.g. 100!", "error"); return; }
      submit({ amount: parseInt(raw, 10) });
    },
  });
  const quick = [["quarter", "¼"], ["half", "½"], ["all_in", "All-in"]].map(([k, label]) => h("button", {
    type: "button", class: `quick${d.amount === u.stakes[k] && d.amount ? " on" : ""}`, disabled: broke,
    title: `${label === "All-in" ? "All in" : label}: ${bucks(u.stakes[k])}`, "data-key": `q:${u.name}:${k}`,
    "aria-label": `${u.name} stake ${k.replace("_", " ")}: ${u.stakes[k]}`,
    onclick: () => submit({ amount: u.stakes[k] }),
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
load();
