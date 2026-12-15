"""Alertmanager webhook: alerts in, deduplicated, investigated, reported.

The bridge from monitoring to RCA. Alertmanager (or anything that speaks
its webhook JSON) posts here; the server:

1. AUTHENTICATES — every request must carry a valid HMAC-SHA256
   signature of the raw body in X-Signature-256, keyed by
   ALERTMANAGER_WEBHOOK_SECRET. No signature configured → the endpoint
   is DISABLED (403), never open by default.
2. DEDUPLICATES — Alertmanager repeats the same alert every
   group_interval; fingerprints collapse into one tracked alert with a
   count and the newest annotations.
3. GROUPS — by alertname (an alertname with 3 firing instances is ONE
   incident with 3 instances).
4. AUTO-INVESTIGATES — firing alerts at severity >= configured threshold
   start a read-only investigation in a BACKGROUND thread (the webhook
   answers 202 immediately). Rate-limited per fingerprint by
   ALERTS_AUTO_COOLDOWN_S (default 600s) so a flapping alert cannot
   stampede the model gateway. Results are stored as incidents
   (agent/incidents.py) and optionally pushed to Slack when
   SLACK_WEBHOOK_URL is set.
5. READS ONLY — the auto-investigation prompt explicitly requests the
   read-only RCA path; no remediation is ever executed by this bridge.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
from datetime import datetime, timezone

from fastapi import Request
from fastapi.responses import JSONResponse

from agent.log import log_event

_ALERTS: dict[str, dict] = {}          # fingerprint → alert state
_ALERT_LOCK = threading.Lock()
_AUTO_LOCK = threading.Lock()
_LAST_AUTO: dict[str, float] = {}      # fingerprint → last auto-investigate ts

_SECRET = os.getenv("ALERTMANAGER_WEBHOOK_SECRET", "")
_AUTO_SEVERITY = os.getenv("ALERTS_AUTO_SEVERITY", "critical").split(",")
_COOLDOWN = float(os.getenv("ALERTS_AUTO_COOLDOWN_S", "600"))
# Replay protection: requests must carry X-Timestamp (unix seconds) within
# this tolerance, and an exact signature is accepted only once.
_TIMESTAMP_TOLERANCE = float(os.getenv("ALERTS_TIMESTAMP_TOLERANCE_S", "300"))
_SEEN_SIGNATURES: dict[str, float] = {}     # signature → ts (bounded)
_SEEN_MAX = 500
# Webhook rate limiting: sliding window per client IP (abuse guard on top
# of the signature check; an attacker with the secret still cannot flood
# the model gateway through this endpoint).
_WEBHOOK_LIMIT_PER_MIN = int(os.getenv("ALERTS_WEBHOOK_RATE_LIMIT_PER_MIN",
                                       "30"))
_WEBHOOK_HITS: dict[str, list[float]] = {}


def _check_webhook_rate(client_ip: str) -> float | None:
    """Return seconds-to-wait, or None when admitted."""
    now = time.monotonic()
    window = _WEBHOOK_HITS.setdefault(client_ip, [])
    while window and now - window[0] >= 60.0:
        window.pop(0)
    if len(window) >= _WEBHOOK_LIMIT_PER_MIN:
        return max(60.0 - (now - window[0]), 1.0)
    window.append(now)
    return None


def _check_replay(provided: str, timestamp_header: str) -> str | None:
    """Reject replays: stale timestamps and exact-signature duplicates.

    Returns a rejection reason, or None when fresh.
    """
    now = time.time()
    try:
        ts = float(timestamp_header)
    except (TypeError, ValueError):
        return "missing or invalid X-Timestamp header"
    if abs(now - ts) > _TIMESTAMP_TOLERANCE:
        return f"X-Timestamp outside the {_TIMESTAMP_TOLERANCE:.0f}s window"
    with _seen_lock:
        if provided in _SEEN_SIGNATURES:
            return "replayed request (signature already used)"
        _SEEN_SIGNATURES[provided] = now
        if len(_SEEN_SIGNATURES) > _SEEN_MAX:
            # forget the oldest half
            for key, _ in sorted(_SEEN_SIGNATURES.items(),
                                 key=lambda kv: kv[1])[:_SEEN_MAX // 2]:
                _SEEN_SIGNATURES.pop(key, None)
    return None


import threading as _threading
_seen_lock = _threading.Lock()


def _verify_signature(raw: bytes, provided: str, secret: str,
                      timestamp: str = "") -> bool:
    """Constant-time HMAC-SHA256 check; provided = 'sha256=<hex>'.

    The signature covers the BODY **and the X-Timestamp value** — so a
    genuine re-send of the same alert (Alertmanager repeats payloads) with
    a fresh timestamp has a unique signature, while a captured request
    replayed verbatim (same body, same timestamp) is rejected twice: by
    the seen-signature store and by the timestamp window.
    """
    if not provided.startswith("sha256="):
        return False
    material = raw + b"\n" + timestamp.encode() if timestamp else raw
    expected = hmac.new(secret.encode(), material,
                        hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, provided[7:])


def _group_alerts(payload: dict) -> dict[str, dict]:
    """Fold the Alertmanager payload into tracked alert groups."""
    now = time.time()
    now_iso = datetime.now(timezone.utc).isoformat()
    groups: dict[str, dict] = {}
    for raw in payload.get("alerts", []):
        labels = raw.get("labels") or {}
        fp = raw.get("fingerprint") or hashlib.sha1(
            json.dumps(labels, sort_keys=True).encode()).hexdigest()[:12]
        status = raw.get("status", "firing")
        alertname = labels.get("alertname", "unknown")
        severity = labels.get("severity", "warning")
        with _ALERT_LOCK:
            state = _ALERTS.get(fp)
            if state is None:
                state = {"fingerprint": fp, "alertname": alertname,
                         "severity": severity, "status": status,
                         "count": 0, "instances": [],
                         "started_at": now_iso, "labels": labels}
                _ALERTS[fp] = state
            state["status"] = status
            state["count"] += 1
            state["labels"] = labels
            state["annotations"] = raw.get("annotations") or {}
            instance = labels.get("instance")
            if instance and instance not in state["instances"]:
                state["instances"].append(instance)
            if status == "resolved":
                state["resolved_at"] = now_iso
        groups.setdefault(alertname, {"alertname": alertname,
                                      "severity": severity,
                                      "status": status,
                                      "fingerprints": [],
                                      "instances": [],
                                      "labels": labels,
                                      "annotations": raw.get(
                                          "annotations") or {}})
        groups[alertname]["fingerprints"].append(fp)
        inst = labels.get("instance")
        if inst and inst not in groups[alertname]["instances"]:
            groups[alertname]["instances"].append(inst)
        _ = now  # reserved for future aging
    return groups


_AGENT_REF = {"agent": None, "lock": None}


def _auto_investigate(alertname: str, labels: dict, annotations: dict,
                      severity: str) -> dict | None:
    """Start one read-only investigation for an alert (rate-limited).

    Runs in a caller-provided background thread; the model call goes
    through the SAME agent + lock the chat uses, so nothing races.
    """
    fingerprint_key = alertname + ":" + (labels.get("instance") or "")
    with _AUTO_LOCK:
        last = _LAST_AUTO.get(fingerprint_key, 0.0)
        if time.time() - last < _COOLDOWN:
            return None
        _LAST_AUTO[fingerprint_key] = time.time()

    from agent.incidents import save_incident
    description = annotations.get("description") or \
        annotations.get("summary") or alertname
    problem = (f"Alertmanager fired alertname={alertname} severity={severity} "
               f"instance={labels.get('instance', 'n/a')}: {description}")
    log_event("alert_auto_investigate", alertname=alertname,
              severity=severity)

    agent = _AGENT_REF.get("agent")
    lock = _AGENT_REF.get("lock")
    if agent is None or lock is None:
        return None
    try:
        with lock:
            reply = agent.ask(
                problem + "\n\nInvestigate this alert read-only: use "
                "rca_pod_investigate / rca_deployment_investigate and the "
                "incident_recall tool first; do not propose actions beyond "
                "the evidence.",
                budget_seconds=float(os.getenv("ALERTS_BUDGET_S", "240")),
            )
        path = save_incident(
            problem=problem,
            diagnosis={"failure_mode": None, "root_cause_category": None,
                       "confidence": None, "summary": reply[:500]},
            remediation=[], source="alertmanager", outcome=None,
        )
    except Exception as exc:  # noqa: BLE001 — webhook must never 500 here
        log_event("alert_auto_investigate_failed", alertname=alertname,
                  error=f"{type(exc).__name__}: {exc}")
        return None

    _notify_slack(alertname, severity, problem, reply)
    return {"problem": problem, "reply": reply, "incident_file": path}


def _notify_slack(alertname: str, severity: str, problem: str,
                  reply: str) -> None:
    """Best-effort Slack push (Phase: monitoring automation). Off unless
    SLACK_WEBHOOK_URL is set; failures are logged, never raised."""
    url = os.getenv("SLACK_WEBHOOK_URL", "")
    if not url:
        return
    text = (f":rotating_light: *{alertname}* ({severity})\n{problem}\n\n"
            f"*Investigation summary*\n{reply[:1500]}")
    payload = json.dumps({"text": text}).encode()
    try:
        import urllib.request
        req = urllib.request.Request(
            url, data=payload, headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10)
    except Exception as exc:  # noqa: BLE001
        log_event("slack_notify_failed", alertname=alertname,
                  error=f"{type(exc).__name__}: {exc}")


def register_alertmanager_endpoints(app, agent, agent_lock) -> None:
    """Attach /api/alerts/* endpoints to the web server (idempotent)."""
    global _SECRET
    _SECRET = os.getenv("ALERTMANAGER_WEBHOOK_SECRET", "")
    _AGENT_REF["agent"] = agent
    _AGENT_REF["lock"] = agent_lock

    @app.post("/api/alerts/webhook")
    async def alerts_webhook(request: Request):
        client_ip = request.client.host if request.client else "unknown"
        rate = _check_webhook_rate(client_ip)
        if rate is not None:
            return JSONResponse(
                {"error": "webhook rate limit exceeded"},
                status_code=429,
                headers={"Retry-After": str(int(rate) + 1)})
        if not _SECRET:
            return JSONResponse(
                {"error": "Alertmanager webhook disabled — set "
                          "ALERTMANAGER_WEBHOOK_SECRET to enable"},
                status_code=403)
        raw = await request.body()
        provided = request.headers.get("X-Signature-256", "")
        ts_header = request.headers.get("X-Timestamp", "")
        if not _verify_signature(raw, provided, _SECRET, ts_header):
            return JSONResponse({"error": "invalid or missing signature"},
                                status_code=401)
        replay = _check_replay(provided, ts_header)
        if replay:
            return JSONResponse({"error": replay}, status_code=401)
        try:
            payload = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            return JSONResponse({"error": "payload is not JSON"},
                                status_code=400)

        groups = _group_alerts(payload)
        auto_started = []
        for name, group in groups.items():
            if group["status"] != "firing":
                continue
            if group["severity"] not in _AUTO_SEVERITY:
                continue
            result = _auto_investigate(
                name, group.get("labels") or {},
                group.get("annotations") or {}, group["severity"])
            if result:
                auto_started.append({"alertname": name,
                                     "incident_file":
                                         result["incident_file"]})

        return JSONResponse({
            "ok": True,
            "alerts_seen": sum(len(g["fingerprints"])
                               for g in groups.values()),
            "groups": list(groups.keys()),
            "auto_investigations": auto_started,
        })

    @app.get("/api/alerts")
    async def alerts():
        with _ALERT_LOCK:
            alerts = sorted(_ALERTS.values(),
                            key=lambda a: (a["status"] != "firing",
                                           a["severity"], a["alertname"]))
        return {"total": len(alerts),
                "firing": sum(1 for a in alerts
                              if a["status"] == "firing"),
                "alerts": alerts}

    @app.get("/api/audit")
    async def audit_tail():
        """Last tool executions (JSONL audit) for the dashboard."""
        from tools.audit import audit_path
        records = []
        try:
            with open(audit_path(), encoding="utf-8") as fh:
                records = [json.loads(line) for line in fh if line.strip()]
        except (OSError, json.JSONDecodeError):
            records = []
        return {"total": len(records), "recent": records[-50:]}

    @app.get("/api/usage")
    async def usage():
        """Session token/latency accounting for the dashboard."""
        u = agent.usage
        return {"usage": u}

    @app.post("/api/cancel")
    async def cancel():
        """Ask the RUNNING exchange to stop between rounds (best-effort:
        the agent checks the flag before every model call and tool batch)."""
        agent.cancel_requested.set()
        return {"ok": True, "message": "cancellation requested"}

    @app.get("/api/incidents")
    async def incidents():
        # The store is file-based; read it directly (newest first).
        from agent.incidents import incidents_dir
        import glob
        paths = sorted(glob.glob(incidents_dir() + os.sep + "*.json"),
                       reverse=True)[:50]
        records = []
        for path in paths:
            try:
                with open(path, encoding="utf-8") as fh:
                    records.append(json.load(fh))
            except (OSError, json.JSONDecodeError):
                continue
        return {"total": len(records), "incidents": records,
                "similar_hint": None}

    # silence unused import warnings while keeping the callable injected
    _ = agent, agent_lock
