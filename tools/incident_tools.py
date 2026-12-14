"""Incident intelligence tools: recall knowledge from past investigations.

The model can ASK for similar past incidents during an investigation —
so history participates in new RCAs instead of being re-derived. Read-
only: these tools only read the store (agent/incidents.py). Writing
happens automatically when an investigation concludes, and outcome
updates are caller-side (CLI), never model-side.
"""

import os

from agent.incidents import find_similar, incidents_dir, render_recall
from tools.base import Tool
from tools.registry import register


def _incident_recall(args: dict) -> str:
    problem = str(args.get("problem") or "").strip()
    category = (args.get("category") or "").strip() or None
    if not problem:
        raise ToolError(
            "provide the situation to match, e.g. 'checkout pod "
            "crash-looping after deploy' or pass the RCA category")
    limit = 3
    try:
        limit = int(args.get("limit", 3))
    except (TypeError, ValueError):
        raise ToolError("limit must be an integer between 1 and 10")
    if not 1 <= limit <= 10:
        raise ToolError("limit must be between 1 and 10")
    text = render_recall(problem, category)
    if text is None:
        return ("No similar incidents on record yet. Concluded "
                "investigations build this memory automatically.")
    return text


def _incident_list(args: dict) -> str:
    import glob
    import json
    directory = incidents_dir()
    paths = sorted(glob.glob(directory + os.sep + "*.json"), reverse=True)
    if not paths:
        return ("No incidents on record yet. Every concluded "
                "investigation is stored here automatically.")
    limit = 10
    try:
        limit = int(args.get("limit", 10))
    except (TypeError, ValueError):
        raise ToolError("limit must be an integer between 1 and 50")
    lines = [f"Incidents on record ({min(limit, len(paths))} of "
             f"{len(paths)}, newest first):"]
    for path in paths[:limit]:
        try:
            record = json.loads(open(path, encoding="utf-8").read())
        except (OSError, json.JSONDecodeError):
            continue
        lines.append(
            f"  - {record.get('ts')} [{record.get('root_cause_category')}] "
            f"{record.get('problem')}"
            + (f" (outcome: {record['outcome']})" if record.get("outcome")
               else ""))
    return "\n".join(lines)


INCIDENT_RECALL = Tool(
    name="incident_recall",
    description=(
        "Search past incidents for situations similar to the current one — "
        "root causes, what fixed them, and whether the fix actually worked "
        "(outcome). Call it EARLY in an investigation: history often names "
        "the root cause immediately. Matches on the situation text and, "
        "when known, the root-cause category. Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {
            "problem": {
                "type": "string",
                "description": "The situation to match, e.g. 'checkout "
                "pod crash-looping after the 1.2.3 deploy'.",
            },
            "category": {
                "type": "string",
                "description": "Optional root-cause category to prefer "
                "(e.g. OOMKilled, image-pull-auth).",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 10,
                "description": "Max matches to return (default 3).",
            },
        },
        "required": ["problem"],
        "additionalProperties": False,
    },
    executor=_incident_recall,
)

INCIDENT_LIST = Tool(
    name="incident_list",
    description=(
        "List the incidents on record (newest first): timestamp, root-cause "
        "category, problem, and outcome when known. Use to see what history "
        "exists before a recall. Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 50,
                "description": "Max entries (default 10).",
            },
        },
        "additionalProperties": False,
    },
    executor=_incident_list,
)

register(INCIDENT_RECALL)
register(INCIDENT_LIST)
