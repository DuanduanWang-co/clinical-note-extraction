// Review pages. All note text is inserted as text, never as HTML.
const CATEGORIES = ["diagnosis", "medication", "allergy", "abnormal_finding"];
const STATUSES = ["present", "suspected", "negated", "history", "family"];
const PAGE = 20;
const STATES = {
  pending: ["To review", "warn"], auto: ["Passed check", ""], confirmed: ["Confirmed", "good"],
  edited: ["Edited", "good"], added: ["Added", "good"], removed: ["Removed", ""], dropped: ["Dropped by model", ""],
};
const ACTIONS = {
  confirm: "confirmed", edit: "edited", remove: "removed", reset: "undid the decision on", add: "added",
  complete: "completed the review",
};

const main = document.getElementById("main");
const message = document.getElementById("message");
let user = null;
let timer = null;
let live = false; // whether the page shows work in progress and should refresh itself
let visit = 0; // increases on every navigation, so late replies for an old page are ignored
let filter = { unreviewed: true, offset: 0 };

// ---------- Helpers ----------

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key in node) node[key] = value;
    else node.setAttribute(key, value);
  }
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

const words = (value) => value.replaceAll("_", " ");
const time = (value) => new Date(value).toLocaleString("en", { dateStyle: "medium", timeStyle: "short" });

function say(text = "") {
  message.textContent = text;
  message.hidden = !text;
}

async function api(path, body) {
  const options = { headers: { Authorization: `Bearer ${sessionStorage.getItem("key") ?? ""}` } };
  if (body !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(`/v1${path}`, options);
  } catch {
    throw new Error("Cannot reach the service. Check that it is running.");
  }
  if (response.ok) return response.json();
  if (response.status === 401) {
    signOut();
    throw new Error("The access key is missing or no longer valid.");
  }
  const { detail } = await response.json().catch(() => ({}));
  throw new Error(Array.isArray(detail)
    ? detail.map((d) => `${d.loc.at(-1)}: ${d.msg}`).join("; ")
    : detail ?? `The request failed (${response.status}).`);
}

// ---------- Sign in ----------

function signOut() {
  sessionStorage.removeItem("key");
  user = null;
  showLogin();
}

function showLogin() {
  visit += 1;
  clearInterval(timer);
  document.getElementById("top").hidden = true;
  const key = el("input", { type: "password", required: true, autocomplete: "off", name: "key" });
  const submit = async (event) => {
    event.preventDefault();
    say();
    try {
      // Header values must be plain ASCII, so anything else cannot be a key
      if (!/^[\x21-\x7e]+$/.test(key.value.trim())) throw new Error("That is not an access key.");
      sessionStorage.setItem("key", key.value.trim());
      await start();
    } catch (error) {
      say(error.message);
    }
  };
  main.replaceChildren(el("form", { className: "login", onsubmit: submit },
    el("h1", {}, "Sign in"),
    el("p", {}, "Use the access key created with manage.py. It is forgotten when you close this tab."),
    el("label", {}, "Access key", key),
    el("button", { className: "primary" }, "Sign in")));
  key.focus();
}

async function start() {
  user = await api("/me");
  document.getElementById("who").textContent = `${user.name} (${user.role})`;
  document.getElementById("top").hidden = false;
  await route();
}

// ---------- List ----------

async function showList() {
  const current = visit;
  const query = new URLSearchParams({ limit: PAGE, offset: filter.offset, unreviewed: filter.unreviewed });
  const { total, extractions } = await api(`/extractions?${query}`);
  if (current !== visit) return;
  live = extractions.some((e) => ["queued", "running"].includes(e.status));

  const tab = (label, unreviewed) => el("button", {
    "aria-pressed": String(filter.unreviewed === unreviewed),
    onclick: () => { filter = { unreviewed, offset: 0 }; route(); },
  }, label);
  const page = (label, offset, enabled) => el("button", {
    disabled: !enabled, onclick: () => { filter.offset = offset; route(); },
  }, label);
  const rows = extractions.map((e) => el("tr", {},
    el("td", {}, el("a", { href: `#/note/${e.id}` }, e.excerpt.trim() + (e.excerpt.length >= 160 ? "…" : ""))),
    el("td", {}, progress(e)),
    el("td", { className: "nowrap" }, e.status === "succeeded" ? String(e.items) : "–"),
    el("td", {}, e.submitted_by ?? "–"),
    el("td", { className: "nowrap" }, time(e.created_at))));

  main.replaceChildren(
    el("div", { className: "bar" },
      el("h1", {}, "Notes"), tab("To review", true), tab("All", false), el("span", { className: "grow" }),
      total > PAGE ? el("span", { className: "soft" },
        `${filter.offset + 1}–${Math.min(filter.offset + PAGE, total)} of ${total}`) : null,
      total > PAGE ? page("Previous", Math.max(0, filter.offset - PAGE), filter.offset > 0) : null,
      total > PAGE ? page("Next", filter.offset + PAGE, filter.offset + PAGE < total) : null),
    el("div", { className: "table" }, rows.length
      ? el("table", {},
        el("thead", {}, el("tr", {}, ...["Note", "Progress", "Items", "Submitted by", "Submitted"]
          .map((title) => el("th", { scope: "col" }, title)))),
        el("tbody", {}, ...rows))
      : el("p", { className: "empty" }, filter.unreviewed ? "Nothing to review." : "No notes yet.")));
}

function progress(e) {
  const [label, tone] = {
    queued: ["Waiting", ""], running: ["Extracting", ""], failed: ["Failed", "warn"],
    succeeded: e.review_complete ? ["Reviewed", "good"]
      : e.pending ? [`${e.pending} to review`, "warn"] : ["Ready to sign off", ""],
  }[e.status];
  return el("span", { className: `tag ${tone}` }, label);
}

// ---------- One note ----------

async function showNote(id) {
  const current = visit;
  const job = await api(`/extractions/${encodeURIComponent(id)}`);
  if (current !== visit) return;
  live = ["queued", "running"].includes(job.status);
  renderNote(job, null);
}

function renderNote(job, selected) {
  const result = job.result;
  const canReview = user.role === "reviewer" && result !== null;
  const characters = Array.from(job.note); // the API counts Unicode characters, not UTF-16 units
  const note = el("div", { className: "note", tabIndex: 0, role: "region", ariaLabel: "Note" });
  const cards = new Map();

  function highlight(spans, scroll) {
    let position = 0;
    const parts = [];
    for (const [from, to] of spans) {
      if (from < position) continue; // overlapping repeats
      parts.push(characters.slice(position, from).join(""), el("mark", {}, characters.slice(from, to).join("")));
      position = to;
    }
    note.replaceChildren(...parts, characters.slice(position).join(""));
    const first = note.querySelector("mark");
    if (scroll && first) {
      note.scrollTop += first.getBoundingClientRect().top - note.getBoundingClientRect().top - note.clientHeight / 3;
    }
  }

  function select(item) {
    selected = item.id;
    for (const [id, card] of cards) {
      card.classList.toggle("selected", id === selected);
      card.querySelector(".head").setAttribute("aria-pressed", String(id === selected));
    }
    highlight(item.spans, true);
  }

  // Every action redraws the page, which would discard a form that is still open
  function formIsOpen() {
    const open = main.querySelector("form.edit");
    if (open) {
      say("Save or cancel the open form first.");
      open.scrollIntoView({ block: "center" });
    }
    return Boolean(open);
  }

  async function send(path, body, keep, fromForm = false) {
    if (!fromForm && formIsOpen()) return;
    const current = visit;
    const scroll = scrollY;
    const buttons = [...main.querySelectorAll("button")].filter((button) => !button.disabled);
    buttons.forEach((button) => { button.disabled = true; });
    say();
    try {
      const updated = await api(`/extractions/${job.id}${path}`, body);
      if (current !== visit) return;
      renderNote(updated, keep);
      scrollTo(0, scroll);
    } catch (error) {
      buttons.forEach((button) => { button.disabled = false; });
      say(error.message);
    }
  }

  function form(values, submitLabel, onsave, oncancel) {
    const choice = (name, options) => el("select", { name },
      ...options.map((option) => el("option", { value: option, selected: option === values[name] }, words(option))));
    const evidence = el("textarea", { name: "evidence", required: true, value: values.evidence });
    const useSelection = () => {
      const selection = getSelection();
      const text = selection.toString().trim();
      if (text && note.contains(selection.anchorNode) && note.contains(selection.focusNode)) {
        evidence.value = text;
        say();
      } else {
        say("Select some text in the note first.");
      }
    };
    const save = (event) => {
      event.preventDefault();
      onsave(Object.fromEntries(new FormData(event.target)));
    };
    return el("form", { className: "edit", onsubmit: save },
      el("label", {}, "Name", el("input", { name: "name", required: true, value: values.name })),
      el("label", {}, "Detail", el("input", { name: "detail", value: values.detail })),
      el("label", {}, "Category", choice("category", CATEGORIES)),
      el("label", {}, "Status", choice("status", STATUSES)),
      el("label", { className: "wide" }, "Evidence (a quote from the note)", evidence),
      el("div", { className: "bar wide" },
        el("button", { className: "primary" }, submitLabel),
        el("button", { type: "button", onclick: oncancel }, "Cancel"),
        // Keep the text selection when the button is pressed
        el("button", { type: "button", className: "quiet", onmousedown: (e) => e.preventDefault(), onclick: useSelection },
          "Use selected text as evidence")));
  }

  function card(item) {
    const now = item.current;
    const [label, tone] = STATES[item.state];
    const decide = (action, content) =>
      send(`/items/${item.id}/review`, content ? { action, item: content } : { action }, item.id, Boolean(content));
    const actions = el("div", { className: "actions" });
    const node = el("div", { className: `item ${item.state}` },
      el("button", { type: "button", className: "head", "aria-pressed": "false", onclick: () => select(item) },
        el("span", { className: "name" }, now.name), el("span", {}, now.detail),
        el("span", { className: "tags" }, el("span", { className: "tag" }, words(now.category)),
          el("span", { className: "tag" }, now.status), el("span", { className: `tag ${tone}` }, label))),
      el("p", {}, `“${now.evidence}”`));
    if (item.state === "pending") node.append(el("p", { className: "why" }, reason(item)));
    if (item.state === "edited") {
      node.append(el("p", {}, `Model: ${[item.name, item.detail, words(item.category), item.status]
        .filter(Boolean).join(", ")}`));
    }
    if (item.reviewed_by && !["pending", "auto", "dropped"].includes(item.state)) {
      node.append(el("p", {}, `${label} by ${item.reviewed_by}, ${time(item.reviewed_at)}`));
    }
    if (canReview) {
      const button = (text, onclick) => actions.append(el("button", { type: "button", onclick }, text));
      const undecided = ["pending", "auto", "dropped"].includes(item.state);
      if (undecided) button(item.state === "dropped" ? "Restore" : "Confirm", () => decide("confirm"));
      if (item.state !== "removed") {
        button("Edit", () => {
          if (formIsOpen()) return;
          select(item);
          const edit = form(now, "Save", (content) => decide("edit", content), () => {
            edit.remove();
            actions.hidden = false;
          });
          actions.hidden = true;
          node.append(edit);
          edit.elements.name.focus();
        });
        if (item.state !== "dropped") button("Remove", () => decide("remove"));
      }
      if (!undecided && item.state !== "added") button("Undo", () => decide("reset"));
      node.append(actions);
    }
    cards.set(item.id, node);
    return node;
  }

  const list = el("div", { className: "items" });
  const group = (title, items) => {
    if (items.length) list.append(el("h2", {}, `${title} (${items.length})`), ...items.map(card));
  };
  if (result) {
    group("To review", result.items.filter((i) => i.state === "pending"));
    group("Other items", result.items.filter((i) => i.state !== "pending"));
    group("Dropped by the model", result.dropped);
    if (!result.items.length && !result.dropped.length) list.append(el("p", { className: "empty" }, "No items found."));
    if (canReview) list.append(addButton());
    if (result.history.length) list.append(history(result));
  } else {
    list.append(el("p", { className: "empty" }, job.status === "failed"
      ? `Extraction failed: ${job.error}` : "Extraction is still running. This page updates by itself."));
  }

  function addButton() {
    const holder = el("div", {});
    const open = el("button", { type: "button", onclick: () => {
      if (formIsOpen()) return;
      const blank = { name: "", detail: "", category: "diagnosis", status: "present", evidence: "" };
      const add = form(blank, "Add item", (content) => send("/items", content, null, true),
        () => holder.replaceChildren(open));
      holder.replaceChildren(el("div", { className: "item" }, el("strong", {}, "New item"), add));
      add.elements.name.focus();
    } }, "Add a missed item");
    holder.append(open);
    return holder;
  }

  main.replaceChildren(
    el("div", { className: "bar" },
      el("a", { href: "#/" }, "← Notes"),
      el("span", { className: "soft" }, `Submitted by ${job.submitted_by ?? "unknown"}, ${time(job.created_at)}`),
      el("span", { className: "grow" }),
      result ? progress({ ...result, status: job.status }) : null,
      canReview && !result.review_complete ? el("button", {
        className: "primary", disabled: result.pending > 0, onclick: () => send("/complete", {}, selected),
      }, "Complete review") : null),
    ...(result?.notices ?? []).map((notice) => el("p", { className: "notice" }, `${notice} Check the whole note.`)),
    el("div", { className: "split" }, note, list));

  const chosen = result && [...result.items, ...result.dropped].find((item) => item.id === selected);
  if (chosen) select(chosen);
  else highlight([], false);
}

function reason(item) {
  if (item.verdict === "not_found") return "The evidence was not found in the note.";
  if (item.verdict === "review") return "The name does not appear in the evidence word for word.";
  return "Found by the extra pass for missed items.";
}

function history(result) {
  const names = new Map([...result.items, ...result.dropped].map((item) => [item.id, item.name]));
  return el("details", {},
    el("summary", {}, `History (${result.history.length})`),
    el("ol", { className: "history" }, ...result.history.map((h) => el("li", {},
      `${time(h.created_at)}: ${h.reviewer} ${ACTIONS[h.action]}${h.item_id ? ` “${names.get(h.item_id)}”` : ""}`,
      h.action === "edit" ? ` to “${h.content.name}” (${h.content.status})` : ""))));
}

// ---------- Navigation ----------

async function route() {
  if (!user) return;
  visit += 1;
  clearInterval(timer);
  const id = location.hash.match(/^#\/note\/(.+)$/)?.[1];
  const show = () => (id ? showNote(decodeURIComponent(id)) : showList());
  say();
  try {
    await show();
  } catch (error) {
    if (user) main.replaceChildren(el("p", {}, el("a", { href: "#/" }, "← Notes")));
    say(error.message);
    return;
  }
  const current = visit;
  timer = setInterval(async () => {
    if (document.hidden || !live) return;
    try {
      if (current === visit) await show();
    } catch (error) {
      say(error.message);
    }
  }, 5000);
}

document.getElementById("logout").addEventListener("click", () => { say(); signOut(); });
addEventListener("hashchange", route);
if (sessionStorage.getItem("key")) start().catch((error) => { if (!user) showLogin(); say(error.message); });
else showLogin();
