"""devopsiq-web server: a browser UI in front of the UNTOUCHED devopsiq agent.

This is a separate build. It does not modify the devopsiq package — it
imports the published one (``pip install devopsiq``) and bridges three
existing seams onto the web:

- ``agent.agent._emit`` — the streaming-print seam — becomes chat deltas.
- ``agent_module.execute_tool`` — the single tool chokepoint — becomes
  "tool activity" pills in the UI.
- ``tools.approval.set_asker`` — the Phase 14 human-approval gate —
  becomes Approve/Deny buttons that block the agent until answered.

Everything else is stock devopsiq: the same tool-use loop, the same
read-only guarantee, the same persistence files, the same hosted gateway
(zero config). The server binds 127.0.0.1 by default — the UI runs tools
on THIS machine, so it must not be exposed to the network.

Run:  devopsiq-web          (console script, after pip install)
      python -m uvicorn webui.server:app --port 8642   (from a checkout)
"""

from __future__ import annotations

import asyncio
import json
import os
import queue
import threading
import uuid
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

import agent.agent as agent_module
from agent.agent import DevOpsAgent
from main import handle_command
from tools import approval

_STATIC = Path(__file__).parent / "static"

# One agent for the (single-user, local) app; its ask() is serialized.
_agent = DevOpsAgent()
_agent_lock = threading.Lock()

# The queue the active chat's worker pushes events into; None when idle.
_active_events: queue.Queue | None = None
_events_lock = threading.Lock()

_patched = False


def _patch_seams() -> None:
    """Bridge the agent's existing seams onto the web UI (idempotent)."""
    global _patched
    if _patched:
        return

    original_emit = agent_module._emit

    def emit_bridge(text: str) -> None:
        with _events_lock:
            events = _active_events
        if events is not None:
            events.put({"type": "delta", "text": text})
        else:
            original_emit(text)  # outside a chat: behave like the REPL

    agent_module._emit = emit_bridge

    original_execute = agent_module.execute_tool

    def execute_bridge(name: str, arguments: str) -> str:
        with _events_lock:
            events = _active_events
        if events is not None:
            events.put({"type": "tool_start", "name": name})
            result = original_execute(name, arguments)
            events.put({"type": "tool_end", "name": name})
            return result
        return original_execute(name, arguments)

    agent_module.execute_tool = execute_bridge

    def ask_human_bridge(prompt: str) -> bool:
        """Phase 14 gate, surfaced to the browser; blocks until answered."""
        with _events_lock:
            events = _active_events
        if events is None:
            return False  # default-deny outside an active chat
        approval_id = uuid.uuid4().hex[:12]
        events.put({"type": "approval", "id": approval_id, "prompt": prompt})
        decided = threading.Event()
        pending = {"event": decided, "answer": False}
        _pending_approvals[approval_id] = pending
        decided.wait(timeout=600)
        _pending_approvals.pop(approval_id, None)
        return bool(pending["answer"])

    approval.set_asker(ask_human_bridge)
    _patched = True


_pending_approvals: dict[str, dict] = {}

_patch_seams()  # idempotent; import-time so both launch paths get the UI

app = FastAPI(title="devopsiq web")


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    """Every response carries hardening headers. The UI has no
    authentication — it is a localhost tool — so clickjacking/content-
    sniffing defenses matter more than CORS (which is absent BY DEFAULT:
    no cross-origin site can read the API because no CORS headers are
    ever emitted)."""
    response = await call_next(request)
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


# Monitoring automation (Stage 6): Alertmanager webhook → dedupe/group →
# background read-only auto-RCA → incident store (+ optional Slack push).
# Disabled entirely until ALERTMANAGER_WEBHOOK_SECRET is set.
try:  # both import roots exist (see webui/run.py)
    from webui.webui.alertmanager import register_alertmanager_endpoints
except ImportError:  # installed / launcher mode
    from webui.alertmanager import register_alertmanager_endpoints
  # noqa: E402
register_alertmanager_endpoints(app, _agent, _agent_lock)


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(_STATIC / "index.html")


@app.get("/api/state")
async def state() -> dict:
    return {
        "model": _agent.model,
        "backend": _agent.base_url,
        "tools": len(_agent.tools),
        "read_only": True,
    }


@app.get("/api/investigation")
async def investigation() -> dict:
    record = _agent.investigation_report_json()
    return {
        "status": record["status"] if record else None,
        "problem": record["problem"] if record else None,
        "hypotheses": record["hypotheses"] if record else [],
        "evidence": record["evidence"] if record else [],
        "conclusion": record.get("conclusion") if record else None,
        "status_text": _agent.investigation_status_text(),
        "report_text": _agent.investigation_report_text(),
    }


@app.post("/api/command")
async def command(request: Request) -> dict:
    body = await request.json()
    text = str(body.get("cmd", "")).strip()
    if not text.startswith("/"):
        return {"output": "Not a slash command.", "ok": False}
    with _agent_lock:
        output = handle_command(text, _agent)
    return {"output": output or "(no output)", "ok": True}


@app.post("/api/approve")
async def approve(request: Request) -> dict:
    body = await request.json()
    pending = _pending_approvals.get(str(body.get("id", "")))
    if pending is None:
        return {"ok": False, "output": "Unknown or expired approval id."}
    pending["answer"] = bool(body.get("ok"))
    pending["event"].set()
    return {"ok": True}


def _run_ask(message: str, events: "queue.Queue[dict]") -> None:
    """Worker: run one agent exchange, pushing NDJSON events."""
    global _active_events
    try:
        if message.startswith("/"):
            with _agent_lock:
                output = handle_command(message, _agent)
            events.put({"type": "delta", "text": output or "(no output)"})
        else:
            with _agent_lock:
                reply = _agent.ask(message, stream=True)
            events.put({"type": "answer", "reply": reply})
    except Exception as exc:  # noqa: BLE001 — surfaced to the UI verbatim-ish
        events.put({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
    finally:
        events.put({"type": "done"})


@app.post("/api/chat")
async def chat(request: Request) -> StreamingResponse:
    body = await request.json()
    message = str(body.get("message", "")).strip()
    if not message:
        return JSONResponse({"error": "empty message"}, status_code=400)

    events: "queue.Queue[dict]" = queue.Queue()
    global _active_events
    worker = threading.Thread(target=_run_ask, args=(message, events),
                              daemon=True)
    with _events_lock:
        _active_events = events
    worker.start()

    async def stream():
        loop = asyncio.get_running_loop()
        try:
            while True:
                try:
                    event = await loop.run_in_executor(
                        None, lambda: events.get(timeout=0.5))
                except queue.Empty:
                    yield "\n"  # keep-alive newline between events
                    continue
                yield json.dumps(event, ensure_ascii=False) + "\n"
                if event.get("type") == "done":
                    break
        finally:
            with _events_lock:
                global_active = _active_events
                if global_active is events:
                    globals()["_active_events"] = None
            worker.join(timeout=5)

    return StreamingResponse(
        stream(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


def main() -> None:
    host = os.getenv("DEVOPSIQ_WEB_HOST", "127.0.0.1")
    port = int(os.getenv("DEVOPSIQ_WEB_PORT", "8642"))
    print(f"devopsiq web UI → http://{host}:{port}  "
          f"(model: {_agent.model}; tools run on this machine, read-only)")
    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
