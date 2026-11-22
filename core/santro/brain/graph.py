"""The agent loop (LangGraph): ``plan → act → observe → reflect → (loop | respond)``.

Nodes and why they are split this way:

* ``agent``    — one LLM call with tools; text streams to the user live; tool calls → ``prepare``.
* ``prepare``  — validate arguments (invalid → error fed back, max 2 retries), resolve the tier with
  taint escalation, start the audited action, create approvals. Side effects happen here exactly
  once; the checkpoint after this node makes them durable.
* ``approve``  — ``interrupt()`` with the pending approval ids. The driver waits for the decisions
  (REST / voice / Telegram / expiry) and resumes the graph with them.
* ``execute``  — run approved calls, record outcomes, wrap untrusted output.
* ``reflect``  — if a tool failed, replan once; then back to ``agent``.

Guards: max 8 tool executions per run (then a final answer without tools), recursion limit.
"""

from __future__ import annotations

import operator
from collections.abc import Sequence
from typing import Annotated, Any, Literal, TypedDict

import structlog
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt
from pydantic import JsonValue

from santro.api.errors import SantroError
from santro.api.schemas.models import ActionStatus
from santro.brain.llm import ChatMessage, Completion, LLMClient, ModelRole, TextDelta
from santro.brain.tools import (
    ToolArgsError,
    ToolExecutor,
    approval_preview,
    approval_reason,
    clip,
    effective_tier,
    invoke_and_finish,
    needs_approval,
    parse_arguments,
    tool_name,
)
from santro.sessions.runs import RunContext

log = structlog.get_logger(__name__)

MAX_TOOL_STEPS = 8
MAX_INVALID_RETRIES = 2
RECURSION_LIMIT = 60


class PendingCall(TypedDict, total=False):
    call_id: str
    name: str
    raw: str
    """Arguments exactly as the model produced them."""
    args: dict[str, JsonValue]
    action_id: str | None
    approval_id: str | None
    error: str | None
    """Set when the call was rejected in ``prepare`` (unknown tool / invalid args)."""


class AgentState(TypedDict, total=False):
    messages: Annotated[list[ChatMessage], operator.add]
    pending: list[PendingCall]
    decisions: dict[str, str]
    tool_steps: int
    invalid_retries: int
    replanned: bool
    round_failed: bool
    tainted: bool
    tools_disabled: bool
    reply_started: bool


def untrusted_block(source: str, content: str) -> str:
    """Delimit untrusted tool output inside the prompt (P4's trust layer refines this)."""
    safe = content.replace("</untrusted>", "</ untrusted>")
    return f'<untrusted source="{source}">\n{safe}\n</untrusted>'


def build_agent_graph(
    *,
    ctx: RunContext,
    llm: LLMClient,
    tools: ToolExecutor,
    enabled: set[str],
    role: ModelRole,
    checkpointer: BaseCheckpointSaver[Any] | None,
) -> CompiledStateGraph[AgentState, None, AgentState, AgentState]:
    """Compile the agent graph bound to one run (nodes close over ``ctx``)."""

    def tool_definitions(state: AgentState) -> list[dict[str, Any]] | None:
        if state.get("tools_disabled") or state.get("tool_steps", 0) >= MAX_TOOL_STEPS:
            return None
        defs = [spec.to_openai() for spec in tools.specs() if spec.name in enabled]
        return defs or None

    async def agent(state: AgentState) -> dict[str, Any]:
        defs = tool_definitions(state)
        extra: list[ChatMessage] = []
        if defs is None and state.get("tool_steps", 0) >= MAX_TOOL_STEPS:
            extra.append(
                {
                    "role": "system",
                    "content": "Tool limit reached. Answer now with what you have.",
                }
            )
        ctx.step("plan", "Thinking…" if not state.get("tool_steps") else "Working on it…")
        streamed = False
        final: Completion | None = None
        async for event in llm.stream(
            [*state["messages"], *extra],
            role=role,
            tools=defs,
            run_id=ctx.run_id,
            session_id=ctx.session_id,
        ):
            if isinstance(event, TextDelta):
                if not streamed and state.get("reply_started"):
                    ctx.token("\n\n")
                streamed = True
                ctx.token(event.text)
            else:
                final = event
        assert final is not None
        if final.tool_calls and defs is not None:
            message: ChatMessage = {
                "role": "assistant",
                "content": final.content or "",
                "tool_calls": [c.to_message_part() for c in final.tool_calls],
            }
            pending: list[PendingCall] = [
                {
                    "call_id": c.id,
                    "name": tool_name(c.name),
                    "raw": c.arguments,
                    "args": {},
                    "error": None,
                    "action_id": None,
                    "approval_id": None,
                }
                for c in final.tool_calls
            ]
            return {
                "messages": [message],
                "pending": pending,
                "reply_started": bool(state.get("reply_started") or streamed),
            }
        return {
            "messages": [{"role": "assistant", "content": final.content or ""}],
            "pending": [],
            "reply_started": bool(state.get("reply_started") or streamed),
        }

    def after_agent(state: AgentState) -> Literal["prepare", "__end__"]:
        return "prepare" if state.get("pending") else "__end__"

    async def prepare(state: AgentState) -> dict[str, Any]:
        prepared: list[PendingCall] = []
        invalid = state.get("invalid_retries", 0)
        tainted = bool(state.get("tainted"))
        for call in state.get("pending", []):
            raw = call.get("raw", "{}")
            name = call["name"]
            spec = tools.spec(name) if name in enabled else None
            if spec is None:
                prepared.append({**call, "error": f"Unknown or disabled tool {name!r}."})
                invalid += 1
                continue
            try:
                args = tools.validate(name, parse_arguments(raw))
            except ToolArgsError as exc:
                prepared.append({**call, "error": f"Invalid arguments for {name}: {exc}"})
                invalid += 1
                ctx.step("reflect", f"Fixing the arguments for {name}…")
                continue
            tier = effective_tier(spec.tier, untrusted_origin=tainted)
            ctx.step("tool", f"Using {name}…")
            action = await ctx.start_action(name, args, tier, untrusted_origin=tainted)
            approval_id: str | None = None
            if needs_approval(tier):
                approval = await ctx.create_approval(
                    action,
                    tier="dangerous" if tier == "dangerous" else "write",
                    reason=approval_reason(spec, args),
                    preview=approval_preview(args),
                    untrusted_origin=tainted,
                )
                approval_id = approval.id
            prepared.append(
                {
                    "call_id": call["call_id"],
                    "name": name,
                    "raw": raw,
                    "args": args,
                    "action_id": action.id,
                    "approval_id": approval_id,
                    "error": None,
                }
            )
        return {
            "pending": prepared,
            "invalid_retries": invalid,
            "tools_disabled": invalid > MAX_INVALID_RETRIES,
        }

    async def approve(state: AgentState) -> dict[str, Any]:
        ids = [c["approval_id"] for c in state.get("pending", []) if c.get("approval_id")]
        if not ids:
            return {"decisions": {}}
        decisions: dict[str, str] = interrupt({"approvals": ids})
        return {"decisions": decisions}

    async def execute(state: AgentState) -> dict[str, Any]:
        decisions = state.get("decisions", {})
        messages: list[ChatMessage] = []
        steps = state.get("tool_steps", 0)
        tainted = bool(state.get("tainted"))
        failed = False
        for call in state.get("pending", []):
            content: str
            if call.get("error"):
                content = f"Error: {call['error']}"
                failed = True
            else:
                action_id = call.get("action_id")
                assert action_id is not None
                approval_id = call.get("approval_id")
                status = decisions.get(approval_id, "expired") if approval_id else "approved"
                if status != "approved":
                    final: ActionStatus = "denied" if status == "denied" else "cancelled"
                    await ctx.finish_action(action_id, final, summary=f"Approval {status}")
                    content = f"The user did not approve this action (approval {status})."
                else:
                    spec = tools.spec(call["name"])
                    assert spec is not None
                    outcome = await invoke_and_finish(ctx, tools, spec, action_id, call["args"])
                    steps += 1
                    if outcome.ok and outcome.untrusted:
                        tainted = True
                        content = untrusted_block(spec.name, outcome.content)
                    else:
                        content = outcome.content
                    failed = failed or not outcome.ok
            messages.append(
                {"role": "tool", "tool_call_id": call["call_id"], "content": clip(content)}
            )
        return {
            "messages": messages,
            "pending": [],
            "decisions": {},
            "tool_steps": steps,
            "tainted": tainted,
            "round_failed": failed,
        }

    async def reflect(state: AgentState) -> dict[str, Any]:
        if state.get("round_failed") and not state.get("replanned"):
            ctx.step("reflect", "A step failed — adjusting the plan.")
            return {
                "replanned": True,
                "round_failed": False,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "A tool call failed (see the tool result). Replan once: fix the "
                            "arguments, try a different tool, or explain the problem to the user."
                        ),
                    }
                ],
            }
        return {"round_failed": False}

    graph = StateGraph(AgentState)
    graph.add_node("agent", agent)
    graph.add_node("prepare", prepare)
    graph.add_node("approve", approve)
    graph.add_node("execute", execute)
    graph.add_node("reflect", reflect)
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", after_agent, ["prepare", END])
    graph.add_edge("prepare", "approve")
    graph.add_edge("approve", "execute")
    graph.add_edge("execute", "reflect")
    graph.add_edge("reflect", "agent")
    return graph.compile(checkpointer=checkpointer)


async def run_agent(
    *,
    ctx: RunContext,
    llm: LLMClient,
    tools: ToolExecutor,
    enabled: set[str],
    messages: Sequence[ChatMessage],
    role: ModelRole = "main",
    checkpointer: BaseCheckpointSaver[Any] | None = None,
) -> AgentState:
    """Drive the graph to completion, resolving approval interrupts in between."""
    graph = build_agent_graph(
        ctx=ctx, llm=llm, tools=tools, enabled=enabled, role=role, checkpointer=checkpointer
    )
    config: RunnableConfig = {
        "configurable": {"thread_id": ctx.run_id},
        "recursion_limit": RECURSION_LIMIT,
    }
    initial: AgentState = {"messages": list(messages), "tool_steps": 0, "invalid_retries": 0}
    try:
        result: dict[str, Any] = await graph.ainvoke(initial, config)
        while result.get("__interrupt__"):
            payload = result["__interrupt__"][0].value
            decisions: dict[str, str] = {}
            for approval_id in payload.get("approvals", []):
                resolved = await ctx.wait_approval(str(approval_id))
                decisions[str(approval_id)] = resolved.status
            resume: Command[Any] = Command(resume=decisions)
            result = await graph.ainvoke(resume, config)
    except SantroError:
        raise
    except Exception as exc:
        if type(exc).__name__ == "GraphRecursionError":
            raise SantroError("internal", "The agent took too many steps") from exc
        raise
    finally:
        if checkpointer is not None:
            try:
                await checkpointer.adelete_thread(ctx.run_id)
            except Exception:
                log.warning("agent.checkpoint_cleanup_failed")
    state: AgentState = result  # type: ignore[assignment]
    return state


def final_text(state: AgentState) -> str:
    """The last assistant message's text (for logging and tests)."""
    for message in reversed(state.get("messages", [])):
        if message.get("role") == "assistant" and message.get("content"):
            return str(message["content"])
    return ""
