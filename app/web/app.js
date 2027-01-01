// Review pages. All note text is inserted as text, never as HTML.
const CATEGORIES = {
  diagnosis: "Diagnoses", medication: "Medications", allergy: "Allergies", abnormal_finding: "Abnormal findings",
};
// In display order
const STATUSES = {
  present: "Present", suspected: "Suspected", history: "Past", family: "Family history", negated: "Absent",
};
const PAGE = 20;
const STATES = {
  pending: ["Check this", "warn"], auto: ["", ""], confirmed: ["Confirmed", "good"],
  edited: ["Edited", "good"], added: ["Added", "good"], removed: ["Removed", ""], dropped: ["Dropped by model", ""],
};
const ACTIONS = {
  confirm: "confirmed", edit: "edited", remove: "removed", reset: "undid the decision on", add: "added",
  complete: "completed the review", code: "set the code of",
};

const main = document.getElementById("main");
const message = document.getElementById("message");
let user = null;
let timer = null;
let models = [];
let live = false; // whether the page shows work in progress and should refresh itself
let visit = 0; // increases on every navigation, so late replies for an old page are ignored
let filter = { unreviewed: false, offset: 0 };
let only = null; // the one category shown on a note, or null for all
let askAll = null; // question box of the list; kept, with its answer, until signing out
let showQuote = null; // shades a quote in the open note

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

const byStatus = (a, b) => Object.keys(STATUSES).indexOf(a.status) - Object.keys(STATUSES).indexOf(b.status);
const time = (value) => new Date(value).toLocaleString("en", { dateStyle: "medium", timeStyle: "short" });

function say(text = "") {
  message.textContent = text;
  message.hidden = !text;
}

async function api(path, body) {
  const options = { headers: { Authorization: `Bearer ${sessionStorage.getItem("key") ?? ""}` } };
  if (path.endsWith("/questions")) Object.assign(options.headers, modelHeaders()); // the only calls that use a model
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
  sessionStorage.clear();
  settings.close();
  user = null;
  askAll = null;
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
  [user, models] = await Promise.all([api("/me"), api("/models")]);
  showModel();
  document.getElementById("who").textContent = `${user.name} (${user.role})`;
  document.getElementById("top").hidden = false;
  await route();
}

// ---------- Model settings ----------

const settings = document.getElementById("settings");
const keyName = (model) => `model-key-${model.id}`;
const modelName = (model) => `model-name-${model.id}`;
const ownKey = (model) => sessionStorage.getItem(keyName(model)) ?? "";
const currentModel = () => models.find((m) => m.id === sessionStorage.getItem("model")) ?? models[0];
const keyMissing = (model) => model.needs_key && !model.has_shared_key && !ownKey(model);

function modelHeaders() {
  const model = currentModel();
  const headers = { "X-Model": model.id };
  if (ownKey(model)) {
    headers["X-Model-Key"] = ownKey(model);
    headers["X-Model-Name"] = sessionStorage.getItem(modelName(model)) ?? model.model;
  }
  return headers;
}

function showModel() {
  const model = currentModel();
  const key = ownKey(model) ? ", your key" : keyMissing(model) ? ", key needed" : "";
  document.getElementById("model").textContent = `Model: ${model.label}${key}`;
}

function openSettings() {
  let model = currentModel();
  const choice = el("select", { name: "model", onchange: () => {
    model = models.find((m) => m.id === choice.value);
    show();
  } }, ...models.map((m) => el("option", { value: m.id, selected: m.id === model.id }, m.label)));
  const key = el("input", { type: "password", name: "model-key", autocomplete: "off", maxLength: 300,
    oninput: () => { name.disabled = !key.value.trim(); } });
  const keyLabel = el("label", {}, "Your own API key", key);
  const name = el("input", { name: "model-name", autocomplete: "off", spellcheck: false, maxLength: 100 });
  const about = el("p", { className: "soft" });
  const problem = el("p", { className: "why", role: "alert" });
  const show = () => {
    keyLabel.hidden = !model.needs_key;
    key.value = ownKey(model);
    name.value = (ownKey(model) && sessionStorage.getItem(modelName(model))) || model.model;
    name.disabled = !key.value;
    problem.textContent = "";
    about.textContent = !model.needs_key ? "This model needs no key."
      : model.has_shared_key ? "A key is optional. Without it, the shared key is used."
        : "A key is required. There is no shared key for this provider.";
    if (model.needs_key) about.append(" The model name can only be changed with your own key.");
    about.append(` Notes and questions are sent to ${model.host}.`);
  };
  const save = (event) => {
    event.preventDefault();
    const value = key.value.trim();
    if (value && !/^[\x21-\x7e]+$/.test(value)) {
      problem.textContent = "That is not an API key.";
      return;
    }
    const wanted = name.value.trim() || model.model;
    if (!/^[\x21-\x7e]+$/.test(wanted)) {
      problem.textContent = "That is not a model name.";
      return;
    }
    if (model.needs_key && !model.has_shared_key && !value) {
      problem.textContent = `Enter an API key for ${model.label}.`;
      return;
    }
    if (value) sessionStorage.setItem(keyName(model), value);
    else sessionStorage.removeItem(keyName(model));
    if (value && wanted !== model.model) sessionStorage.setItem(modelName(model), wanted);
    else sessionStorage.removeItem(modelName(model));
    sessionStorage.setItem("model", model.id);
    showModel();
    say();
    settings.close();
  };
  settings.replaceChildren(el("form", { onsubmit: save },
    el("h2", { id: "settings-title" }, "Model for questions"),
    el("label", {}, "Provider", choice), keyLabel, el("label", {}, "Model name", name), about, problem,
    el("p", { className: "soft" }, "The key stays in this browser tab until you close it or sign out. It is sent with each question and never stored by the service."),
    el("div", { className: "bar" }, el("button", { className: "primary" }, "Save"),
      el("button", { type: "button", onclick: () => settings.close() }, "Cancel"))));
  show();
  settings.showModal();
}

settings.addEventListener("close", () => settings.replaceChildren()); // do not leave the key in the page

// ---------- Questions ----------

function questionBox(title, hint, path, render) {
  const input = el("input", { name: "question", required: true, maxLength: 500, placeholder: hint, ariaLabel: title,
    autocomplete: "off" });
  const button = el("button", { className: "primary" }, "Ask");
  const reply = el("div", { className: "reply", "aria-live": "polite" });
  const submit = async (event) => {
    event.preventDefault();
    const question = input.value.trim();
    if (!question || button.disabled) return;
    say();
    if (keyMissing(currentModel())) {
      openSettings();
      return;
    }
    button.disabled = true;
    reply.replaceChildren(el("p", { className: "soft" }, "Looking for the answer…"));
    try {
      const answer = await api(path, { question });
      reply.replaceChildren(el("p", { className: "asked" }, question), ...render(answer));
    } catch (error) {
      reply.replaceChildren();
      say(error.message);
    } finally {
      button.disabled = false;
    }
  };
  return el("section", { className: "ask" }, el("h2", {}, title),
    el("form", { onsubmit: submit }, input, button), reply);
}

function noteAnswer(a) {
  if (a.outcome === "not_in_note") return [el("p", {}, "The note does not answer this question.")];
  if (a.outcome === "untraceable") {
    return [el("p", { className: "why" },
      "The model gave an answer, but its quotes are not in the note, so the answer is not shown.")];
  }
  return [
    el("p", { className: "answer" }, a.answer),
    el("p", { className: "soft" }, "Check it against the note. Select a quote to find it:"),
    ...a.quotes.map((quote) => el("button", {
      type: "button", className: "quote", onclick: () => showQuote?.(quote.spans),
    }, quote.text)),
  ];
}

const chip = (item) => el("span", { className: `chip ${item.category}` }, item.name,
  item.status === "present" ? "" : el("small", {}, ` ${STATUSES[item.status].toLowerCase()}`));

function searchAnswer(a) {
  const parts = [];
  const plural = (n) => (n === 1 ? "note" : "notes");
  if (a.kind === "unsupported") {
    parts.push(el("p", {}, "This cannot be answered from the extracted items. ", a.reason),
      el("p", { className: "soft" }, "Open a note to ask about its full text."));
    return parts;
  }
  if (a.kind === "find") {
    parts.push(el("p", { className: "answer" }, `${a.matches.length} of ${a.searched} ${plural(a.searched)}`));
  } else {
    parts.push(el("p", { className: "answer" }, `${CATEGORIES[a.count_category]} by number of notes`),
      el("p", { className: "soft" }, `Counted in ${a.matches.length} of ${a.searched} ${plural(a.searched)}. The model decides which names mean the same thing.`));
  }
  for (const c of a.conditions) {
    const looked = c.category ? `any of ${CATEGORIES[c.category].toLowerCase()}` : c.names.join(", ") || "no extracted name fits";
    parts.push(el("p", { className: "soft" }, el("strong", {}, `${c.match === "has" ? "With" : "Without"} ${c.label}: `),
      `${looked} (${c.statuses.map((s) => STATUSES[s].toLowerCase()).join(", ")})`));
  }
  parts.push(...a.notices.map((notice) => el("p", { className: "why" }, notice)));
  if (a.kind === "count") {
    const most = a.counts[0]?.notes ?? 1;
    parts.push(el("ol", { className: `counts ${a.count_category}` }, ...a.counts.slice(0, 15).map((c) => {
      const bar = el("i", {});
      bar.style.width = `${(100 * c.notes) / most}%`;
      return el("li", {}, el("span", {}, c.name,
        c.names.length > 1 ? el("small", { className: "soft" }, ` (${c.names.join(", ")})`) : ""), el("span", { className: "track" }, bar), el("b", {}, String(c.notes)));
    })));
    if (a.counts.length > 15) parts.push(el("p", { className: "soft" }, `${a.counts.length - 15} more names not shown.`));
    return parts;
  }
  parts.push(el("ul", { className: "matches" }, ...a.matches.map((match) => el("li", {},
    el("a", { href: `#/note/${match.id}` }, `${match.excerpt.trim().slice(0, 110)}…`),
    el("dl", {}, ...match.items.map((item) => el("div", {}, el("dt", {}, chip(item)), el("dd", {}, item.evidence))))))));
  parts.push(el("p", { className: "soft" }, "Based on extracted items. Notes where the model missed something are not found."));
  return parts;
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

  askAll ??= questionBox("Ask across all notes", "Which notes mention hypertension and a blood thinner?",
    "/questions", searchAnswer);
  let holder = main.querySelector(".list");
  if (!holder || !askAll.isConnected) { // on a refresh the box stays in place, so typing is not interrupted
    holder = el("div", { className: "list" });
    main.replaceChildren(askAll, holder);
  }
  holder.replaceChildren(
    el("div", { className: "bar" },
      el("h1", {}, "Extracted information"), tab("All notes", false), tab("Not signed off", true),
      el("span", { className: "grow" }),
      total > PAGE ? el("span", { className: "soft" },
        `${filter.offset + 1}–${Math.min(filter.offset + PAGE, total)} of ${total}`) : null,
      total > PAGE ? page("Previous", Math.max(0, filter.offset - PAGE), filter.offset > 0) : null,
      total > PAGE ? page("Next", filter.offset + PAGE, filter.offset + PAGE < total) : null),
    ...extractions.map(summary),
    extractions.length ? "" : el("p", { className: "empty" },
      filter.unreviewed ? "Every note is signed off." : "No notes yet."));
}

function summary(e) {
  return el("article", { className: "summary" },
    el("div", { className: "title" },
      el("a", { href: `#/note/${e.id}` }, e.excerpt.trim() + (e.excerpt.length >= 160 ? "…" : "")), progress(e)),
    e.status === "succeeded"
      ? el("dl", {}, ...Object.entries(CATEGORIES).map(([category, title]) => found(e, category, title))) : null,
    el("p", { className: "soft" }, `Submitted by ${e.submitted_by ?? "unknown"}, ${time(e.created_at)}`));
}

// What the note says the patient has, had or may have. Absent items are only counted here.
function found(e, category, title) {
  const all = e.found.filter((item) => item.category === category).sort(byStatus);
  const names = new Map();
  for (const item of all) {
    const key = item.name.toLowerCase();
    if (item.status !== "negated" && !names.has(key)) names.set(key, item);
  }
  const absent = new Set(all.filter((item) => item.status === "negated").map((item) => item.name.toLowerCase())).size;
  const shown = [...names.values()];
  const more = [shown.length > 6 ? `+${shown.length - 6} more` : "", absent ? `${absent} absent` : ""].filter(Boolean);
  return el("div", { className: category },
    el("dt", {}, title),
    el("dd", {},
      ...shown.slice(0, 6).map(chip),
      all.length ? el("span", { className: "soft" }, more.join(", ")) : el("span", { className: "soft" }, "None")));
}

function progress(e) {
  const [label, tone] = {
    queued: ["Waiting", ""], running: ["Extracting", ""], failed: ["Failed", "warn"],
    succeeded: e.review_complete ? ["Signed off", "good"]
      : e.pending ? [`${e.pending} to check`, "warn"] : ["Ready to sign off", ""],
  }[e.status];
  return el("span", { className: `tag ${tone}` }, label);
}

// ---------- One note ----------

async function showNote(id) {
  const current = visit;
  const job = await api(`/extractions/${encodeURIComponent(id)}`);
  if (current !== visit) return;
  live = ["queued", "running"].includes(job.status);
  let box = main.querySelector(".ask");
  if (box?.dataset.note !== job.id) {
    box = questionBox("Ask about this note", "Why was the medication changed?",
      `/extractions/${encodeURIComponent(id)}/questions`, noteAnswer);
    box.dataset.note = job.id;
  }
  renderNote(job, null, box);
}

function renderNote(job, selected, box) {
  const result = job.result;
  const canReview = user.role === "reviewer" && result !== null;
  const characters = Array.from(job.note); // the API counts Unicode characters, not UTF-16 units
  const note = el("div", { className: "note", tabIndex: 0, role: "region", ariaLabel: "Note" });
  let quoted = []; // places of a quote chosen in an answer
  const cards = new Map();
  const sections = new Map();
  const tabs = new Map();
  const everything = result ? [...result.items, ...result.dropped] : [];
  const isLeftOut = (item) => ["removed", "dropped"].includes(item.state);
  const kept = everything.filter((item) => !isLeftOut(item)).sort((a, b) => byStatus(a.current, b.current));
  const leftOut = everything.filter(isLeftOut);
  const pending = kept.filter((item) => item.state === "pending");

  // Colour every extracted name in the note, and shade the evidence of the selected item
  function paint() {
    const owner = new Array(characters.length).fill(null);
    const places = kept.filter((item) => !only || item.current.category === only)
      .flatMap((item) => item.mentions.map(([from, to]) => ({ item, from, to })))
      .sort((a, b) => b.to - b.from - (a.to - a.from) || (b.item.id === selected) - (a.item.id === selected));
    for (const place of places) {
      if (owner.slice(place.from, place.to).every((other) => other === null)) owner.fill(place, place.from, place.to);
    }
    const shaded = new Array(characters.length).fill(false);
    const chosen = everything.find((item) => item.id === selected);
    for (const [from, to] of chosen?.spans ?? quoted) shaded.fill(true, from, to);

    const parts = [];
    for (let from = 0, to; from < characters.length; from = to) {
      to = from + 1;
      while (to < characters.length && owner[to] === owner[from] && shaded[to] === shaded[from]) to += 1;
      const text = characters.slice(from, to).join("");
      const item = owner[from]?.item;
      if (item) {
        const { category, status } = item.current;
        parts.push(el("mark", {
          className: `${category} ${status}${shaded[from] ? " shaded" : ""}`,
          title: `${CATEGORIES[category]}: ${STATUSES[status].toLowerCase()}`, onclick: () => select(item, true),
        }, text));
      } else {
        parts.push(shaded[from] ? el("span", { className: "shaded" }, text) : text);
      }
    }
    note.replaceChildren(...parts);
  }

  function select(item, show = false) {
    if (item.id !== selected && main.querySelector(".item form.edit") && formIsOpen()) return;
    mark(item.id);
    if (show) {
      cards.get(item.id).scrollIntoView({ block: "nearest" });
      return; // the reader is already looking at the right place in the note
    }
    scrollToShaded();
  }

  function mark(id) {
    selected = id;
    for (const [key, card] of cards) {
      card.classList.toggle("selected", key === selected);
      card.querySelector(".head").setAttribute("aria-expanded", String(key === selected));
    }
    paint();
  }

  function scrollToShaded() {
    const first = note.querySelector(".shaded");
    if (first) note.scrollTop += first.getBoundingClientRect().top - note.getBoundingClientRect().top - note.clientHeight / 3;
  }

  showQuote = (spans) => {
    if (main.querySelector(".item form.edit") && formIsOpen()) return;
    quoted = spans;
    mark(null);
    scrollToShaded();
    note.scrollIntoView({ block: "nearest" });
  };

  function showOnly(category) {
    if (formIsOpen()) return;
    only = only === category ? null : category;
    for (const [key, section] of sections) section.hidden = Boolean(only) && key !== only;
    for (const [key, button] of tabs) button.setAttribute("aria-pressed", String(key === only));
    paint();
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
      renderNote(updated, keep, box);
      scrollTo(0, scroll);
    } catch (error) {
      say(error.message);
    } finally {
      buttons.forEach((button) => { button.disabled = false; });
    }
  }

  function form(values, submitLabel, onsave, oncancel) {
    const choice = (name, options) => el("select", { name }, ...Object.entries(options)
      .map(([value, label]) => el("option", { value, selected: value === values[name] }, label)));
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

  // Choose another code: starts with what the model could choose from, and searches the whole classification
  function codeForm(item, oncancel) {
    const { candidates, code } = item.coding;
    const input = el("input", { name: "query", maxLength: 500, required: true, autocomplete: "off",
      value: item.current.name, ariaLabel: "Search ICD-10-CM codes" });
    const results = el("div", { className: "codes", role: "group", ariaLabel: "Codes" });
    const show = (found, empty) => results.replaceChildren(...found.map((c) => el("button", {
      type: "button", "aria-pressed": String(c.code === code?.code), onclick: () => setCode(item, c.code, true),
    }, el("b", {}, c.code), ` ${c.title}`)), found.length ? "" : el("p", {}, empty));
    const search = async (event) => {
      event.preventDefault();
      const query = input.value.trim();
      if (!query) return;
      say();
      try {
        const found = await api("/codes/search", { query });
        if (query === input.value.trim()) show(found, "No code found. Try other words.");
      } catch (error) {
        say(error.message);
      }
    };
    show(candidates, "Search for a code by name.");
    return el("form", { className: "edit", onsubmit: search },
      el("div", { className: "search wide" }, input, el("button", { className: "primary" }, "Search")),
      el("div", { className: "wide" }, results),
      el("div", { className: "bar wide" }, el("button", { type: "button", onclick: oncancel }, "Cancel")));
  }

  const setCode = (item, code, fromForm = false) => send(`/items/${item.id}/code`, { code }, item.id, fromForm);

  function codeBlock(item) {
    const { state, code, reviewed_by: by, reviewed_at: at } = item.coding;
    const editable = canReview && user.codes && !isLeftOut(item);
    if (state === "none" && !editable) return null;
    const title = { suggested: "Suggested code, not checked", confirmed: `Code confirmed by ${by}, ${time(at)}`,
      cleared: `Code removed by ${by}, ${time(at)}`, none: "No code suggested" }[state];
    const block = el("div", { className: `code ${state}` }, el("p", {}, title),
      code ? el("p", { className: "chosen" }, el("b", {}, code.code), ` ${code.title}`,
        code.extension ? el("small", {}, " (needs a 7th character)") : null) : null);
    if (!editable) return block;
    const actions = el("div", { className: "actions" });
    const button = (text, onclick) => actions.append(el("button", { type: "button", onclick }, text));
    if (state === "suggested") button("Confirm code", () => setCode(item, code.code));
    button(code ? "Change code" : "Choose a code", () => {
      if (formIsOpen()) return;
      const edit = codeForm(item, () => {
        edit.remove();
        actions.hidden = false;
      });
      actions.hidden = true;
      block.append(edit);
      edit.elements.query.focus();
    });
    if (code) button("Remove code", () => setCode(item, null));
    block.append(actions);
    return block;
  }

  // One row; selecting it opens the evidence and the review actions
  function card(item) {
    const now = item.current;
    const [label, tone] = STATES[item.state];
    const decide = (action, content) =>
      send(`/items/${item.id}/review`, content ? { action, item: content } : { action }, item.id, Boolean(content));
    const body = el("div", { className: "body" }, el("blockquote", {}, now.evidence));
    if (item.state === "pending") body.append(el("p", { className: "why" }, reason(item)));
    if (item.state === "edited") {
      body.append(el("p", {}, `Model: ${[item.name, item.detail, CATEGORIES[item.category], STATUSES[item.status]]
        .filter(Boolean).join(", ")}`));
    }
    const decided = item.reviewed_by && !["pending", "auto", "dropped"].includes(item.state);
    if (decided) body.append(el("p", {}, `${label} by ${item.reviewed_by}, ${time(item.reviewed_at)}`));
    if (canReview) {
      const actions = el("div", { className: "actions" });
      const button = (text, onclick) => actions.append(el("button", { type: "button", onclick }, text));
      if (!decided) button(item.state === "dropped" ? "Restore" : "Confirm", () => decide("confirm"));
      if (item.state !== "removed") {
        button("Edit", () => {
          if (formIsOpen()) return;
          const edit = form(now, "Save", (content) => decide("edit", content), () => {
            edit.remove();
            actions.hidden = false;
          });
          actions.hidden = true;
          body.append(edit);
          edit.elements.name.focus();
        });
        if (item.state !== "dropped") button("Remove", () => decide("remove"));
      }
      if (decided && item.state !== "added") button("Undo", () => decide("reset"));
      body.append(actions);
    }
    const coding = item.coding ? codeBlock(item) : null;
    if (coding) body.append(coding);
    const code = isLeftOut(item) ? null : item.coding?.code;
    const node = el("li", { className: `item ${item.state} ${now.status}` },
      el("button", { type: "button", className: "head", "aria-expanded": "false", onclick: () => select(item) },
        el("span", { className: "name" }, now.name,
          code ? el("small", { className: item.coding.state }, code.code,
            item.coding.state === "suggested" ? " suggested" : "") : null), el("span", { className: "detail" }, now.detail),
        el("span", { className: "status" }, STATUSES[now.status]),
        label ? el("span", { className: `tag ${tone}` }, label) : null),
      body);
    cards.set(item.id, node);
    return node;
  }

  const list = el("div", { className: "items" });
  if (result) {
    if (pending.length) {
      list.append(el("p", { className: "notice" },
        `${pending.length} ${pending.length === 1 ? "item needs" : "items need"} a closer look. `,
        el("button", { type: "button", onclick: () => {
          if (formIsOpen()) return;
          if (only) showOnly(only);
          const next = pending[(pending.findIndex((item) => item.id === selected) + 1) % pending.length];
          select(next);
          cards.get(next.id).scrollIntoView({ block: "nearest" });
        } }, "Show next")));
    }
    for (const [category, title] of Object.entries(CATEGORIES)) {
      const items = kept.filter((item) => item.current.category === category);
      const section = el("section", { className: category, hidden: Boolean(only) && only !== category },
        el("h2", {}, title, el("span", {}, String(items.length))),
        items.length ? el("ul", {}, ...items.map(card)) : el("p", { className: "none" }, "None found in this note."));
      sections.set(category, section);
      list.append(section);
      tabs.set(category, el("button", {
        type: "button", className: category, "aria-pressed": String(only === category), onclick: () => showOnly(category),
      }, el("strong", {}, String(items.length)), ` ${title}`));
    }
    if (canReview) list.append(addButton());
    if (leftOut.length) {
      list.append(el("details", { open: leftOut.some((item) => item.id === selected) },
        el("summary", {}, `Left out (${leftOut.length})`), el("ul", {}, ...leftOut.map(card))));
    }
    if (result.history.length) list.append(history(result));
  } else {
    list.append(el("p", { className: "empty" }, job.status === "failed"
      ? `Extraction failed: ${job.error}` : "Extraction is still running. This page updates by itself."));
  }

  function addButton() {
    const holder = el("div", {});
    const open = el("button", { type: "button", onclick: () => {
      if (formIsOpen()) return;
      const blank = { name: "", detail: "", category: only ?? "diagnosis", status: "present", evidence: "" };
      const add = form(blank, "Add item", (content) => send("/items", content, null, true),
        () => holder.replaceChildren(open));
      holder.replaceChildren(el("div", { className: "new" }, el("strong", {}, "New item"), add));
      add.elements.name.focus();
    } }, "Add a missed item");
    holder.append(open);
    return holder;
  }

  main.replaceChildren(
    el("div", { className: "bar" },
      el("a", { href: "#/" }, "← All notes"),
      el("span", { className: "soft" }, `Submitted by ${job.submitted_by ?? "unknown"}, ${time(job.created_at)}`),
      el("span", { className: "grow" }),
      result ? progress({ ...result, status: job.status }) : null,
      canReview && !result.review_complete ? el("button", {
        className: "primary", disabled: result.pending > 0, onclick: () => send("/complete", {}, selected),
      }, "Sign off") : null),
    ...(result?.notices ?? []).map((notice) => el("p", { className: "notice" }, `${notice} Check the whole note.`)),
    result?.code_notice ? el("p", { className: "notice" }, result.code_notice) : "",
    result ? el("div", { className: "legend", role: "group", ariaLabel: "Show one category" }, ...tabs.values()) : "",
    result ? el("p", { className: "soft key" }, "Select a colour to show only that category. ",
      el("mark", { className: "sample negated" }, "Dashed"), " means the note says the patient does not have it.") : "",
    box,
    el("div", { className: "split" }, note, list));

  const chosen = everything.find((item) => item.id === selected);
  if (chosen) select(chosen);
  else paint();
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
      h.action === "code" ? ` to ${h.code ? `${h.code.code} ${h.code.title}` : "none"}` : "",
      h.action === "edit" ? ` to “${h.content.name}” (${STATUSES[h.content.status].toLowerCase()})` : ""))));
}

// ---------- Navigation ----------

async function route() {
  if (!user) return;
  visit += 1;
  only = null;
  clearInterval(timer);
  const id = location.hash.match(/^#\/note\/(.+)$/)?.[1];
  const show = () => (id ? showNote(decodeURIComponent(id)) : showList());
  say();
  try {
    await show();
  } catch (error) {
    if (user) main.replaceChildren(el("p", {}, el("a", { href: "#/" }, "← All notes")));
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

document.getElementById("model").addEventListener("click", openSettings);
document.getElementById("logout").addEventListener("click", () => { say(); signOut(); });
addEventListener("hashchange", route);
if (sessionStorage.getItem("key")) start().catch((error) => { if (!user) showLogin(); say(error.message); });
else showLogin();
