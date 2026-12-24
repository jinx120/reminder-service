import json
from datetime import timedelta

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from sqlmodel import select

from app import todos
from app.mcp_server import build_mcp
from app.models import Notification, Todo
from app.scheduler import tick
from app.timeutil import utcnow


@pytest.fixture
def mcp(db, settings):
    return build_mcp(db, settings)


async def call(mcp, name, **args) -> dict:
    result = await mcp.call_tool(name, args)
    return json.loads(result.content[0].text)


def test_api_add_needs_only_text(client):
    response = client.post("/api/todos", json={"title": "  fix the gate  "})
    assert response.status_code == 201
    body = response.json()
    assert body["title"] == "fix the gate"
    assert body["note"] is None
    assert body["done"] is False
    assert "due_at" not in body


@pytest.mark.parametrize("title", ["", "   ", "x" * 201])
def test_api_rejects_bad_text(client, title):
    assert client.post("/api/todos", json={"title": title}).status_code == 422


def test_api_edit_tick_untick_and_delete(client):
    todo_id = client.post("/api/todos", json={"title": "a", "note": "n"}).json()["id"]
    url = f"/api/todos/{todo_id}"

    edited = client.patch(url, json={"title": "b", "note": ""}).json()
    assert (edited["title"], edited["note"]) == ("b", None)

    assert client.patch(url, json={"done": True}).json()["done"] is True
    assert client.get("/api/todos").json() == []
    assert len(client.get("/api/todos?include_done=true").json()) == 1
    assert client.patch(url, json={"done": False}).json()["done"] is False

    assert client.delete(url).status_code == 204
    assert client.delete(url).status_code == 404


def test_api_rejects_nulling_required_fields(client):
    todo_id = client.post("/api/todos", json={"title": "a"}).json()["id"]
    for body in ({"title": None}, {"done": None}):
        assert client.patch(f"/api/todos/{todo_id}", json=body).status_code == 422


def test_todos_stay_out_of_the_reminder_list(client):
    client.post("/api/todos", json={"title": "a"})
    assert client.get("/api/reminders").json() == []


def test_ticking_twice_keeps_the_first_completion_time(session):
    todo = todos.create_todo(session, title="a")
    first = todos.update_todo(session, todo.id, {"done": True}).completed_at
    again = todos.update_todo(
        session, todo.id, {"done": True}, now=utcnow() + timedelta(days=1)
    )
    assert again.completed_at == first


async def test_the_scheduler_never_touches_todos(db, settings):
    with db.session() as session:
        todos.create_todo(session, title="a")
    sent = []

    async def sender(item):
        sent.append(item)

    await tick(db, sender, settings=settings, now_fn=lambda: utcnow() + timedelta(days=400))

    assert sent == []
    with db.session() as session:
        assert session.exec(select(Notification)).all() == []
        assert session.exec(select(Todo)).one().completed_at is None


async def test_mcp_round_trip(mcp):
    added = (await call(mcp, "add_todo", title="paint the shed"))["todo"]
    todo_id = added["id"]
    assert (await call(mcp, "update_todo", todo_id=todo_id, note="green"))["todo"]["note"] == "green"
    assert [t["title"] for t in (await call(mcp, "list_todos"))["todos"]] == ["paint the shed"]
    assert (await call(mcp, "complete_todo", todo_id=todo_id))["todo"]["done"] is True
    assert (await call(mcp, "list_todos"))["todos"] == []
    assert len((await call(mcp, "list_todos", include_done=True))["todos"]) == 1
    assert (await call(mcp, "delete_todo", todo_id=todo_id))["deleted"] == todo_id
    with pytest.raises(ToolError, match="not found"):
        await call(mcp, "complete_todo", todo_id=todo_id)


async def test_open_todos_show_up_without_being_asked_for(mcp):
    await call(mcp, "add_todo", title="open one")
    done = (await call(mcp, "add_todo", title="finished one"))["todo"]
    await call(mcp, "complete_todo", todo_id=done["id"])

    for tool in ("whats_due", "list_reminders"):
        body = await call(mcp, tool)
        assert [t["title"] for t in body["open_todos"]] == ["open one"]
    assert "open_todos" not in await call(mcp, "list_reminders", status="acked")
    assert (await call(mcp, "whats_due"))["overdue"] == []
