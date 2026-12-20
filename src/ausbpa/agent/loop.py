"""The agent loop: LLM proposes tool calls, Python executes them, until final_answer.

Two modes share this loop so the benchmark compares like with like:
- ``agent``: tools assess_building / ask_user / final_answer, plus the provenance reviewer
  (one repair round when the answer contains numbers no source supports);
- ``llm_only``: the same scope prompt, but the only tool is final_answer (baseline A0).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel

from ..llm import LLM, LLMError, ToolCallRejected
from . import reviewer
from .prompts import AGENT_SYSTEM, LLM_ONLY_SYSTEM, PROMPT_FACTS
from .tools import AGENT_TOOLS, LLM_ONLY_TOOLS, STATUSES, ToolSession

Mode = Literal["agent", "llm_only"]
AskUser = Callable[[str], str]


class AgentResult(BaseModel):
    mode: Mode
    model: str
    status: str  # answered | needs_clarification | out_of_scope | no_answer | error
    answer: dict[str, Any]
    specs: list[dict[str, Any]]
    tool_calls: list[dict[str, Any]]
    llm_calls: int
    validation_errors: int
    unsupported_numbers_initial: list[float]
    unsupported_numbers_final: list[float]
    inconsistent_fields_initial: list[str] = []  # structured fields that contradict tools
    inconsistent_fields_final: list[str] = []
    answer_source: str = ""  # final_answer | plain_text | ask_user ("" if no answer)
    repaired: bool
    tool_rejections: int = 0
    transcript: list[dict[str, Any]] = []  # everything after the system prompt
    prompt_tokens: int
    completion_tokens: int
    error: str | None = None

    @property
    def message(self) -> str:
        return str(self.answer.get("message", ""))


def _parse_args(raw: str | None) -> dict:
    try:
        args = json.loads(raw or "{}")
        return args if isinstance(args, dict) else {}
    except json.JSONDecodeError:
        return {"_invalid_json": raw}


def run(task: str, llm: LLM, mode: Mode = "agent", ask_user: AskUser | None = None,
        max_steps: int = 8, review: bool = True, workers: int = 2) -> AgentResult:
    system = AGENT_SYSTEM if mode == "agent" else LLM_ONLY_SYSTEM
    tools = AGENT_TOOLS if mode == "agent" else LLM_ONLY_TOOLS
    messages: list[dict] = [{"role": "system", "content": system},
                            {"role": "user", "content": task}]
    session = ToolSession(workers=workers)
    calls_before = llm.usage.calls
    tokens_before = (llm.usage.prompt_tokens, llm.usage.completion_tokens)
    final: dict[str, Any] | None = None
    unsupported_initial: list[float] = []
    unsupported_final: list[float] = []
    repaired = nudged = resampled = resample_next = False
    answer_source = ""
    inconsistent_initial: list[str] = []
    inconsistent_final: list[str] = []
    reviews_left = 1 if (review and mode == "agent") else 0
    rejections = 0
    error = None

    try:
        for _ in range(max_steps):
            # "auto", not "required": Groq rejects the whole request (HTTP 400) when a
            # required tool call comes back as plain text; a text reply is nudged instead.
            try:
                reply = llm.chat(messages, tools=tools, tool_choice="auto",
                                 refresh=resample_next)
                resample_next = False  # bypass the cache for that one request only
            except ToolCallRejected as exc:
                rejections += 1
                if rejections > 2:
                    raise
                messages.append({"role": "user", "content": (
                    "Your last tool call was rejected by the API: " + str(exc)[:600]
                    + "\nCall the tool again with arguments that match its schema; leave "
                    "out optional fields you do not need.")})
                continue
            if not reply.tool_calls:
                # gpt-oss on Groq occasionally returns an empty reply (no text, no tool
                # call). First nudge it; if the nudged reply is empty too, resample that
                # same request once, bypassing the cache (forcing a named tool is not an
                # option: Groq fails to parse gpt-oss output under a forced choice).
                text = reply.content.strip()
                if text:
                    messages.append(reply.message)
                if not nudged:
                    messages.append({"role": "user", "content": (
                        "Please call the final_answer tool now, with your answer as the "
                        "message and the structured fields filled in.")})
                    nudged = True
                    continue
                if not text:
                    if not resampled:
                        resampled = resample_next = True
                        continue
                    final = None  # nothing usable came back: no_answer, not "answered"
                    break
                # plain text after a nudge: accept it as the answer, but review it like any
                # final_answer (it has no structured fields)
                final = {"status": "answered", "message": reply.content}
                answer_source = "plain_text"
            else:
                messages.append(reply.message)
                final = None
                for tc in reply.tool_calls:
                    name = tc.get("function", {}).get("name", "")
                    args = _parse_args(tc.get("function", {}).get("arguments"))
                    if name == "final_answer":
                        final = args
                        answer_source = "final_answer"
                        result: dict = {"ok": True}
                    elif name == "assess_building" and mode == "agent":
                        result = session.assess_building(args)
                    elif name == "ask_user" and mode == "agent":
                        question = str(args.get("question", ""))
                        if ask_user is None:  # no human in the loop (benchmark): stop here
                            final = {"status": "needs_clarification", "message": question}
                            answer_source = "ask_user"
                            result = {"ok": True, "answer": "(no user available)"}
                        else:
                            result = {"ok": True, "answer": ask_user(question)}
                    else:
                        result = {"ok": False, "error": f"unknown tool {name!r}"}
                    session.record(name, args, result)
                    messages.append({"role": "tool", "tool_call_id": tc.get("id", ""),
                                     "content": reviewer.dumps(result)})
                if final is None:
                    continue

            if final.get("status") not in STATUSES:
                final["status"] = "answered"
            verdict = reviewer.review(final, task, session.results, facts=PROMPT_FACTS,
                                      check_fields=(mode == "agent"))
            if not repaired:
                unsupported_initial = verdict.unsupported
                inconsistent_initial = verdict.inconsistent
            unsupported_final = verdict.unsupported
            inconsistent_final = verdict.inconsistent
            if verdict.problems and reviews_left and final["status"] == "answered":
                reviews_left -= 1
                repaired = True
                if answer_source == "plain_text":
                    messages.append({"role": "user", "content": (
                        "Please give that answer by calling final_answer.")})
                messages.append({"role": "user", "content": reviewer.review_note(verdict)})
                final = None
                continue
            break
    except LLMError as exc:
        error = str(exc)

    status = "error" if error else (final or {}).get("status", "no_answer")
    return AgentResult(
        mode=mode, model=llm.name, status=status, answer=final or {},
        specs=[s.model_dump(mode="json") for s in session.specs],
        tool_calls=session.calls, llm_calls=llm.usage.calls - calls_before,
        validation_errors=session.validation_errors,
        unsupported_numbers_initial=unsupported_initial,
        unsupported_numbers_final=unsupported_final,
        inconsistent_fields_initial=inconsistent_initial,
        inconsistent_fields_final=inconsistent_final,
        answer_source=answer_source if final else "", repaired=repaired,
        tool_rejections=rejections, transcript=messages[1:],
        prompt_tokens=llm.usage.prompt_tokens - tokens_before[0],
        completion_tokens=llm.usage.completion_tokens - tokens_before[1],
        error=error,
    )
