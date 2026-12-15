"""Alertmanager integration tests: auth, dedupe, grouping, auto-RCA.

The webhook must be CLOSED by default (no secret configured → 403),
HMAC-authenticated when configured, deduplicate repeated alerts into
tracked groups, and start ONE background read-only investigation per
fingerprint per cooldown — with the model call stubbed (no network).
"""

import hashlib
import hmac
import json
import os
import tempfile
import time
import unittest

try:
    from fastapi.testclient import TestClient
    HAS_FASTAPI = True
except ImportError:            # CI agent-only install: fastapi is a webui
    HAS_FASTAPI = False        # dev dependency, not a runtime requirement


def _sign(secret: str, body: bytes, ts=None) -> str:
    import time as _time
    ts_val = repr(_time.time()) if ts is None else str(ts)
    material = body + b"\n" + ts_val.encode()
    return "sha256=" + hmac.new(secret.encode(), material,
                                hashlib.sha256).hexdigest()


def _auth_headers(secret: str, body: bytes, ts=None):
    # sub-second timestamps: two requests in the same wall-clock second
    # must produce DIFFERENT signatures (int() truncation would collide
    # them into the replay store)
    import time as _time
    ts_val = repr(_time.time()) if ts is None else str(ts)
    return {"X-Signature-256": _sign(secret, body, ts_val),
            "X-Timestamp": ts_val}


def _alertmanager_payload(alertname="AppDown", instance="10.0.0.5:8080",
                          severity="critical", fingerprint=None,
                          description="app has been down for 5m",
                          status="firing"):
    labels = {"alertname": alertname, "instance": instance,
              "severity": severity, "job": "checkout"}
    alert = {"status": status, "labels": labels,
             "annotations": {"description": description}}
    if fingerprint:
        alert["fingerprint"] = fingerprint
    return {"version": "4", "groupKey": "g1", "alerts": [alert]}


@unittest.skipUnless(HAS_FASTAPI,
                     "fastapi not installed — webui tests need the "
                     "webui dev dependencies (pip install fastapi uvicorn)")
class AlertmanagerTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="alerts-")
        self.old_env = {k: os.environ.pop(k, None)
                        for k in ("ALERTMANAGER_WEBHOOK_SECRET",
                                  "DEVOPSIQ_INCIDENTS_DIR",
                                  "ALERTS_AUTO_COOLDOWN_S",
                                  "SLACK_WEBHOOK_URL")}
        os.environ["DEVOPSIQ_INCIDENTS_DIR"] = self.dir
        import webui.webui.alertmanager as am
        import webui.webui.server as server
        self.am = am
        self.server = server
        am._ALERTS.clear()
        am._LAST_AUTO.clear()
        am._WEBHOOK_HITS.clear()     # per-IP limiter state is process-global
        am._SEEN_SIGNATURES.clear()
        am._SECRET = ""
        self.client = TestClient(server.app)
        self._old_ask = server._agent.ask
        self.auto_calls = []

        def fake_ask(problem, *a, **k):
            self.auto_calls.append(problem)
            return "RCA summary: the pod was OOMKilled; raise the limit."

        server._agent.ask = fake_ask
        self.addCleanup(self._restore)

    def _restore(self):
        self.server._agent.ask = self._old_ask
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_webhook_disabled_without_secret(self):
        r = self.client.post("/api/alerts/webhook",
                             content=b"{}", headers={"X-Signature-256": "x"})
        self.assertEqual(r.status_code, 403)
        self.assertIn("disabled", r.json()["error"])

    def test_webhook_rejects_bad_signature(self):
        os.environ["ALERTMANAGER_WEBHOOK_SECRET"] = "s3cret"
        self.am._SECRET = "s3cret"
        body = json.dumps(_alertmanager_payload()).encode()
        r = self.client.post("/api/alerts/webhook", content=body,
                             headers={"X-Signature-256": "sha256=deadbeef",
                                      "X-Timestamp": "9999999999"})
        self.assertEqual(r.status_code, 401)

    def test_webhook_accepts_valid_signature_and_auto_investigates(self):
        os.environ["ALERTMANAGER_WEBHOOK_SECRET"] = "s3cret"
        self.am._SECRET = "s3cret"
        payload = _alertmanager_payload()
        body = json.dumps(payload).encode()
        r = self.client.post("/api/alerts/webhook", content=body,
                             headers=_auth_headers("s3cret", body))
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["alerts_seen"], 1)
        self.assertEqual(len(data["auto_investigations"]), 1)
        self.assertEqual(len(self.auto_calls), 1)
        self.assertIn("AppDown", self.auto_calls[0])
        self.assertIn("read-only", self.auto_calls[0])

        # the incident landed in the store
        self.am  # noqa
        files = os.listdir(os.environ["DEVOPSIQ_INCIDENTS_DIR"])
        self.assertTrue(any(f.startswith("incident-") for f in files))

        # GET /api/alerts tracks the grouped alert
        r = self.client.get("/api/alerts")
        data = r.json()
        self.assertEqual(data["firing"], 1)
        alert = data["alerts"][0]
        self.assertEqual(alert["alertname"], "AppDown")
        self.assertEqual(alert["instances"], ["10.0.0.5:8080"])

    def test_duplicate_alerts_dedupe_into_one_group(self):
        os.environ["ALERTMANAGER_WEBHOOK_SECRET"] = "s3cret"
        self.am._SECRET = "s3cret"
        for _ in range(3):
            body = json.dumps(
                _alertmanager_payload(fingerprint="fp-1")).encode()
            self.client.post("/api/alerts/webhook", content=body,
                             headers=_auth_headers("s3cret", body))
        data = self.client.get("/api/alerts").json()
        self.assertEqual(data["total"], 1)          # ONE tracked alert
        self.assertEqual(data["alerts"][0]["count"], 3)  # seen 3 times

    def test_cooldown_prevents_investigation_stampede(self):
        os.environ["ALERTMANAGER_WEBHOOK_SECRET"] = "s3cret"
        self.am._SECRET = "s3cret"
        body = json.dumps(
            _alertmanager_payload(fingerprint="fp-cd")).encode()
        headers = _auth_headers("s3cret", body)
        r1 = self.client.post("/api/alerts/webhook", content=body,
                              headers=headers)
        self.assertEqual(len(r1.json()["auto_investigations"]), 1)
        body2 = json.dumps(_alertmanager_payload(fingerprint="fp-cd")).encode()
        r2 = self.client.post("/api/alerts/webhook", content=body2,
                              headers=_auth_headers("s3cret", body2))
        self.assertEqual(len(r2.json()["auto_investigations"]), 0,
                         "cooldown must suppress the second run")
        self.assertEqual(len(self.auto_calls), 1)

    def test_warning_severity_not_auto_investigated_by_default(self):
        os.environ["ALERTMANAGER_WEBHOOK_SECRET"] = "s3cret"
        self.am._SECRET = "s3cret"
        body = json.dumps(_alertmanager_payload(severity="warning",
                                                fingerprint="fp-w")).encode()
        r = self.client.post("/api/alerts/webhook", content=body,
                             headers=_auth_headers("s3cret", body))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["auto_investigations"], [])
        self.assertEqual(self.client.get("/api/alerts").json()["firing"], 1)

    def test_resolved_alerts_do_not_trigger(self):
        os.environ["ALERTMANAGER_WEBHOOK_SECRET"] = "s3cret"
        self.am._SECRET = "s3cret"
        body = json.dumps(_alertmanager_payload(status="resolved",
                                                fingerprint="fp-r")).encode()
        r = self.client.post("/api/alerts/webhook", content=body,
                             headers=_auth_headers("s3cret", body))
        self.assertEqual(r.json()["auto_investigations"], [])

    def test_replayed_request_rejected(self):
        os.environ["ALERTMANAGER_WEBHOOK_SECRET"] = "s3cret"
        self.am._SECRET = "s3cret"
        body = json.dumps(_alertmanager_payload(fingerprint="fp-rep")).encode()
        headers = _auth_headers("s3cret", body)
        r1 = self.client.post("/api/alerts/webhook", content=body,
                              headers=headers)
        self.assertEqual(r1.status_code, 200)
        r2 = self.client.post("/api/alerts/webhook", content=body,
                              headers=headers)  # identical replay
        self.assertEqual(r2.status_code, 401)
        self.assertIn("replayed", r2.json()["error"])

    def test_stale_timestamp_rejected(self):
        os.environ["ALERTMANAGER_WEBHOOK_SECRET"] = "s3cret"
        self.am._SECRET = "s3cret"
        body = json.dumps(_alertmanager_payload(fingerprint="fp-old")).encode()
        old_ts = time.time() - 3600  # an hour old
        r = self.client.post("/api/alerts/webhook", content=body,
                             headers=_auth_headers("s3cret", body, ts=old_ts))
        self.assertEqual(r.status_code, 401)
        self.assertIn("window", r.json()["error"])

    def test_webhook_rate_limit_bites(self):
        os.environ["ALERTMANAGER_WEBHOOK_SECRET"] = "s3cret"
        self.am._SECRET = "s3cret"
        got_429 = False
        for i in range(35):
            body = json.dumps(_alertmanager_payload(
                fingerprint=f"fp-rl-{i}")).encode()
            r = self.client.post("/api/alerts/webhook", content=body,
                                 headers=_auth_headers("s3cret", body))
            if r.status_code == 429:
                got_429 = True
                break
        self.assertTrue(got_429, "the per-IP webhook limiter must engage")

    def test_security_headers_on_every_response(self):
        r = self.client.get("/")
        self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")
        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(r.headers.get("Referrer-Policy"), "no-referrer")

    def test_incidents_endpoint_lists_history(self):
        from agent.incidents import save_incident
        save_incident("manual incident for the endpoint test",
                      diagnosis={"root_cause_category": "OOMKilled"})
        data = self.client.get("/api/incidents").json()
        self.assertGreaterEqual(data["total"], 1)
        self.assertIn("incidents", data)


if __name__ == "__main__":
    unittest.main()
