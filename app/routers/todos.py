from fastapi import APIRouter, Depends, Response
from sqlmodel import Session

from app import todos
from app.routers.reminders import get_session
from app.schemas import TodoCreate, TodoRead, TodoUpdate, to_todo_read

router = APIRouter(prefix="/api/todos", tags=["todos"])


@router.get("", response_model=list[TodoRead])
def list_todos(include_done: bool = False, session: Session = Depends(get_session)):
    return [to_todo_read(t) for t in todos.list_todos(session, include_done=include_done)]


@router.post("", response_model=TodoRead, status_code=201)
def create_todo(payload: TodoCreate, session: Session = Depends(get_session)):
    return to_todo_read(todos.create_todo(session, title=payload.title, note=payload.note))


@router.patch("/{todo_id}", response_model=TodoRead)
def update_todo(todo_id: int, payload: TodoUpdate, session: Session = Depends(get_session)):
    changes = payload.model_dump(exclude_unset=True)
    return to_todo_read(todos.update_todo(session, todo_id, changes))


@router.delete("/{todo_id}", status_code=204)
def delete_todo(todo_id: int, session: Session = Depends(get_session)):
    todos.delete_todo(session, todo_id)
    return Response(status_code=204)
