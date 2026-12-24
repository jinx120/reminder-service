"""The undated to-do list.

Kept apart from app/service.py on purpose: nothing here has a time, so none of
the reminder machinery (scheduling, retries, snoozing, recurrence) applies.
"""

from datetime import datetime

from sqlmodel import Session, select

from app.errors import InvalidField, TodoNotFound
from app.models import Todo
from app.timeutil import utcnow

TITLE_MAX = 200
NOTE_MAX = 2000


def _clean_title(title: str | None) -> str:
    title = (title or "").strip()
    if not title:
        raise InvalidField("A to-do needs some text")
    if len(title) > TITLE_MAX:
        raise InvalidField(
            f"Keep the to-do text under {TITLE_MAX} characters; put the rest in the note"
        )
    return title


def _clean_note(note: str | None) -> str | None:
    note = (note or "").strip()
    if len(note) > NOTE_MAX:
        raise InvalidField(f"Keep the note under {NOTE_MAX} characters")
    return note or None


def create_todo(session: Session, *, title: str, note: str | None = None) -> Todo:
    todo = Todo(title=_clean_title(title), note=_clean_note(note))
    session.add(todo)
    session.commit()
    session.refresh(todo)
    return todo


def list_todos(session: Session, *, include_done: bool = False) -> list[Todo]:
    """Open items oldest first; finished ones, if asked for, follow newest first."""
    open_items = list(session.exec(
        select(Todo).where(Todo.completed_at.is_(None)).order_by(Todo.created_at, Todo.id)
    ).all())
    if not include_done:
        return open_items
    done = session.exec(
        select(Todo)
        .where(Todo.completed_at.is_not(None))
        .order_by(Todo.completed_at.desc(), Todo.id.desc())
    ).all()
    return open_items + list(done)


def get_todo(session: Session, todo_id: int) -> Todo:
    todo = session.get(Todo, todo_id)
    if todo is None:
        raise TodoNotFound(f"To-do {todo_id} not found")
    return todo


def update_todo(
    session: Session, todo_id: int, changes: dict, *, now: datetime | None = None
) -> Todo:
    """Partial update of `title`, `note` and `done`. An empty note clears it."""
    unknown = set(changes) - {"title", "note", "done"}
    if unknown:
        raise InvalidField(f"Not an editable field: {', '.join(sorted(unknown))}")

    todo = get_todo(session, todo_id)
    if "title" in changes:
        todo.title = _clean_title(changes["title"])
    if "note" in changes:
        todo.note = _clean_note(changes["note"])
    if "done" in changes:
        if changes["done"] is None:
            raise InvalidField("Cannot be cleared: done")
        # Ticking twice keeps the first completion time.
        todo.completed_at = (todo.completed_at or now or utcnow()) if changes["done"] else None

    session.add(todo)
    session.commit()
    session.refresh(todo)
    return todo


def delete_todo(session: Session, todo_id: int) -> None:
    session.delete(get_todo(session, todo_id))
    session.commit()
