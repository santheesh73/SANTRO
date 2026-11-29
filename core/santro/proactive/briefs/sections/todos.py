"""``todos``: open todos from ``notes``, overdue and due ones first."""

from __future__ import annotations

from santro.proactive.briefs.sections._util import plural, safe_call, speakable, target_day
from santro.proactive.sdk import BriefContext, BriefSection

MAX_LINES = 6


async def open_todos(ctx: BriefContext) -> list[dict[str, object]] | None:
    todos = await safe_call(ctx, "notes.todo_list")
    if not isinstance(todos, list):
        return None
    return [t for t in todos if isinstance(t, dict) and not t.get("done")]


def due_soon(todos: list[dict[str, object]], ctx: BriefContext) -> list[dict[str, object]]:
    day = target_day(ctx).isoformat()
    return sorted(
        (t for t in todos if isinstance(t.get("due"), str) and str(t["due"]) <= day),
        key=lambda t: str(t["due"]),
    )


async def build(ctx: BriefContext) -> BriefSection | None:
    todos = await open_todos(ctx)
    if todos is None:
        return None
    if not todos:
        return BriefSection(
            name="todos", title="Todos", lines=["No open todos."], speakable="No open todos."
        )
    day = target_day(ctx).isoformat()
    urgent = due_soon(todos, ctx)
    rest = [t for t in todos if t not in urgent]
    lines = []
    for todo in [*urgent, *rest][:MAX_LINES]:
        due = todo.get("due")
        tag = ""
        if isinstance(due, str):
            tag = " (overdue)" if due < day else " (due)" if due == day else f" (due {due})"
        lines.append(f"{todo.get('text')}{tag}")
    if len(todos) > MAX_LINES:
        lines.append(f"…and {len(todos) - MAX_LINES} more")
    first = ""
    if urgent:
        late = str(urgent[0].get("due")) < day
        first = f" {urgent[0].get('text')} is {'overdue' if late else 'due'}."
    spoken = speakable(f"You have {plural(len(todos), 'open todo')}.{first}")
    return BriefSection(name="todos", title="Todos", lines=lines, speakable=spoken)
