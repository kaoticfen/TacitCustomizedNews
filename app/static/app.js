"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

let toastTimer;
function toast(message, bad = false) {
  const box = $("#toast");
  box.textContent = message;
  box.classList.toggle("bad", bad);
  box.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { box.hidden = true; }, bad ? 9000 : 4000);
}

async function api(method, path, body) {
  const response = await fetch(path, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await response.json().catch(() => ({}));
  if (response.status === 401) { location.href = "/login"; }
  if (!response.ok) { throw new Error(data.detail || `Something went wrong (${response.status}).`); }
  return data;
}

/** Run an action with its button disabled, showing any error. */
async function busy(button, work) {
  button.disabled = true;
  try { await work(); } catch (error) { toast(error.message, true); } finally { button.disabled = false; }
}

/** Follow background work, then reload to show the result. */
async function follow() {
  const box = $("#activity");
  for (;;) {
    const { activity } = await api("GET", "/api/status");
    if (!activity) { break; }
    if (box) { box.textContent = `${activity}…`; box.hidden = false; } else { toast(`${activity}…`); }
    await new Promise((done) => setTimeout(done, 1000));
  }
}

$("#theme")?.addEventListener("change", async (event) => {
  const theme = event.target.value;
  document.documentElement.dataset.theme = theme;
  const field = $("#settings [name=theme]");
  if (field) { field.value = theme; }
  try { await api("PUT", "/api/theme", { theme }); } catch (error) { toast(error.message, true); }
});

$("#build")?.addEventListener("click", (event) => busy(event.target, async () => {
  await api("POST", "/api/build");
  await follow();
  location.reload();
}));

$$("[data-print]").forEach((button) => button.addEventListener("click", () => busy(button, async () => {
  const day = button.dataset.print;
  await api("POST", `/api/reports/${day}/print`);
  await follow();
  if ($("#activity")) { location.reload(); } else { location.href = `/reports/${day}`; }
})));

if ($("#activity") && !$("#activity").hidden) {
  follow().then(() => location.reload()).catch((error) => toast(error.message, true));
}

/* ---- settings ---- */

const form = $("#settings");
if (form) {
  let dirty = false;
  const setDirty = (value) => { dirty = value; $("#dirty").hidden = !value; };
  const list = (text) => text.split(/[,\n]/).map((part) => part.trim()).filter(Boolean);
  const value = (input) => input.type === "checkbox" ? input.checked
    : input.type === "number" ? Number(input.value) : input.value;
  const item = (row) => Object.fromEntries($$("[data-k]", row).map((input) =>
    [input.dataset.k, input.dataset.k === "keywords" ? list(input.value) : value(input)]));

  form.addEventListener("input", () => setDirty(true));
  form.addEventListener("change", () => {
    $("#character").src = `/static/characters/${$("[name=character]", form).value}.svg`;
    $("#character").hidden = !$("[name=character_enabled]", form).checked;
  });
  form.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button) { return; }
    if (button.dataset.add) {
      const row = $(`#new-${button.dataset.add}`).content.firstElementChild.cloneNode(true);
      $(`#${button.dataset.add}s`).append(row);
      $("input", row).focus();
      setDirty(true);
    } else if ("remove" in button.dataset) {
      button.closest(".item").remove();
      setDirty(true);
    } else if ("testFeed" in button.dataset) {
      busy(button, async () => {
        const result = await api("POST", "/api/test-feed", item(button.closest(".item")));
        toast(`Works: ${result.count} usable stories.\nFirst: ${result.sample}`);
      });
    }
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const data = Object.fromEntries($$("[name]", form).map((input) => [input.name, value(input)]));
    data.skip_phrases = list(data.skip_phrases);
    data.schedule_days = $$("[data-day]", form).filter((d) => d.checked).map((d) => Number(d.dataset.day));
    data.feeds = $$("#feeds .item").map(item);
    data.topics = $$("#topics .item").map(item);
    busy(event.submitter || $(".save button"), async () => {
      await api("PUT", "/api/settings", data);
      setDirty(false);
      toast("Settings saved.");
    });
  });
  addEventListener("beforeunload", (event) => { if (dirty) { event.preventDefault(); } });
}

/* ---- trends ---- */

$$("#range select").forEach((select) => select.addEventListener("change", () => select.form.requestSubmit()));

/* Each chart is one tab stop; the arrow keys move between its bars. */
const tip = $("#tip");
if (tip) {
  const show = (mark) => {
    tip.textContent = mark.getAttribute("aria-label");
    tip.hidden = false;
    const at = mark.getBoundingClientRect(), box = tip.getBoundingClientRect();
    const left = at.left + at.width / 2 - box.width / 2;
    tip.style.left = `${Math.max(8, Math.min(left, document.documentElement.clientWidth - box.width - 8))}px`;
    tip.style.top = `${Math.max(8, at.top - box.height - 6)}px`;
  };
  const hide = () => { tip.hidden = true; };
  $$("[data-chart]").forEach((chart) => {
    const marks = $$(".hit", chart);
    marks.forEach((mark, index) => {
      mark.setAttribute("tabindex", index ? "-1" : "0");
      mark.addEventListener("pointerenter", () => show(mark));
      mark.addEventListener("focus", () => show(mark));
      mark.addEventListener("pointerleave", hide);
      mark.addEventListener("blur", hide);
      mark.addEventListener("keydown", (event) => {
        const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
        const next = marks[index + step];
        if (event.key === "Escape") { hide(); }
        if (!step || !next) { return; }
        event.preventDefault();
        mark.setAttribute("tabindex", "-1");
        next.setAttribute("tabindex", "0");
        next.focus();
      });
    });
  });
  addEventListener("scroll", hide, true);
}

/* ---- printers ---- */

$("#add-printer")?.addEventListener("submit", (event) => {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(event.target));
  data.port = data.port ? Number(data.port) : null;
  busy(event.submitter, async () => {
    toast("Contacting the printer…");
    await api("POST", "/api/printers", data);
    location.reload();
  });
});
$("#add-printer [name=driver]")?.addEventListener("change", (event) => {
  $("#add-printer [name=protocol]").value = event.target.value === "everywhere" ? "ipp" : "socket";
});
$$("[data-printer]").forEach((button) => button.addEventListener("click", () => {
  const { printer, do: action } = button.dataset;
  if (action === "remove" && !confirm(`Remove ${printer}?`)) { return; }
  busy(button, async () => {
    const path = `/api/printers/${encodeURIComponent(printer)}`;
    if (action === "test") { toast((await api("POST", `${path}/test`)).message); return; }
    await api(action === "remove" ? "DELETE" : "POST", action === "remove" ? path : `${path}/default`);
    location.reload();
  });
}));
