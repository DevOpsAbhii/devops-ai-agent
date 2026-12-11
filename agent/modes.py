"""Modes: gated domains for the agent's surface.

A mode pairs a prompt (agent/prompts.py) with a tool selection, so
"/devops", "/system" and "/general" are genuinely different agents over
the same core:

    /devops  (default) — the original investigation agent: infrastructure
        and application problems, ALL tools (Kubernetes, Docker,
        Terraform, CI, cloud, monitoring, ...), the formal investigation
        loop.
    /system — host administration for Windows and Linux: services,
        processes, memory, disks, ports, event logs, OS facts. Only the
        host-diagnostics tools are exposed (sys_* / win_* / system_info),
        and there is no investigation record — evidence-first Q&A.
    /general — everything else: ordinary questions, explanations,
        writing, coding help. NO tools at all (empty prefix list) —
        zero schemas per call, direct answers, and no host access.

The devops mode deliberately passes ALL registered tools through
(tool_prefixes=None): today's behavior is the default, byte for byte.
Tool selection by mode plugs into _complete() (agent/agent.py), which
until now sent every tool schema to the model on every call.

Adding a mode = one MODES entry (prompt in agent/prompts.py, tool
prefixes here) plus, if wanted, aliases in main.py's COMMAND_ALIASES.
"""

from agent.prompts import GENERAL_MODE_PROMPT, SYSTEM_MODE_PROMPT, SYSTEM_PROMPT

DEFAULT_MODE = "devops"

MODES: dict[str, dict] = {
    "devops": {
        "prompt": SYSTEM_PROMPT,
        # None = no filtering: every registered tool is offered.
        "tool_prefixes": None,
        "summary": "DevOps investigation — infrastructure and application "
        "problems across Kubernetes, Docker, Terraform, CI/CD, cloud, "
        "monitoring (all tools, formal investigations).",
    },
    "system": {
        "prompt": SYSTEM_MODE_PROMPT,
        # Host diagnostics only; containers/CI/cloud stay in devops mode.
        "tool_prefixes": ("sys_", "win_", "system_info"),
        "summary": "System administration — Windows + Linux host "
        "diagnostics: services, processes, memory, disks, ports, event "
        "logs, OS facts (host tools only).",
    },
    "general": {
        "prompt": GENERAL_MODE_PROMPT,
        # No tools at all: general questions need no host access, and an
        # empty prefix list means zero tool schemas per call.
        "tool_prefixes": (),
        "summary": "General questions — everything that is not DevOps or "
        "host administration: explanations, writing, coding help, "
        "everyday reasoning (no tools, direct answers).",
    },
}


def normalize_mode(name: str | None) -> str:
    """Validate a mode name; empty/None means the default mode.

    Raises ValueError with the available names otherwise — the caller
    turns that into readable output (REPL / one-shot / web UI).
    """
    if name is None or not name.strip():
        return DEFAULT_MODE
    name = name.strip().lower()
    if name not in MODES:
        raise ValueError(
            f"unknown mode {name!r} — available: {', '.join(sorted(MODES))}"
        )
    return name


def mode_prompt(mode: str) -> str:
    """The system prompt for `mode` (validated name)."""
    return MODES[mode]["prompt"]


def tools_for_mode(mode: str, tools: list) -> list:
    """The tools `mode` offers, from the full registered `tools` list.

    devops (tool_prefixes=None) passes everything through; other modes
    keep tools whose name starts with one of their prefixes. Prefixes —
    not explicit name lists — so adding e.g. another sys_* tool needs no
    modes.py change.
    """
    prefixes = MODES[mode]["tool_prefixes"]
    if prefixes is None:
        return list(tools)
    return [tool for tool in tools if tool.name.startswith(prefixes)]


def mode_list_text() -> str:
    """One line per mode for /mode's listing."""
    return "\n".join(
        f"  {name}: {MODES[name]['summary']}" for name in sorted(MODES)
    )
