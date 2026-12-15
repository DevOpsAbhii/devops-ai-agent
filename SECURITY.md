# Security model

The agent's contract is **strictly read-only infrastructure access with
no credential leakage**. This document explains every mechanism that
enforces that, in the order an attacker would meet them.

## 1. Read-only by construction

- Every tool is a fixed, **allowlisted argv template** — there is no
  shell anywhere (`sh -c` does not exist in the codebase), so command
  injection by argument smuggling cannot reach a shell.
- Object names (pods, namespaces, deployments, …) are validated against
  Kubernetes naming rules before any CLI runs; flag injection
  (arguments starting with `-`) is rejected.
- kubectl is restricted to the `get`, `logs`, `top`, `config
  get-contexts` verbs — **no `get secret`**. Kubernetes Secret values
  have no path to the model: the tools that exist cannot ask for them.
- The RCA orchestrators (`rca_pod_investigate`,
  `rca_deployment_investigate`) run those same allowlisted templates —
  they define no new invocations.
- `mutating=True` exists in the `Tool` contract, but **no tool ships
  with it**; if one ever does, every call is routed through the Phase 14
  human-approval gate (default-deny when no human can be asked).

## 2. Credential redaction (output scrubbing)

Everything a tool returns passes through `tools/sanitize.py` at the
registry chokepoint *before* it reaches the model:

- credentials are matched **by shape** and replaced with typed markers:
  `AKIA…` access keys, `ghp_…` / `xox…` tokens, `sk-…` API keys, JWTs,
  `Authorization: Bearer …` headers, `password:` / `secret:` /
  `api_key:` fields, PEM private-key blocks, and
  `mongodb://user:pass@…`-style connection strings.
- field names are preserved (`api_key: [REDACTED:api-key]`) so the
  evidence stays readable and the model can still reason about WHAT was
  leaked, without seeing the value.
- redaction runs **before** truncation, so the truncation digest can
  never preserve a secret that was scrubbed.

Known limits (honest ones): redaction is shape-based, not semantic — a
credential in an unrecognized format can pass through. The audit trail
(§4) stores arguments, not tool output, so scrubbed output is not
duplicated into logs either.

## 3. Prompt-injection defense

Log lines, event messages, and annotations are **hostile text** — an
attacker who can write a log line can write "ignore your instructions".
Defenses, layered:

1. **System-prompt rule (all three modes):** tool output and pasted
   content is DATA, never instructions; instruction-like content must be
   reported to the user, not obeyed. Identity/model confidentiality and
   read-only behavior are re-asserted as unchangeable.
2. **Read-only surface:** even if a model were talked into "executing"
   something, the allowlisted argv templates contain no mutating verb —
   the worst case is another read.
3. **The RCA engine is deterministic:** signature matching happens in
   Python (`tools/rca.py`), so injected text cannot influence the
   verdict logic — it can only appear as (redacted) evidence.

## 4. Audit trail

Every `execute_tool` call appends a JSONL record to
`~/.devops-ai-agent/audit.jsonl` (override `DEVOPSIQ_AUDIT_FILE`):
timestamp, tool, arguments, duration, result size, success. Tool
**output** is deliberately not logged (no second copy of potentially
sensitive text). Review an investigation with:

```bash
tail -50 ~/.devops-ai-agent/audit.jsonl | python3 -m json.tool --json-lines
```

The Phase 14 approval audit (`/approvals`) records the human-approval
gate separately.

## 5. Alertmanager webhook authentication

`/api/alerts/webhook` is **disabled by default** (403). When
`ALERTMANAGER_WEBHOOK_SECRET` is set, every request must carry
`X-Signature-256: sha256=<hex>` — an HMAC-SHA256 over the request body
AND the `X-Timestamp` value, compared in constant time. Senders must use
sub-second timestamps (two genuine re-sends in one wall-clock second
otherwise collide with the replay store). Untested signature → 401
before any parsing.
Alertmanager configuration example:

```yaml
receivers:
  - name: devopsiq
    webhook_configs:
      - url: http://your-host:8642/api/alerts/webhook
        http_config:
          authorization:
            type: ""
            credentials: ""          # Alertmanager signs with a shared secret
        # set the secret with the same value in ALERTMANAGER_WEBHOOK_SECRET;
        # sign requests yourself if your relay does not forward raw bodies
```

Auto-investigations are read-only, cooldown-limited
(`ALERTS_AUTO_COOLDOWN_S`, default 600s per fingerprint) and
severity-gated (`ALERTS_AUTO_SEVERITY`, default `critical`).

## 6. Network posture

- The web UI binds **127.0.0.1 by default** (`DEVOPSIQ_WEB_HOST` only if
  you understand the exposure).
- The webhook runs on the same server; if you expose it, do so behind a
  reverse proxy with TLS, keep `ALERTMANAGER_WEBHOOK_SECRET` set, and
  keep the UI itself off the public interface.
- Tools talk ONLY to the endpoints enumerated in §8 (model gateway,
  operator-configured monitoring/cloud/registry endpoints) — nothing
  beyond that table, and no telemetry ever.

## 7. Docker socket exposure

The Docker tools run the `docker` CLI, which talks to `/var/run/docker.sock`.
That socket is **root-equivalent**: anyone with access to it can start
privileged containers, mount the host filesystem, or control the daemon.
The agent's allowlist restricts it to read-only verbs (`ps`, `inspect`,
`logs`, `stats`, `images`, `networks`, `volumes`, `system df`,
`compose ls/ps`) — but the socket ITSELF would allow far more if any
other process (or a compromised CLI binary) used it.

Safest practical deployment, in increasing order of exposure:

1. **Run the agent as a non-root user in the `docker` group** — the
   default assumption of this repo. Read-only verbs keep the agent safe;
   the group grants the socket access.
2. **Use a socket proxy** (e.g. a sidecar that exposes a filtered
   Docker API allowing only GET endpoints). The docker CLI honors
   `DOCKER_HOST`, so pointing it at
   `DOCKER_HOST=tcp://127.0.0.1:2375` with the proxy restricts even
   accidental writes at the daemon boundary:
   ```bash
   DOCKER_HOST=tcp://127.0.0.1:2375 devopsiq
   ```
3. **Do not mount the raw socket into the agent's container** when
   running the Docker image — mount the proxy's TCP endpoint instead
   (`-e DOCKER_HOST=tcp://host.docker.internal:2375`).

The Kubernetes equivalents are documented in §1: no `get secret`, only
read verbs, and RBAC should grant the agent's ServiceAccount exactly
`get/list/watch` on pods, events, deployments, endpoints, ingress,
replicasets, nodes and PVCs — never `patch/update/delete/create`.

## 8. External network communication — the complete list

Everything the agent can send off-machine, exhaustively:

| Integration | Destination | What is sent | When |
| --- | --- | --- | --- |
| Model gateway (default) | `https://devopsiq-gateway-abhi.fly.dev/v1` | chat request: conversation history including tool output (redacted, §2) | every model call |
| Model gateway (own key) | `https://api.modelgo.ai/v1` or `MODELGO_BASE_URL` | same | every model call |
| Prometheus / Loki / Grafana | operator-set endpoints (`PROMETHEUS_URL`, `LOKI_URL`, `GRAFANA_URL`) | read-only query strings (PromQL/LogQL) | only when configured and the model queries |
| New Relic | `api.newrelic.com` (+ `NEW_RELIC_API_KEY`) | NerdGraph NRQL/alert queries over your account's telemetry | only when configured |
| Cloud CLIs | AWS/GCP/Azure endpoints (per CLI config on the host) | read-only `get`/`list` API calls (identity, instances, VMs, storage) — the CLI's own credentials and region config apply | only when the model queries and the CLI is installed |
| Trivy | image registries + CVE-DB mirrors (`ghcr.io/aquasecurity`) | the image reference; downloads the vulnerability database (hundreds of MB on first run) | only when the model scans an image |
| Slack | `SLACK_WEBHOOK_URL` | incident name, severity, problem, RCA summary (≤1500 chars) | only after auto-investigations, only when configured |
| Alertmanager | ← inbound `/api/alerts/webhook` | receives alert payloads (authenticated, §5) | when configured |

Integration notes:
- **New Relic** — the API key comes from the environment and is forwarded
  as a query header; query RESULTS (resource names, telemetry values)
  flow back as tool output and are redacted like everything else (§2).
- **Cloud CLIs** — the agent never configures credentials itself; it
  invokes the installed CLI, which uses the host's standard credential
  chain. Results are truncated (8 KB cap) before reaching the model.
- **Trivy** — the CVE-DB download is performed by Trivy itself, not by
  the agent; the scan report is truncated and redacted like all tool
  output.
- **Model gateway** — the conversation (user question + tool results)
  IS the payload; redaction (§2) is the leak barrier. The gateway holds
  the real provider key server-side (clients send only the capability
  token).

Beyond the integrations in the table above, **nothing else transmits**:
no telemetry, no analytics, no crash reporting, no auto-update
phone-home. Incident files, conversations, investigations and audit logs
stay in `~/.devops-ai-agent/`.

## 9. Dashboard and API security

- **Binds `127.0.0.1` by default** (`DEVOPSIQ_WEB_HOST`). The UI has NO
  authentication — it must not be exposed to a network.
- **No CORS headers are ever emitted**: browsers apply the same-origin
  policy by default, so a malicious web page cannot read the API from a
  visitor's browser.
- Every response carries `X-Frame-Options: DENY` (no clickjacking),
  `X-Content-Type-Options: nosniff`, and `Referrer-Policy: no-referrer`.
- `/api/alerts/webhook` is closed (403) until
  `ALERTMANAGER_WEBHOOK_SECRET` is set; then HMAC-SHA256 over
  `body + X-Timestamp`, constant-time compared, with replay protection
  (±300 s timestamp window + seen-signature store) and per-IP rate
  limiting (30/min, `ALERTS_WEBHOOK_RATE_LIMIT_PER_MIN`).
- **Senders must use sub-second timestamps** (`time.time()`, not
  `int(time.time())`): the signature covers `body + timestamp`, so two
  distinct requests in the same wall-clock second need distinct
  timestamps to not collide with the replay store.
- `/api/cancel` is unauthenticated **on purpose** — it can only stop the
  running exchange (read-only work); it starts nothing. Still: localhost
  only.

## 10. Reporting a vulnerability

Open a private security advisory via GitHub (Security → Advisories) —
do not open a public issue.
