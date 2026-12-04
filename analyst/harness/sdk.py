"""Harness on the Anthropic SDK tool runner (``client.beta.messages.tool_runner``).

Verified against anthropic 2.17.0: the runner forwards ``betas``, ``fallbacks``,
``output_config``, ``system`` (with ``cache_control``) and ``max_iterations``,
yields every assistant message (each carries its own ``usage``), and stops when
``close()`` is called between iterations. ``thread=False`` keeps the request
self-contained (full history every turn) instead of the server-held message
thread the runner uses by default.
"""

import logging
from datetime import UTC, datetime
from typing import Any, Callable

from anthropic.lib.tools import BetaBuiltinFunctionTool

from analyst import metrics, tools as tool_registry
from analyst.budget import Budget
from analyst.harness.base import FALLBACK_BETA, HarnessConfig, RunRequest, RunResult
from analyst.profile import Profile
from analyst.runs import RunRecorder
from analyst.scrub import outgoing_filter

log = logging.getLogger(__name__)

MAX_TOKENS = 16000
WRAP_UP_MAX_TOKENS = 4000
WRAP_UP_EVIDENCE_CHARS = 40000  # total tool output handed to the wrap-up call
WRAP_UP_ITEM_CHARS = 3000       # per tool result
WRAP_UP_INSTRUCTION = (
    "You were investigating the request above with tools and reached this run's {which}, "
    "so no more tool calls are possible. Below is what the tools returned, oldest first "
    "(long results are cut). Write the best answer you can now, in the usual message "
    "format: what the evidence establishes, what is still unclear, and the one check "
    "that would settle it. Do not guess beyond the evidence."
)
DECLINED_TEXT = "I declined this request. Please rephrase it or ask the team directly."


def build_system_prompt(profile: Profile, variant: str = "default") -> str:
    """Engine prompt + profile prompt files + metric definitions + named metrics."""
    parts = [tool_registry.load_engine_prompt(variant).strip()]

    profile_lines = [
        f"# Profile: {profile.name}",
        f"Default language: {profile.language}",
        f"Timezone: {profile.timezone}",
        f"Database schema: {profile.db.schema}",
        f"Internal-account filter for db_query (the accounts table): {profile.db.internal_filter}",
    ]
    if profile.db.extra_internal_ids:
        profile_lines.append(
            "Also exclude these internal account ids: " + ", ".join(profile.db.extra_internal_ids)
        )
    if profile.privacy.sensitive_groups:
        profile_lines.append("Sensitive groups (write smaller counts as \"fewer than N\"):")
        profile_lines += [
            f"- {group}: minimum {n}; below {n} write \"fewer than {n}\""
            for group, n in profile.privacy.sensitive_groups.items()
        ]
    if profile.github.repos:
        profile_lines.append("Issue repositories: " + ", ".join(profile.github.repos))
    parts.append("\n".join(profile_lines))

    for name, text in profile.prompt_files.items():
        if text.strip():
            parts.append(f"<!-- profile prompt/{name} -->\n{text.strip()}")
    if profile.metrics_md.strip():
        parts.append(f"<!-- profile metrics.md -->\n{profile.metrics_md.strip()}")

    queries = metrics.load_metrics(profile)
    if queries:
        lines = ["# Named metrics (db_metric)"]
        for q in queries.values():
            params = ", ".join(f"{p}:{s}" for p, s in q.params.items())
            line = f"- {q.name}({params}): {q.description}"
            if q.sensitive:
                line += f" [sensitive: {', '.join(q.sensitive)}]"
            lines.append(line)
        parts.append("\n".join(lines))
    return "\n\n".join(parts) + "\n"


class _SdkTool(BetaBuiltinFunctionTool):
    """Adapts a framework-neutral ``Tool`` to the runner, with an explicit schema."""

    def __init__(self, tool: tool_registry.Tool, on_result: Callable[[str, str], None]):
        self._tool = tool
        self._on_result = on_result

    def to_dict(self) -> dict:
        return {"name": self._tool.name, "description": self._tool.description,
                "input_schema": self._tool.input_schema}

    def call(self, input: object) -> str:
        args = input if isinstance(input, dict) else {}
        out = self._tool.call(**args)
        self._on_result(self._tool.name, out)
        return out


def _messages(req: RunRequest) -> list[dict]:
    turns = [(h.get("role"), str(h.get("text", ""))) for h in req.history]
    turns.append(("user", f"Run type: {req.kind}.\n\n{req.content}"))
    out: list[dict] = []
    for role, text in turns:
        role = "assistant" if role == "assistant" else "user"
        if not out and role == "assistant":
            continue  # the conversation must start with a user turn
        if out and out[-1]["role"] == role:
            out[-1]["content"] += "\n\n" + text
        else:
            out.append({"role": role, "content": text})
    return out


def _wrap_up_evidence(results: list[tuple[str, str]], notes: list[str]) -> str:
    """Tool results (and the model's interim notes) cut to fit one final request."""
    parts: list[str] = []
    if notes:
        parts.append("Your notes so far:\n" + "\n".join(f"- {n}" for n in notes))
    if results:
        per_item = max(500, min(WRAP_UP_ITEM_CHARS, WRAP_UP_EVIDENCE_CHARS // len(results)))
        for i, (name, out) in enumerate(results, 1):
            cut = out if len(out) <= per_item else out[:per_item] + "\n[... cut]"
            parts.append(f"## Tool result {i}: {name}\n{cut}")
    text = "\n\n".join(parts)
    # Keep the newest evidence when the total is still too long.
    return text if len(text) <= WRAP_UP_EVIDENCE_CHARS else "[... older results cut]\n" + text[-WRAP_UP_EVIDENCE_CHARS:]


def _text_of(message: Any) -> str:
    return "".join(
        getattr(b, "text", "") for b in (message.content or []) if getattr(b, "type", "") == "text"
    ).strip()


class SdkHarness:
    def __init__(self, config: HarnessConfig, profile: Profile, budget: Budget,
                 recorder: RunRecorder, client: Any,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC)):
        self.config = config
        self.profile = profile
        self.budget = budget
        self.recorder = recorder
        self.client = client
        self.now = now
        self.system_prompt = build_system_prompt(profile, config.prompt_variant)

    def _tools(self, req: RunRequest, on_result) -> list[_SdkTool]:
        allowed = set(self.config.tool_set)
        selected = [
            t for t in tool_registry.build_tools(self.profile, req.allow_issues)
            if t.name in allowed or t.name == "github_issue"
        ]
        return [_SdkTool(t, on_result) for t in selected]

    def request_kwargs(self, req: RunRequest, limits, effort, sdk_tools) -> dict:
        kwargs: dict[str, Any] = dict(
            model=self.config.model,
            max_tokens=MAX_TOKENS,
            system=[{"type": "text", "text": self.system_prompt,
                     "cache_control": {"type": "ephemeral", "ttl": "1h"}}],
            tools=sdk_tools,
            messages=_messages(req),
            output_config={"effort": effort},
            max_iterations=limits.max_iterations,
            thread=False,
        )
        if self.config.fallbacks is not None:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = self.config.fallbacks
        return kwargs

    def wrap_up_kwargs(self, req: RunRequest, which: str, evidence: str) -> dict:
        """One request without tools that turns the gathered evidence into an answer."""
        messages = _messages(req)
        messages[-1]["content"] += (
            "\n\n---\n" + WRAP_UP_INSTRUCTION.format(which=which) + "\n\n" + evidence
        )
        kwargs: dict[str, Any] = dict(
            model=self.config.model,
            max_tokens=WRAP_UP_MAX_TOKENS,
            system=[{"type": "text", "text": self.system_prompt,
                     "cache_control": {"type": "ephemeral", "ttl": "1h"}}],
            messages=messages,
            output_config={"effort": "low"},
        )
        if self.config.fallbacks is not None:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = self.config.fallbacks
        return kwargs

    def run(self, req: RunRequest) -> RunResult:
        limits, effort = self.config.select(req.kind, req.capped)
        tools_called: list[str] = []
        tool_errors = 0
        results: list[tuple[str, str]] = []
        notes: list[str] = []

        def on_result(name: str, out: str) -> None:
            nonlocal tool_errors
            tools_called.append(name)
            results.append((name, out))
            if out.startswith("ERROR:"):
                tool_errors += 1

        sdk_tools = self._tools(req, on_result)
        run_id = self.recorder.start(req.kind, self.config.version, self.config.model)
        totals = {"input_tokens": 0, "output_tokens": 0, "cache_read": 0, "cache_write": 0}
        cost = 0.0
        iterations = 0
        last_text = ""
        last_stop: str | None = None
        stop_reason: str | None = None
        stopped_early = False

        def add_usage(usage: Any) -> None:
            nonlocal cost
            totals["input_tokens"] += getattr(usage, "input_tokens", 0) or 0
            totals["output_tokens"] += getattr(usage, "output_tokens", 0) or 0
            totals["cache_read"] += getattr(usage, "cache_read_input_tokens", 0) or 0
            totals["cache_write"] += getattr(usage, "cache_creation_input_tokens", 0) or 0
            cost += self.budget.record(usage, run_id, self.now(), self.config.prices)

        def finish(error: str | None = None) -> None:
            self.recorder.finish(
                run_id, **totals, cost=cost, iterations=iterations, tools=tools_called,
                tool_errors=tool_errors, stop_reason=stop_reason, error=error,
            )

        error: str | None = None
        text = ""
        try:
            runner = self.client.beta.messages.tool_runner(
                **self.request_kwargs(req, limits, effort, sdk_tools)
            )
            try:
                for message in runner:
                    iterations += 1
                    add_usage(message.usage)
                    last_stop = message.stop_reason
                    turn_text = _text_of(message)
                    if turn_text:
                        last_text = turn_text
                        if last_stop == "tool_use":
                            notes.append(turn_text)
                    if last_stop != "tool_use":
                        continue
                    # Stop here, before the runner executes this turn's tool calls
                    # (it would run them even on its own last iteration).
                    if cost >= limits.max_cost_usd:
                        stop_reason, stopped_early = "cost_limit", True
                        break
                    if iterations >= limits.max_iterations:
                        stop_reason, stopped_early = "max_iterations", True
                        break
            finally:
                close = getattr(runner, "close", None)
                if close is not None:
                    close()

            if stop_reason is None:
                if last_stop == "tool_use":
                    # The runner ended with tool calls pending (its own iteration cap).
                    stop_reason, stopped_early = "max_iterations", True
                else:
                    stop_reason = last_stop or "end_turn"
                    # Cut off by the output token limit: the answer is truncated.
                    stopped_early = stop_reason == "max_tokens"

            if stop_reason == "refusal":
                text = DECLINED_TEXT
            elif stopped_early:
                which = {"cost_limit": "cost limit", "max_iterations": "step limit"}.get(
                    stop_reason, "output length limit")
                answer = ""
                if stop_reason in ("cost_limit", "max_iterations") and not req.capped:
                    answer = self._wrap_up(req, which, _wrap_up_evidence(results, notes),
                                           add_usage)
                    if answer:
                        iterations += 1
                if answer:
                    note = (f"(I reached this run's {which}, so this answer uses only what I "
                            "found so far. Ask me to dig into one part of it.)")
                    text = f"{answer}\n\n{note}"
                else:
                    note = (f"(I stopped at this run's {which} before finishing; "
                            "this may be incomplete. Ask me to continue on a narrower question.)")
                    text = f"{last_text}\n\n{note}" if last_text else note
            else:
                text = last_text
        except BaseException as exc:
            # Includes KeyboardInterrupt/cancellation: the run record is always closed.
            stop_reason = stop_reason or ("error" if isinstance(exc, Exception) else "interrupted")
            error = f"{type(exc).__name__}: {exc}"[:1000]
            raise
        finally:
            finish(error)
        return RunResult(
            text=outgoing_filter(text, self.profile),
            cost_usd=cost,
            stopped_early=stopped_early,
            run_id=run_id,
            tools_called=tools_called,
            stop_reason=stop_reason,
        )

    def _wrap_up(self, req: RunRequest, which: str, evidence: str,
                 add_usage: Callable[[Any], None]) -> str:
        """Best-effort final answer from the evidence; "" when it fails or declines."""
        try:
            message = self.client.beta.messages.create(**self.wrap_up_kwargs(req, which, evidence))
        except Exception:
            log.warning("wrap-up call failed", exc_info=True)
            return ""
        add_usage(message.usage)
        if message.stop_reason == "refusal":
            return ""
        return _text_of(message)
