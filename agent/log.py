"""Structured logging: opt-in JSON events for tracing investigations.

Default behavior is unchanged (silent). Set DEVOPSIQ_LOG=json and the
agent emits one JSON event per line to stderr:

    {"ts": "...", "event": "tool_result", "tool": "k8s_pod_logs",
     "duration_ms": 182.4, "ok": true, "investigation": "INV-42", ...}

Each event carries the active investigation id (when one is open) so a
multi-step RCA can be traced end to end. Best-effort: logging never
raises into the agent loop. Errors go to stderr only — never stdout,
which pipelines parse.
"""

from __future__ import annotations

import json
import os
import sys
import time

_ENABLED = os.getenv("DEVOPSIQ_LOG", "").strip().lower() == "json"
_TRACE: dict = {"investigation": None, "turn": 0}


def set_trace(investigation_id: str | None) -> None:
    """Bind subsequent events to an investigation (or clear with None)."""
    _TRACE["investigation"] = investigation_id


def bump_turn() -> int:
    _TRACE["turn"] += 1
    return _TRACE["turn"]


def log_event(event: str, **fields) -> None:
    """Emit one JSON event to stderr when structured logging is enabled."""
    if not _ENABLED:
        return
    record = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "event": event,
        "investigation": _TRACE["investigation"],
        "turn": _TRACE["turn"],
    }
    record.update(fields)
    try:
        print(json.dumps(record, ensure_ascii=False), file=sys.stderr,
              flush=True)
    except Exception:  # noqa: BLE001 — logging must never break the loop
        pass
