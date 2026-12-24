// The undated to-do list. Uses $, send, toast, reportFailure, span,
// actionButton, UNDO_MS and POLL_MS from app.js.
const TODO_API = "/api/todos";

let todoItems = [];
let editingTodo = null;
const pendingTodoDeletes = new Map();   // id -> timeout handle

async function loadTodos() {
  let response;
  try {
    response = await fetch(`${TODO_API}?include_done=true`);
  } catch {
    return;                             // offline blip; the next poll retries
  }
  if (!response.ok) {
    toast("Could not load the to-do list.", { error: true });
    return;
  }
  todoItems = await response.json();
  renderTodos();
}

function renderTodos() {
  const visible = todoItems.filter((todo) => !pendingTodoDeletes.has(todo.id));
  const done = visible.filter((todo) => todo.done);
  $("todo-open").replaceChildren(...visible.filter((todo) => !todo.done).map(buildTodo));
  $("todo-done").querySelector("div").replaceChildren(...done.map(buildTodo));
  $("todo-done").hidden = done.length === 0;
}

function buildTodo(todo) {
  const card = document.createElement("div");
  card.className = todo.done ? "card todo done" : "card todo";

  const tick = document.createElement("input");
  tick.type = "checkbox";
  tick.checked = todo.done;
  tick.setAttribute("aria-label", `Done: ${todo.title}`);
  tick.addEventListener("change", () => setTodoDone(todo, tick.checked));

  const body = document.createElement("div");
  body.className = "body";
  body.append(span(todo.title, "title"));
  if (todo.note) body.append(span(todo.note, "note"));

  card.append(tick, body, actionButton("Edit", "ghost", () => openTodo(todo)));
  return card;
}

async function addTodo(event) {
  event.preventDefault();
  const title = $("todo-text").value.trim();
  const button = event.target.querySelector(".primary");
  if (!title || button.disabled) return;
  button.disabled = true;               // guard against a double tap
  const response = await send(TODO_API, "POST", { title });
  button.disabled = false;
  if (!response.ok) return reportFailure(response, "Could not add that.");
  $("todo-text").value = "";
  loadTodos();
}

async function setTodoDone(todo, done) {
  const response = await send(`${TODO_API}/${todo.id}`, "PATCH", { done });
  if (!response.ok) await reportFailure(response, "Could not update that.");
  loadTodos();
}

function openTodo(todo) {
  editingTodo = todo;
  $("t-title").value = todo.title;
  $("t-note").value = todo.note || "";
  $("todo-dialog").showModal();
}

async function saveTodo(event) {
  event.preventDefault();
  const response = await send(`${TODO_API}/${editingTodo.id}`, "PATCH", {
    title: $("t-title").value,
    note: $("t-note").value,
  });
  if (!response.ok) return reportFailure(response, "Could not save that.");
  $("todo-dialog").close();
  toast("Saved.");
  loadTodos();
}

/** Deferred delete, as for reminders: the card goes now, the request later. */
function removeTodo(todo) {
  pendingTodoDeletes.set(todo.id, setTimeout(() => commitTodoDelete(todo.id), UNDO_MS));
  renderTodos();
  toast(`Deleted “${todo.title}”.`, {
    actionLabel: "Undo",
    onAction: () => {
      clearTimeout(pendingTodoDeletes.get(todo.id));
      pendingTodoDeletes.delete(todo.id);
      renderTodos();
    },
  });
}

async function commitTodoDelete(id, keepalive = false) {
  const response = await fetch(`${TODO_API}/${id}`, { method: "DELETE", keepalive });
  if (keepalive) return;
  if (!response.ok) toast("Delete failed.", { error: true });
  await loadTodos();
  pendingTodoDeletes.delete(id);
  renderTodos();
}

window.addEventListener("pagehide", () => {
  for (const [id, handle] of pendingTodoDeletes) {
    clearTimeout(handle);
    commitTodoDelete(id, true);
  }
});

$("todo-form").addEventListener("submit", addTodo);
$("todo-edit-form").addEventListener("submit", saveTodo);
$("todo-cancel").addEventListener("click", () => $("todo-dialog").close());
$("todo-delete").addEventListener("click", () => {
  $("todo-dialog").close();
  removeTodo(editingTodo);
});
loadTodos();
setInterval(loadTodos, POLL_MS);
