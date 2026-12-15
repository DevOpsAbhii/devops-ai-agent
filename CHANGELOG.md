# Changelog

All notable changes to this project are documented in this file.
Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versions follow [SemVer](https://semver.org/). Each version is published
automatically when its `vX.Y.Z` tag is pushed (see
`.github/workflows/release.yml`): PyPI + a multi-arch Docker image.

## [Unreleased]

(none)

## [0.4.2] — 2026-12-15

### Fixed
- **Documentation counts fully synchronized and regression-gated.**
  README badge 243 → 369 (a new gate recomputes unittest discovery on
  every run and fails on drift — it caught its own 366 → 369 update
  mid-fix); the per-domain tool list rewritten from the canonical
  DOMAIN_PREFIXES taxonomy — host system (20), Kubernetes (16), RCA (2),
  Docker (10), Terraform (3), Helm (3), Argo CD (2), Istio (1), Trivy
  (1), git/GitHub (7), cloud (7), monitoring (3), New Relic (2), Ansible
  (2), investigation (3), incident intelligence (2) — sums to 84
  exactly; the audit path no longer splits across lines; SECURITY.md §5
  documents the actual webhook HMAC (body + X-Timestamp) and §6 no
  longer contradicts the §8 destination table. Four new gates: badge-
  vs-discovery, domain sums + Kubernetes count, SECURITY §5/§6/§8
  agreement, eval-count-in-prose vs the corpus.
- **CI security parity:** the release pipeline installs the webui test
  dependencies and runs the alertmanager + security suites (previously
  skipped in CI); the RCA evaluation publishes eval-report.json as an
  artifact and fails the run on regressions.
- **CI test skip fixes:** webui-dependent tests (alertmanager, gateway
  hardening) skip cleanly on the agent-only CI install instead of
  erroring — the two consecutive release failures this class caused are
  fixed for good.

## [0.4.1] — 2026-12-15

### Fixed
- **Synchronization pass:** documentation counts fully synchronized with
  the registry (84 tools / 16 domains) — stale 61/81 library references
  reworded count-free; README now reflects the 52-scenario evaluation
  suite and the ReplicaSets/Endpoints/Ingress investigation capabilities.
- **CI runs the same security tests as local dev:** the release pipeline
  installs the webui test dependencies (fastapi/uvicorn/httpx) and runs
  the alertmanager + security suites explicitly — they were previously
  skipped in CI (agent-only install), which was a blind spot.
- **Integration test for the new K8s tools:** rca_deployment_investigate
  is verified to feed Endpoints evidence into the engine (stubbed
  collectors, ServiceNoEndpoints surfaced); a regression test pins
  multi-container citations to the CRASHING container's own JSON window.
- **SECURITY.md:** the external-communication table now details New
  Relic, cloud CLIs (credential-chain behavior), and Trivy (CVE-DB
  downloads) with their data flows and truncation guarantees.

### Added
- **Investigation breadth (Kubernetes):** `k8s_replicasets` (rollout
  history — stalled rollouts show the new RS at 0 ready replicas),
  `k8s_endpoints` (the actual backends behind a Service — empty subsets
  decodes "connection refused" instantly), `k8s_ingress` (routing/TLS).
  The RCA engine gained service-no-endpoints and
  rollout-stalled-replicaset verdicts; `rca_deployment_investigate`
  collects ReplicaSets, Endpoints and Ingress alongside the Deployment.
- **Token/cost accounting:** every model response that reports usage is
  accumulated (`agent.usage`), including streaming final usage chunks
  (no request-format changes — incompatible gateways simply report 0);
  `/usage` in the CLI and a dashboard panel expose it; structured logs
  carry per-round latency and tokens.
- **Investigation cancellation:** `agent.cancel_requested` /
  `POST /api/cancel` stops the running exchange between rounds with an
  explicit error.
- **Gateway hardening** (proxy/): token rotation grace
  (`PROXY_API_TOKENS_PREVIOUS`), instant client revocation
  (`REVOKED_CLIENT_TOKENS` — constant-time checks, 401 distinguishes
  revoked from invalid without leaking token values), and a request
  body cap (`MAX_BODY_BYTES`, default 2 MiB → 413).
- **Docs accuracy gate:** tests parse the hand-written docs and FAIL
  when a tool count no longer matches the registry (the 58/61/76/81
  drift class); the PDF generators now derive counts from the registry
  at generation time.
- **Quality/security pass:** eval corpus to 52 scenarios (multi-container,
  init-container, ambiguous exit-137, SIGTERM loops, false-positive
  guards: host-level OOM events and stray taint events can no longer
  mislabel a healthy pod); engine citations are container-anchored (a
  multi-container pod can no longer cite a healthy container's
  restartCount); init-container crashes (Init:*) classify as
  CrashLoopBackOff, not Pending. Alertmanager gains replay protection
  (X-Timestamp ±300 s + seen-signature store — signatures cover body AND
  timestamp, senders must use sub-second timestamps), per-IP webhook
  rate limiting, and the timestamps-in-HMAC fix that lets Alertmanager's
  genuine re-sends deduplicate instead of being rejected as replays.
  Incident retention redacts every stored field with the tool-output
  engine; category-only recall matches are flagged as weak; unresolved
  outcomes are labeled as unverified knowledge. The web server emits
  security headers (X-Frame-Options DENY, nosniff, no-referrer).
  SECURITY.md: Docker socket exposure and DOCKER_HOST socket-proxy
  guidance, the exhaustive external-communication list, and dashboard/
  CORS security notes. 359 tests passing.

## [0.4.0] — 2026-12-14

### Added
- **Deterministic Kubernetes RCA engine** (`tools/rca.py`): a signature
  catalog covering OOMKilled, application crashes by exit code (1/126/
  127/137), liveness/readiness probe kills, Pending scheduling reasons
  (capacity/taints/affinity), PVC binding and volume attach/mount,
  NodeNotReady, and Deployment quota/rollout failures. One tool call
  (`rca_pod_investigate`) collects pod status, current AND previous
  container logs, events, the owning Deployment, PVC state and metrics
  through the existing read-only kubectl tools and returns a structured
  verdict: failure mode, root-cause category, VERBATIM evidence
  citations (grep-able in the raw kubectl output), alternative
  hypotheses (confirmed/refuted/unknown), evidence-derived confidence,
  missing-evidence reporting, and honest "unknown" verdicts instead of
  guesses. 81 tools now.
- **RCA evaluation framework** (`eval/`): 37 committed scenarios (7
  signature families + healthy/unknown controls), a harness measuring
  failure-mode accuracy, root-cause accuracy, confidence honesty,
  evidence relevance (anti-hallucination: every citation must exist
  verbatim in the evidence) and runtime — wired into the regression
  suite. Current: 37/37 at 100%.
- **Security hardening**: secret redaction on the tool-output path
  (`tools/sanitize.py` — API keys, tokens, JWTs, passwords, private
  keys, connection strings → typed markers, field names preserved);
  JSONL audit trail for EVERY tool execution
  (`~/.devops-ai-agent/audit.jsonl`, `DEVOPSIQ_AUDIT_FILE`); an
  UNTRUSTED CONTENT rule in all three system prompts (tool output and
  pasted text is data, never instructions); RCA tools validate names
  up front. SECURITY.md documents the full model. No tool reads
  Kubernetes Secret values (tested).
- **Reliability**: model-batched tool calls execute IN PARALLEL
  (results kept in the model's original order); an execution budget
  (`DEVOPSIQ_BUDGET_SECONDS` / `ask(budget_seconds=…)`) bounds
  worst-case latency with an explicit, catchable error; opt-in
  structured logging (`DEVOPSIQ_LOG=json` → JSON events on stderr,
  investigation-traceable).
- **Incident intelligence**: concluded investigations auto-store as
  structured incidents (root cause, remediation, outcome);
  `incident_recall` / `incident_list` tools bring similar past
  incidents into new RCAs (category-dominant similarity ranking); RCA
  output includes matching history automatically; outcomes
  (resolved/partial/unresolved) are tracked.
- **Alertmanager integration** (`webui/`): HMAC-SHA256-authenticated
  webhook (closed by default), alert deduplication by fingerprint and
  grouping by alertname, cooldown-limited auto-investigations for
  firing critical alerts in a background thread (the webhook answers
  202 immediately), structured incident reports, optional Slack push
  (`SLACK_WEBHOOK_URL`), plus `/api/alerts`, `/api/incidents` and
  `/api/audit` endpoints.
- **Dashboard**: the web UI panel now tracks firing/resolved alerts,
  incident history with outcomes, and recent tool runs (name, duration,
  result) live, alongside the existing investigation tracker.
- **Documentation**: SECURITY.md (full security model),
  TROUBLESHOOTING.md (every failure we hit and its fix), README feature
  list updated to 81 tools.

7 new test files; 324 → 332 tests passing (56 added this drop:
37 eval scenarios as regression cases + engine contract, security,
reliability, incident and alertmanager suites).

## [0.3.3] — 2026-12-11

### Added
- **`/general` mode: a third gate, for everything else.** Alongside
  `/devops` (infrastructure investigation, all tools) and `/system`
  (Windows + Linux host administration, host tools only), the agent now
  has `/general` — ordinary questions, explanations, writing and coding
  help. It sends ZERO tool schemas (an empty prefix list in the mode
  registry), so nothing in this mode can touch the host — the
  everything-else gate is also the safest one. The new
  `GENERAL_MODE_PROMPT` (agent/prompts.py) carries the same
  non-negotiable rules the tests assert in every prompt (evidence before
  claims, identity/model confidentiality, read-only guarantee) plus
  general-mode specifics: never pretend to run or check anything,
  point infrastructure questions back at `/devops` and host questions
  at `/system`, and match the user's language and level. Works in the
  REPL, one-shot (`--mode general`), and the web UI; `/mode` lists all
  three gates.

## [0.3.2] — 2026-12-11

### Fixed
- **Web UI answers no longer render as one glued wall of text.** The
  markdown renderer existed but was never called — streamed text went
  straight into a text node, so `##` headings, `**bold**` and backticks
  displayed literally and tool narrations ("✓ system_infoWe're on a
  Linux…") fused with the next sentence. The renderer is now wired into
  the streaming path (accumulated text, re-rendered per delta, in a
  dedicated content layer so tool pills and approval cards are
  untouched), and it recovers line structure even from a single-line
  answer: headings, bullets, numbered items and fenced code start on
  their own lines, shell commands inside fences split at `#` comments
  and colons, tool narrations break free of the sentence glued to the
  tool name, and long prose re-flows one sentence per line. A paragraph
  break is inserted between tool calls so segments stop fusing.

### Changed
- **Web UI redesigned: messenger-style chat over a glass theme.** Rows
  are messenger-like — user questions on the right with a "you" avatar,
  agent answers on the left with an "ai" avatar, bubble tails and a
  pop-in animation; system notices ("new conversation") become centered
  chips. The whole chrome is glassmorphism: an aurora backdrop of
  blurred teal/indigo/cyan orbs behind a frosted header, composer and
  investigation panel (backdrop blur + saturate), translucent bubbles
  with rim highlights and soft elevation, teal-to-indigo gradient
  accents, a composer that glows on focus, and full-width layout (the
  860px column cap is gone; bubbles cap at 76% for readability).
  Responsive under 820px. Verified with headless-Chrome screenshots of
  a replayed exchange (tools + markdown wall + /report); the 276-test
  suite is unchanged.

## [0.3.1] — 2026-12-11

### Added
- **Thinking indicator: no more dead silence while the agent works.**
  Both front ends now show live feedback in the gap between sending a
  message and the first output — model first-token latency, tool runs,
  and reasoning over results included. Web UI: a "Thinking" bubble with
  animated dots appears the moment Send is hit, hides when text streams
  or a tool pill shows, returns while the model digests tool results and
  after an approval is answered. Terminal: a braille spinner fills the
  `Agent: ` line (`Agent: ⠹ thinking…`), swapping to the running tool's
  name (`⠦ docker_ps…`) — the label repaints on tool start so fast tools
  still show; the spinner hands the line back untouched on the first
  streamed token, pauses for the Phase 14 approval gate (the
  `Approve? [y/N]` prompt is never garbled) and keeps ticking through
  model retries. Interactive one-shot runs show the same spinner on
  stderr so piped stdout stays machine-clean for scripts. Everything is
  TTY-gated: pipes, tests and CI keep byte-identical output (276 tests
  unchanged). Built entirely on the seams the web UI already bridges
  (`agent.agent._emit`, `agent.agent.execute_tool`) — the agent core is
  untouched.

## [0.3.0] — 2026-12-08

### Added
- **System mode: logs and drivers, end to end.** The `/system` gate now
  answers "check all the system logs", "driver status", and "are any
  drivers outdated / updates available" on BOTH operating systems. Linux:
  `sys_logs` (whole-system journalctl tail with an allowlisted priority
  filter — emerg..debug), `sys_dmesg` (kernel ring buffer — where drivers
  and hardware report), `sys_updates` (pending package updates via
  apt/dnf/yum/zypper/pacman, probed in that order, listing only —
  kernel/firmware/microcode entries are the Linux driver-update story;
  dnf's exit-code-100 quirk is documented in the tool description).
  Windows: `win_drivers` (Win32_PnPSignedDriver, oldest DriverDate first
  so stale drivers surface), `win_driver_status` (Win32_PnPEntity devices
  in error, explicit all-healthy line), `win_driver_updates` (Windows
  Update COM search for pending DRIVER updates — a search, never an
  install; 180s bound). The system-mode prompt gains a LOGS AND DRIVERS
  section pinning the exact workflow per question. Registry 70 → 76
  tools (20 active in system mode).

## [0.2.0] — 2026-12-08

### Added
- **Modes: `/devops` and `/system` domain gates.** The agent's surface is
  now gated by mode. `/devops` (the default) is exactly the previous
  behavior: all tools, the formal investigation loop. `/system` switches
  to Windows + Linux host administration — services, processes, memory,
  disks, ports, event logs, OS facts — with ONLY the host-diagnostics
  tools offered to the model (9 new tools: `sys_disk_usage`,
  `sys_top_memory` on Linux; `win_services`, `win_processes`, `win_disks`,
  `win_events`, `win_network`, `win_os_info`, `win_updates` as read-only
  PowerShell one-liners with validated inputs, resolved via `powershell`
  or `pwsh`, failing honestly where PowerShell is missing). A mode swaps
  both the system prompt (`agent/prompts.py`: `SYSTEM_MODE_PROMPT`, with
  the non-negotiable rules — evidence-first, read-only, identity —
  asserted by tests in BOTH prompts) and the tool schemas sent per call,
  which also cuts tokens (14 schemas instead of 70 in system mode).
  `/mode` lists and switches; `--mode system` sets the domain for one-shot
  runs. Conversations persist across switches (the system slot is swapped
  in place); investigations remain devops-only by design. Registry grows
  61 → 70 tools.
- **Identity guard** (released in 0.1.9, unchanged): model-identity
  questions are answered deterministically in every mode.

## [0.1.9] — 2026-12-08

### Added
- **Identity guard: the agent no longer discusses what it runs on.** Two
  layers. First, a deterministic guard (`agent/identity.py`) intercepts
  model-identity questions ("what model are you running on", "which llm do
  you use", "who created you", "are you GPT-5/Claude/…") inside `ask()`
  BEFORE they reach the backend — one fixed canned reply ("I'm DevOpsAI
  Agent, created by DevOpsAbhii — a DevOps troubleshooting and
  investigation assistant. I don't discuss the model I run on; ask me
  about your infrastructure instead."), no API call, works in model-less
  mode, identical across REPL, one-shot, and web UI. Matching is
  conservative: messages over 100 chars (investigations) skip it, and
  DevOps questions that merely contain the word "model" ("deploy a model
  on GPU nodes") pass through untouched. Second, a system-prompt rule
  (IDENTITY AND MODEL CONFIDENTIALITY) tells the model to treat its
  model/provider/backend as secret for indirect probes the regex cannot
  catch, answering with the same canned line. Streaming callers get the
  canned reply via `_emit` (they print what arrives, not the return
  value); the exchange still lands in history so follow-ups have context.
  New offline suite `tests/test_identity.py` (7 tests + 27 subtests),
  including a prompt assertion so the rule can't silently vanish from a
  future prompt edit.

## [0.1.8] — 2026-12-08

### Changed
- **REPL: two-line greeting replaces the startup banner.** `devopsiq`
  now opens with "I am DevOpsAI Agent, created by DevOpsAbhii for this
  purpose — DevOps troubleshooting and investigation." and one hint
  line, instead of printing the model / backend / store / chats / full
  tools list / commands / one-shot usage block. All of that moved to a
  new `/help` command (alias `/?`); `/model` still shows model and
  backend on demand, the `[setup]` diagnostics still print when no
  backend is configured, and the conversation-restored notice is
  shortened to a single line. Nothing functional was removed.

### Fixed
- **Gateway: relay decoded response bytes.** When ModelGo answered
  gzip-compressed (SDK clients offer gzip; curl does not), the gateway
  forwarded the compressed bytes while stripping the `content-encoding`
  header — the client's httpx then failed its UTF-8 decode (`0x8b` at
  byte 1). Caught by the post-release PyPI smoke test with a real
  question; the published package itself was never affected (server-side
  only). The gateway now streams `aiter_bytes()` and pins the upstream
  `Accept-Encoding` to encodings it can decode; a new offline test proves
  a gzip upstream body arrives decoded with no content-encoding header.

## [0.1.7] — 2026-12-07

### Added
- **Zero-setup model gateway (Phase 15)**: users no longer configure any
  API key. A new `proxy/` service — a small OpenAI-compatible FastAPI
  gateway — holds the single real ModelGo key server-side, injects it
  upstream (`api.modelgo.ai/v1`), rate-limits per client (429 + a
  Retry-After header, which the agent's retry logic already honors), and
  streams SSE answers straight back. The shipped agent sends a
  non-secret capability token (`CLIENT_TOKEN`) that the gateway can
  rotate/revoke independently; the real key never leaves the gateway host
  and nothing about a request body is logged. `pip install devopsiq` and
  the Docker image become zero-setup once `DEFAULT_PROXY_URL` in
  `agent/agent.py` points at the deployed gateway.

### Changed
- **Backend swap: OpenRouter → ModelGo.** The OpenAI-compatible client is
  unchanged; only the endpoint moved. Env vars renamed: `OPENROUTER_API_KEY`
  → `MODELGO_API_KEY` (now **optional** — set it to call ModelGo directly
  and bypass the gateway), `OPENROUTER_BASE_URL` → `MODELGO_BASE_URL`
  (endpoint override: a self-run gateway or an offline Ollama),
  `OPENROUTER_MODEL` → `MODELGO_MODEL`. "Model-less mode" now means "no
  backend configured at all" (gateway URL not deployed and no personal key)
  instead of "no key"; the model ladder (`--model` > config.json >
  `MODELGO_MODEL` > default) is unchanged.
- Tests: new `test_proxy.py` (7 — key injection + body relay verbatim,
  upstream error pass-through, streamed SSE relay, 502 without a server
  key, client-token enforcement, 429 rate limit with Retry-After; needs
  fastapi from `proxy/requirements.txt`, skips without it) and 4 reworked
  keyless tests (keyless client via a proxy URL, personal key targets
  ModelGo direct). Suite: 234 → 243, green.
- Docs: README sections 3/4 rewritten (gateway + ModelGo), install and env
  sections now zero-setup, architecture diagram and module map gain the
  `proxy/` row, roadmap gains Phase 15, limitations note the gateway
  dependency. INTEGRATION.md: env-var reference, CI example without model
  secrets, Docker commands. `.env.example`, the user guide PDF source, the
  release guide smoke tests, and the feedback issue template updated.

## [0.1.6] — 2026-09-27

### Added
- **Region-scoped cloud resources (Phase 13)**: three more read-only tools
  (58 → 61) answering "what compute runs here" — `aws_ec2_instances` (EC2
  in one region, with a `--query` projection: id, type, state, AZ, private
  IP, Name tag), `gcloud_compute_instances` (one GCP zone: name, machine
  type, internal IP, status), and `az_vm_list` (one Azure resource group
  with power state). The single model-chosen argument per tool
  (region/zone/group name) is validated against a strict
  lowercase-alphanumeric-and-dash pattern before any CLI runs, so
  flag-value injection is impossible; read-only verbs only; 30s timeout
  like the other cloud tools.
- **Human-approval gate (Phase 14)**: the scaffolding behind the README's
  long-standing promise that any future mutating capability arrives only
  behind an explicit gate. `Tool` gains a `mutating` flag (default
  False); `execute_tool()` routes every mutating call through
  `tools/approval.py` before its executor runs — the REPL asks the human
  at the terminal (y/N prompt showing the exact action), one-shot mode
  and non-interactive pipes auto-deny (default-deny is the point), one
  approval covers identical (tool, action) pairs for the session, and a
  different action re-asks. Every decision lands in a session audit
  (`/approvals` command; `/approvals reset` forgets session approvals)
  plus a best-effort JSONL trail next to the investigation store.
  Denial is a plain tool error — the conversation loop stays alive. No
  mutating tool ships yet; none can now bypass the gate.
- Tests: `test_phase13.py` (10 — argv shapes, required args, injection
  refusal without invoking the CLI, registry) and `test_phase14.py` (13 —
  default-deny, y/n flow, session memory, reset, audit ring, read-only
  bypass proof). Suite: 211 → 234, green.

### Changed
- README: tool table rows, architecture table, command table
  (`/approvals`), limitations (cloud-resources scope, gate armed),
  roadmap Phases 13/14, tool count 58 → 61, tests badge. Docs PDF roadmap
  and limitations updated.

## [0.1.5] — 2026-09-27

### Added
- **Conversation persistence (Phase 11)**: the chat itself now survives CLI
  exits. Every exchange is auto-saved to
  `~/.devops-ai-agent/conversations/` (`AGENT_CHAT_DIR` overrides) — one
  JSON file per conversation, atomic in-place writes, linked to the
  investigation file that was active while it was written. At startup
  (REPL and one-shot `--resume`) the newest open conversation replays into
  the model's context and its linked investigation reloads — the user
  continues where they left off instead of re-explaining the problem.
  History prunes at user-turn boundaries (system prompt + newest 40
  turns), so a tool exchange is never split and the replayed token load
  stays bounded. New commands: `/conversations` (list saved chats) and
  `/newchat` (clear history and close the copy; an active investigation is
  untouched). With no open conversation, restore falls back to the Phase 7
  behavior (newest in-progress investigation only). Best-effort like
  Phase 7: an unwritable directory degrades to a note, never an error.
- **REPL streaming (Phase 12)**: the agent's answer appears in the
  terminal as the model writes it instead of after the full response.
  `agent.ask(..., stream=True)` streams the model call; streamed text
  deltas print live and streamed tool-call fragments reassemble (by
  index) into the same message shape the loop already reads — tool use,
  history, persistence, and one-shot mode are byte-for-byte unchanged.
  One-shot mode stays buffered for clean pipeline stdout. Retries cover
  the connect/auth phase; a mid-stream drop surfaces as an error (a
  partially streamed answer cannot be replayed cleanly).
- **Release guard**: the release workflow's test job now verifies the
  pushed tag matches pyproject.toml's version before running anything —
  a mismatched tag fails fast with a clear error and publishes nothing.
- Tests: `test_phase11.py` (11 — store round-trip, closing, pruning,
  linked-investigation restore, `/conversations`, `/newchat`, one-shot
  `--resume`) and `test_phase12.py` (8 — text/tool-fragment reassembly,
  interleaved parallel calls, keep-alive chunks, stream-flag plumbing).
  Suite: 181 → 211, green.

### Changed
- README: Phases 11/12 sections, command table, env vars, limitations
  updated; roadmap "Later" list shrinks (streaming and conversation
  persistence are done). INTEGRATION.md: `--resume`, `AGENT_CHAT_DIR`,
  slash-command rows. Docs PDF roadmap and limitations updated.

## [0.1.4] — 2026-09-27

### Changed
- Documentation only: the CHANGELOG gained this 0.1.3 entry. No code
  changes.

## [0.1.3] — 2026-09-27

### Changed
- Documentation only: feedback-only GitHub issue templates, release
  playbook updated (github-release job, v0.1.2→0.1.3 flow), INTEGRATION.md
  documents `--model`, `AGENT_CONFIG_FILE`, and the retry behavior.
  No code changes.

## [0.1.2] — 2026-09-26

### Added
- **Model choice ladder**: the model is now set by precedence — `--model`
  flag (one run) > `~/.devops-ai-agent/config.json` (saved via the new
  `/model <name>` REPL command) > `OPENROUTER_MODEL` env > built-in
  default. `/model` alone shows the active model and the config path.
  New `agent/config.py` reads the config file tolerantly (missing or
  corrupt → defaults, never a crash); `AGENT_CONFIG_FILE` overrides the
  path for tests.
- **Retries on transient model failures**: timeouts, connection errors,
  429 rate limits, and server-side 5xx are retried up to 3 times with
  exponential backoff (2s → 4s → 8s + jitter); a 429's `Retry-After`
  header wins when present (clamped 1–60s). A rejected key (401) and
  other client 4xx fail immediately — retrying cannot fix them. The retry
  lives in `DevOpsAgent._call_model()` around the single model-call
  chokepoint; no other behavior changed.
- Tests: `ModelChoiceTests` (4) and `RetryTests` (8) — config round-trip,
  precedence ladder, `/model` show/save, `--model` parsing, and offline
  retry classification (connection errors retried then succeed, 429
  honors Retry-After, 401/400 fail fast, retries exhaust loudly).
  Suite: 169 → 181, green.

### Changed
- README: model-precedence section, `/model` in the command table, one-shot
  examples, roadmap entry marked done; tests badge 169 → 181.

## [0.1.1] — 2026-09-26

### Added
- **Model-less mode**: the agent no longer requires an API key to start.
  Record commands (`/report`, `/investigations`, `/investigate`) and the
  entire 58-tool layer work with no key configured; only model questions
  exit 1 with the setup message. The REPL starts keyless with a `[setup]`
  notice. (`DevOpsAgent` builds with `client=None` and surfaces the error
  lazily at the single chat chokepoint.)
- **Model choice documented**: `OPENROUTER_MODEL` accepts any OpenRouter
  model; `OPENROUTER_BASE_URL` points the same client at any
  OpenAI-compatible endpoint — including a local Ollama for a free,
  offline agent.
- Tests: `KeylessTests` (5) — construction without a key, placeholder-key
  laziness, loud question failure, keyless one-shot slash command,
  keyless question exit 1. Suite: 164 → 169, green.

### Changed
- README: "Your model, your choice" and "No API key?" sections;
  limitations/roadmap refreshed.

## [0.1.0] — 2026-09-26

First published release. The complete project through Phase 10:

### Added
- **Agent core (Phases 1–4)**: OpenRouter-backed conversation with GLM 5.3
  (`z-ai/glm-5.3`), a hand-rolled tool-use loop (`_complete()` as the
  single model-call chokepoint), and a first-class investigation record —
  hypotheses, evidence, verdicts, structured report with root cause,
  remediation, verification, confidence.
- **58 read-only tools across 15 domains (Phases 2, 5, 8, 9)**: host
  facts, Kubernetes (12), Linux system (4), Docker + Compose (10),
  Terraform (3), Helm (3), Argo CD (2), Istio (1), Trivy (1), git/GitHub +
  Actions (7), cloud identity (4), monitoring (3), New Relic (2),
  Ansible (2), plus 3 investigation meta-tools. Read-only by
  construction: fixed argv templates, per-domain name validation, no
  shell, pinned flags, 8,000-char output truncation.
- **Automation surface (Phases 6–7)**: one-shot CLI with exit codes,
  structured `--json` export (`--out`, `--store-dir`, `--resume`),
  persistent investigation records (auto-save, atomic writes, REPL
  auto-resume).
- **Distribution (Phase 10)**: the `devopsiq` package on PyPI (console
  command `devopsiq`, MIT) and the prebuilt multi-arch GHCR image
  (`ghcr.io/devopsabhii/devops-ai-agent`), cut by a tag-driven release
  workflow with an offline test gate and PyPI Trusted Publishing.
- **Offline test suite**: 164 tests, no network, no API key; stub CLIs
  prove exact argv construction.
