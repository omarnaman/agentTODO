// Agent Todo operator UI. Plain JS, no build step. All content is set with
// textContent: task text is written by agents and is untrusted.
"use strict";

const LABELS = { todo: "To do", in_progress: "In progress", blocked: "Blocked", done: "Done" };
const $ = (sel, root = document) => root.querySelector(sel);

// ---------------------------------------------------------------- shared

const actorBox = $("#actor");
actorBox.value = localStorage.getItem("agentTodoActor") || "";
actorBox.addEventListener("change", () => localStorage.setItem("agentTodoActor", actorBox.value.trim()));
const actor = () => actorBox.value.trim() || "operator";

function toast(text, isError = false) {
  const el = $("#toast");
  el.textContent = text;
  el.className = isError ? "show error" : "show";
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (el.className = ""), 3500);
}

async function api(method, path, body, headers = {}) {
  const opts = { method, headers: { "X-Actor": actor(), ...headers } };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  if (res.status === 304) return { status: 304 };
  const data = res.status === 204 ? null : await res.json().catch(() => null);
  if (!res.ok) {
    const err = new Error(data?.error?.message || `HTTP ${res.status}`);
    err.status = res.status;
    err.data = data?.error;
    throw err;
  }
  return { status: res.status, data, etag: res.headers.get("ETag") };
}

document.addEventListener("click", (ev) => {
  const btn = ev.target.closest("[data-copy]");
  if (!btn) return;
  navigator.clipboard.writeText(btn.dataset.copy).then(
    () => toast("Copied"),
    () => toast("Copy failed", true),
  );
});

// ---------------------------------------------------------------- index page

const newList = $("#new-list");
if (newList) {
  newList.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const title = new FormData(newList).get("title").trim();
    try {
      const { data } = await api("POST", "/api/lists", { title });
      location.href = "/" + data.id;
    } catch (e) {
      toast(e.message, true);
    }
  });
  $("#open-list").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const id = new FormData(ev.target).get("id").trim().toLowerCase().replace(/[\s_.]+/g, "-");
    if (id) location.href = "/" + encodeURIComponent(id);
  });
}

// Index page: keep the table of lists current from the all-lists event stream.
const indexBody = $("table.index tbody");
if (indexBody) {
  const es = new EventSource("/api/events");
  es.addEventListener("list", (msg) => {
    const l = JSON.parse(msg.data).list;
    let tr = indexBody.querySelector(`tr[data-id="${CSS.escape(l.id)}"]`);
    if (l.archived) return tr?.remove();
    if (!tr) {
      tr = document.createElement("tr");
      tr.dataset.id = l.id;
      tr.innerHTML = '<td><a></a></td><td><code></code></td><td class="prog"></td><td><time></time></td>';
      tr.querySelector("a").href = "/" + l.id;
      tr.querySelector("code").textContent = l.id;
    }
    indexBody.prepend(tr);
    tr.querySelector("a").textContent = l.title;
    const c = l.counts;
    const prog = tr.querySelector("td:nth-child(3)");
    const bar = document.createElement("span");
    bar.className = "bar";
    const fill = document.createElement("span");
    fill.className = "fill";
    fill.style.width = (c.total ? Math.round((100 * c.done) / c.total) : 0) + "%";
    bar.append(fill);
    prog.replaceChildren(bar, document.createTextNode(` ${c.done}/${c.total}`));
    if (c.blocked) {
      const pill = document.createElement("span");
      pill.className = "pill blocked";
      pill.textContent = `${c.blocked} blocked`;
      prog.append(" ", pill);
    }
    const time = tr.querySelector("time");
    time.dateTime = l.updated_at;
    time.textContent = l.updated_at.slice(0, 16).replace("T", " ");
  });
  es.addEventListener("list_deleted", (msg) => {
    const id = JSON.parse(msg.data).list_id;
    indexBody.querySelector(`tr[data-id="${CSS.escape(id)}"]`)?.remove();
  });
}

// ---------------------------------------------------------------- list page

const initial = $("#initial-data");
if (initial) listPage(JSON.parse(initial.textContent));

function listPage(data) {
  const listId = data.id;
  const base = `/api/lists/${listId}`;
  const rows = $("#rows");
  let pendingRender = false;
  
  const filters = { status: $("#f-status"), owner: $("#f-owner"), area: $("#f-area") };
  Object.values(filters).forEach((el) => el.addEventListener("input", render));

  function visible(t) {
    const s = filters.status.value;
    if (s === "open" ? t.status === "done" : s && t.status !== s) return false;
    const o = filters.owner.value.trim().toLowerCase();
    const a = filters.area.value.trim().toLowerCase();
    if (o && !t.owner.toLowerCase().includes(o)) return false;
    if (a && !t.area.toLowerCase().includes(a)) return false;
    return true;
  }

  // Only text being typed holds back a redraw; a focused dropdown or button does not.
  function isEditing() {
    const el = document.activeElement;
    return (rows.contains(el) && el.isContentEditable) || el?.id === "title" || el?.id === "description";
  }

  function setData(next) {
    data = next;
    if (isEditing()) pendingRender = true;
    else render();
  }

  function render() {
    pendingRender = false;
    const c = data.counts;
    $("#progress").textContent =
      `${c.done}/${c.total} done · ${c.in_progress} in progress · ${c.blocked} blocked · ${c.todo} to do · v${data.version}`;
    if (document.activeElement?.id !== "title") $("#title").textContent = data.title;
    if (document.activeElement?.id !== "description") $("#description").textContent = data.description;
    document.title = `${data.title} · Agent Todo`;
    rows.replaceChildren(...data.tasks.filter(visible).map(rowFor));
  }

  function editable(task, field, multiline) {
    const div = document.createElement("div");
    div.className = "cell-edit";
    div.contentEditable = "plaintext-only";
    div.spellcheck = false;
    div.textContent = task[field];
    div.dataset.field = field;
    div.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        div.textContent = task[field];
        div.blur();
      } else if (ev.key === "Enter" && (!multiline || !ev.shiftKey)) {
        ev.preventDefault();
        div.blur();
      }
    });
    div.addEventListener("blur", async () => {
      const value = div.innerText.replace(/\n$/, "");
      if (value === task[field]) return flush();
      if (field === "task" && !value.trim()) {
        div.textContent = task[field];
        return toast("Task text cannot be empty", true);
      }
      await patchTask(task, { [field]: value });
    });
    return div;
  }

  function rowFor(task) {
    const tr = document.createElement("tr");
    tr.className = `st-${task.status}`;
    tr.dataset.num = task.num;

    const num = document.createElement("td");
    num.className = "num";
    num.textContent = task.num;
    num.title = `v${task.version} · updated by ${task.updated_by} at ${task.updated_at}`;

    const statusTd = document.createElement("td");
    const sel = document.createElement("select");
    sel.className = `status st-${task.status}`;
    for (const [value, label] of Object.entries(LABELS)) sel.add(new Option(label, value, false, value === task.status));
    sel.addEventListener("change", () => {
      sel.className = `status st-${sel.value}`; // colour now; the change event redraws the row
      tr.className = `st-${sel.value}`;
      patchTask(task, { status: sel.value });
    });
    statusTd.append(sel);

    const cells = [["task", false], ["owner", false], ["area", false], ["notes", true]].map(([f, ml]) => {
      const td = document.createElement("td");
      td.className = `f-${f}`;
      td.append(editable(task, f, ml));
      return td;
    });

    const actions = document.createElement("td");
    actions.className = "actions";
    const idx = data.tasks.indexOf(task);
    actions.append(
      button("↑", "Move up", idx === 0, () => moveTask(task, Math.max(0, idx - 1))),
      button("↓", "Move down", idx === data.tasks.length - 1, () => moveTask(task, idx + 1)),
      button("✕", "Delete task", false, () => deleteTask(task)),
    );
    tr.append(num, cells[0], statusTd, cells[1], cells[2], cells[3], actions);
    return tr;
  }

  function button(text, title, disabled, onClick) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "ghost icon";
    b.textContent = text;
    b.title = title;
    b.setAttribute("aria-label", title);
    b.disabled = disabled;
    b.addEventListener("click", onClick);
    return b;
  }

  function flush() {
    setTimeout(() => {
      if (pendingRender && !isEditing()) render();
    }, 0);
  }

  function showConflict(err) {
    const banner = $("#banner");
    const who = err.data?.current?.updated_by;
    banner.textContent = `${err.message}${who ? ` (last changed by ${who})` : ""}. The list was reloaded; re-apply your edit if still needed.`;
    banner.hidden = false;
    setTimeout(() => (banner.hidden = true), 8000);
  }

  async function mutate(fn) {
    try {
      await fn();
    } catch (e) {
      if (e.status === 409 || e.status === 412) showConflict(e);
      else toast(e.message, true);
      return refresh({ always: true }); // undo the rejected edit on screen
    }
    await refresh();
  }

  const patchTask = (task, changes) =>
    mutate(() => api("PATCH", `${base}/tasks/${task.num}`, { ...changes, expected_version: task.version }));
  const moveTask = (task, position) => mutate(() => api("POST", `${base}/tasks/${task.num}/move`, { position }));
  const deleteTask = (task) => {
    if (!confirm(`Delete task #${task.num}: "${task.task}"?`)) return;
    return mutate(() => api("DELETE", `${base}/tasks/${task.num}`));
  };

  $("#add-task").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const form = ev.target;
    const fd = new FormData(form);
    const task = { task: fd.get("task").trim(), owner: fd.get("owner").trim(), area: fd.get("area").trim() };
    if (!task.task) return;
    mutate(async () => {
      await api("POST", `${base}/tasks`, { tasks: [task] });
      form.task.value = "";
      form.task.focus();
    });
  });

  for (const field of ["title", "description"]) {
    const el = $("#" + field);
    el.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" && (field === "title" || !ev.shiftKey)) {
        ev.preventDefault();
        el.blur();
      }
    });
    el.addEventListener("blur", () => {
      const value = el.innerText.trim();
      if (value === data[field] || (field === "title" && !value)) return flush();
      mutate(() => api("PATCH", base, { [field]: value }));
    });
  }

  // ---- live updates: one EventSource; every change arrives as a delta, no refetch.
  let stream = null;
  let live = false;

  function connect() {
    // The browser resends Last-Event-ID on its own reconnects. A new connection starts
    // from the version we hold, so the server sends only what we missed.
    stream = new EventSource(`${base}/events?since=${data.version}`);
    stream.onopen = () => setLive(true);
    stream.onerror = () => setLive(false);
    stream.addEventListener("snapshot", (msg) => setData(JSON.parse(msg.data).list));
    stream.addEventListener("change", (msg) => applyChange(JSON.parse(msg.data)));
    stream.addEventListener("list_deleted", () => {
      stream.close();
      setLive(false);
      toast("This list was deleted", true);
    });
  }

  function setLive(on) {
    live = on;
    $("#live").textContent = on ? "● live" : "○ reconnecting";
    $("#live").className = on ? "live on" : "live";
  }

  function applyChange(ev) {
    if (ev.version <= data.version) return;
    if (ev.from_version > data.version) {
      // A gap we cannot fill from this event: reconnect from our version for a catch-up delta.
      stream.close();
      return connect();
    }
    const byNum = new Map(data.tasks.map((t) => [t.num, t]));
    for (const t of ev.tasks) byNum.set(t.num, t);
    for (const n of ev.deleted) byNum.delete(n);
    if (ev.order.some((n) => !byNum.has(n))) {
      stream.close();
      data = { ...data, version: 0 };
      return connect(); // inconsistent: start over with a snapshot (since=0 is behind)
    }
    const tasks = ev.order.map((n, i) => ({ ...byNum.get(n), position: i }));
    setData({ ...data, ...ev.list, tasks });
    if ($("#activity-panel").open) prependActivity(ev.activity);
  }

  // Our own writes come back through the stream. Only if it is down do we read back.
  async function refresh({ always = false } = {}) {
    if (live && !always) return;
    try {
      setData((await api("GET", base)).data);
    } catch (e) {
      if (e.status === 404) toast("This list no longer exists", true);
    }
  }

  function activityItem(a) {
    const li = document.createElement("li");
    const what = a.task_num ? `${a.action} #${a.task_num}` : a.action;
    const fields = Object.entries(a.changes || {})
      .map(([k, v]) => (Array.isArray(v) ? `${k}: ${short(v[0])} → ${short(v[1])}` : `${k}: ${short(v)}`))
      .join("; ");
    li.textContent = `${a.at.slice(0, 16).replace("T", " ")} · ${a.actor} · ${what}${fields ? " · " + fields : ""}`;
    return li;
  }

  async function loadActivity() {
    const res = await api("GET", `${base}/activity?limit=40`);
    $("#activity").replaceChildren(...res.data.map(activityItem));
  }

  function prependActivity(items) {
    const list = $("#activity");
    for (const a of items) list.prepend(activityItem(a));
    while (list.children.length > 100) list.lastChild.remove();
  }
  const short = (v) => {
    const s = typeof v === "string" ? v : JSON.stringify(v);
    return s.length > 60 ? s.slice(0, 57) + "…" : s;
  };

  $("#activity-panel").addEventListener("toggle", (ev) => ev.target.open && loadActivity());
  document.addEventListener("focusout", flush);
  render();
  connect();
}
