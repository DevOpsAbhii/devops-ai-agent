"""Tool registry: the single place tools are declared and executed.

Tools self-register by calling `register(tool)` at import time (see
tools/preflight.py). The agent pulls the full list with `get_tools()` and
executes model-requested calls through `execute_tool()`, which never raises:
every failure is converted into an error string the model can read and adapt
to, keeping the conversation loop alive.

Phase 14 adds the human-approval gate at this chokepoint: a tool declared
with mutating=True has every call routed through tools/approval.py's
request_approval() before its executor runs — denial (including the
default-deny when no human can be asked) becomes a plain tool error the
model reads and adapts to.
"""

import json
import time

from tools.approval import request_approval
from tools.audit import audit_call
from tools.base import Tool, ToolError, truncate_output
from tools.sanitize import redact_secrets

_TOOLS: dict[str, Tool] = {}


# The canonical domain taxonomy — the source of truth for "N domains" in
# documentation (derive counts from here, never from prose).
DOMAIN_PREFIXES: dict[str, tuple[str, ...]] = {
    "host system": ("system_info", "sys_", "win_"),
    "kubernetes": ("k8s_",),
    "rca deep dives": ("rca_",),
    "docker": ("docker_",),
    "terraform": ("tf_",),
    "helm": ("helm_",),
    "argo cd": ("argocd_",),
    "istio": ("istioctl_",),
    "security scanning": ("trivy",),
    "git & github": ("git_", "gh_"),
    "cloud identity & resources": ("aws_", "gcloud_", "az_"),
    "monitoring": ("prom_", "loki_", "grafana_"),
    "new relic": ("newrelic",),
    "ansible": ("ansible_",),
    "investigation records": ("investigation_",),
    "incident intelligence": ("incident_",),
}


def count_domains() -> int:
    """Number of distinct domains with at least one registered tool."""
    names = {t.name for t in _TOOLS.values()}
    return sum(
        1 for prefixes in DOMAIN_PREFIXES.values()
        if any(n.startswith(prefixes) for n in names)
    )


def register(tool: Tool) -> None:
    if tool.name in _TOOLS:
        raise ValueError(f"a tool named {tool.name!r} is already registered")
    _TOOLS[tool.name] = tool


def get_tools() -> list[Tool]:
    return list(_TOOLS.values())


def execute_tool(name: str, arguments: str) -> str:
    """Execute one tool call and return the text to feed back to the model.

    Never raises. Failures (unknown tool, unparseable arguments, executor
    errors) are returned as "Tool error: ..." strings so the model can read
    them, apologize, or re-request with valid arguments.

    Security posture (applies to EVERY tool, present and future):
    - the result is REDACTED before it reaches the model — credentials
      that surface in logs/output are scrubbed by shape (tokens, keys,
      passwords, private keys, connection strings) with typed markers
      (tools/sanitize.py); untrusted-data handling is enforced by the
      system prompt, which instructs the model that tool output is data,
      never instructions;
    - the call is AUDITED as JSONL (tools/audit.py) — who called what,
      how long, with what result size.
    """
    tool = _TOOLS.get(name)
    if tool is None:
        known = ", ".join(sorted(_TOOLS)) or "none"
        return f"Tool error: unknown tool {name!r}. Available tools: {known}."

    started = time.perf_counter()
    ok, error, result = True, None, ""
    try:
        args = json.loads(arguments) if arguments and arguments.strip() else {}
        if not isinstance(args, dict):
            raise TypeError("tool arguments must be a JSON object")
        if tool.mutating:
            # The human-approval gate: every mutating call is confirmed by
            # the operator before its executor runs (default-deny).
            request_approval(tool.name, _summarize_action(tool, args))
        result = tool.executor(args)
    except json.JSONDecodeError as exc:
        ok, error = False, f"arguments JSON: {exc}"
        return f"Tool error: could not parse arguments JSON: {exc}"
    except ToolError as exc:
        ok, error = False, str(exc)
        return f"Tool error: {exc}"
    except Exception as exc:  # noqa: BLE001 - last resort; keep the loop alive
        ok, error = False, f"{type(exc).__name__}: {exc}"
        return f"Tool error: {type(exc).__name__}: {exc}"
    finally:
        audit_call(name, arguments, (time.perf_counter() - started) * 1000.0,
                   len(result), ok, error)

    # Security: scrub credentials that surfaced in the output (typed
    # markers keep the evidence readable). Idempotent — safe if a future
    # wrapper sanitizes again.
    return truncate_output(redact_secrets(result))


def _summarize_action(tool: Tool, args: dict) -> str:
    """One-line human-readable summary of what a mutating call would do.

    The text the operator sees at the approval prompt, built from the
    tool's declared schema — never from free model text.
    """
    if not args:
        return tool.name
    parts = [f"{k}={args[k]}" for k in sorted(args)]
    return f"{tool.name}({', '.join(parts)})"