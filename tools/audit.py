"""Audit logging: every tool execution leaves a trace.

appendix to the Phase 14 approval audit (which records only the
human-approval gate): this records EVERY execute_tool call — who asked
(model), what, how long, did it succeed — as JSON Lines. An SRE reviewing
an investigation can replay exactly which read-only commands ran, in
order, with durations.

- Best-effort by design: an unwritable audit file must never break a tool
  call (same philosophy as the Phase 7 store).
- Default location: ~/.devops-ai-agent/audit.jsonl; override with
  DEVOPSIQ_AUDIT_FILE (tests use tempdirs).
- Arguments are stored VERBATIM (they are already validated/allowlisted
  by the registry and contain no secrets — and the OUTPUT is never
  logged here, only its size, so tokens/credentials that appear inside
  tool results are not duplicated into the audit file).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path


def audit_path() -> str:
    return os.getenv(
        "DEVOPSIQ_AUDIT_FILE",
        str(Path.home() / ".devops-ai-agent" / "audit.jsonl"),
    )


def audit_call(name: str, arguments: str, duration_ms: float,
               result_chars: int, ok: bool, error: str | None = None) -> None:
    """Append one audit record. Never raises."""
    record = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "tool": name,
        "arguments": arguments[:2000],
        "duration_ms": round(duration_ms, 2),
        "result_chars": result_chars,
        "ok": ok,
    }
    if error:
        record["error"] = error[:500]
    try:
        path = Path(audit_path())
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass  # audit is best-effort; tool calls never fail because of it
