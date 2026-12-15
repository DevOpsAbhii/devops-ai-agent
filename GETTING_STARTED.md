# Getting started with devopsiq

This guide takes you from nothing to your first AI-run investigation in
about five minutes. Every command is copy-pasteable, and none of them
needs an API key, an account, or a credit card — the model backend is
already set up for you.

---

## 1. What is this?

`devopsiq` is an AI agent that investigates real DevOps problems on your
machine. You describe a problem; it gathers evidence by running real,
read-only tools (Kubernetes, Docker, systemd, Terraform, git/GitHub,
cloud CLIs, monitoring endpoints), tracks hypotheses, and ends with a
root cause, recommended fixes, and verification steps.

**It cannot change anything.** Every command it runs is a fixed,
read-only, allowlisted template — there is no delete, restart, apply, or
exec anywhere in the agent, by construction.

---

## 2. What you need

One of the following — that's all:

| Route | Needs |
| --- | --- |
| **pipx / pip** (recommended) | Python 3.10 or newer |
| **Docker** | Docker only (no Python — the image bundles kubectl, helm, gh, trivy, git, curl) |

> **No API key. No `.env` file. No signup.** The agent ships pointed at a
> hosted gateway that holds the model key server-side. Install and ask.

---

## 3. Install

### Route A — pipx (recommended)

```bash
pipx install devopsiq
```

If you don't have pipx yet: `pip install pipx`, then re-run the command
above (or `pip install devopsiq` if you prefer plain pip).

### Route B — Docker (no Python needed)

```bash
docker run --rm -it ghcr.io/devopsabhii/devops-ai-agent
```

This bundles the common DevOps CLIs. To let the agent see **your**
Kubernetes cluster and Docker daemon, mount them (see section 7).

### Route C — from source (developers)

```bash
git clone https://github.com/DevOpsAbhii/devops-ai-agent.git
cd devops-ai-agent
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python main.py        # same app, run from source
```

Check it worked:

```bash
devopsiq /report
```

Expected: `(no investigation recorded)` — that means the install is good.
(This command never touches the model, so it works on any install.)

---

## 4. Your first investigation (60 seconds)

Start the interactive chat:

```bash
devopsiq
```

You'll see a short greeting, then a `You:` prompt:

```
I am DevOpsAI Agent, created by DevOpsAbhii for this purpose — DevOps troubleshooting and investigation.
Ask me anything (devops mode — /mode to switch domain, /help for commands, 'exit' to quit).
```

Now ask something real about **your** machine. Safe first questions that
work everywhere:

```
You: what's eating memory on this host right now?
You: which services failed on this system recently?
You: summarize the health of this machine: disk, memory, top processes.
```

The agent will call real tools (you'll see the evidence it gathered),
reason about it, and end with facts → root cause → recommended fixes →
verification steps. Type `exit` to leave.

### 4.1 Prefer a browser? Run the web UI

The same agent also runs as a local web app — streaming chat, live
tool-activity pills, an investigation panel (hypotheses/verdicts/root
cause), and Approve/Deny buttons for the (future) approval gate:

```bash
git clone https://github.com/DevOpsAbhii/devops-ai-agent.git
cd devops-ai-agent
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt fastapi uvicorn
.venv/bin/python webui/run.py
```

Then open **http://127.0.0.1:8642**. It binds to your machine only, on
purpose — it runs the agent's read-only tools locally (see
`webui/README.md`). The `pipx`/Docker CLI routes above work unchanged;
both share the same saved conversations and records.

---

## 5. One-shot mode (for scripts, cron, CI)

Pass the problem as the first argument — one answer, one exit code:

```bash
devopsiq "why is my docker container checkout exiting repeatedly?"
```

| Flag | What it does |
| --- | --- |
| `--json` | Prints the tracked investigation as ONE valid JSON document (for pipelines) |
| `--out report.json` | Also writes that JSON to an exact path |
| `--resume` | Continues the newest saved conversation |
| `--model NAME` | Uses a different model for this run |
| `--mode NAME` | Picks the domain for this run: `devops` (default), `system`, or `general` |

Exit code `0` = completed, `1` = setup/API error — safe to script around:

```bash
devopsiq --json --out report.json "check for anomalies" && echo "report ready"
```

---

## 6. Commands worth knowing

Type these inside the chat (they never reach the model):

| Command | What it does |
| --- | --- |
| `/investigate <problem>` | Open a formal, tracked investigation |
| `/investigation` | Show live hypotheses/evidence |
| `/investigations` | List saved investigation records |
| `/report` | Show the canonical report of the current investigation |
| `/endinvestigation` | Clear the active record |
| `/conversations` / `/newchat` | List / clear saved chats |
| `/model [<name>]` | Show or change the model (e.g. `/model glm-5.3-flash`) |
| `/approvals` | Show the mutating-action approval audit (nothing ships yet) |

**Mode gates** — one of three domains is active at any time; switching is
instant and your conversation carries over:

| Gate | When to use | Tools |
| --- | --- | --- |
| `/devops` (default) | Infrastructure & application problems — Kubernetes, Docker, Terraform, CI/CD, cloud, monitoring | All of them |
| `/system` | Windows + Linux host administration — services, processes, disks, logs, drivers | Host diagnostics only |
| `/general` | Everything else — ordinary questions, explanations, writing, coding help | **None** (pure conversation) |

`/mode` shows the current gate and lists all three. In `/general` the model
receives zero tool schemas, so nothing you ask there can touch your machine —
it is the safest gate for everyday questions.

---

## 7. Investigating real infrastructure

The agent runs the CLIs installed on **your** machine. Install only what
you need — a missing CLI produces that tool's honest error, never a crash:

| To investigate… | Install / provide |
| --- | --- |
| Kubernetes | `kubectl` with a working `~/.kube/config` |
| Docker | `docker` (daemon running) |
| Linux services | nothing — systemd/journalctl are usually already there |
| GitHub PRs / Actions | `gh` + `gh auth login` |
| Terraform | `terraform` (run from an initialized directory) |
| Cloud (AWS/GCP/Azure) | `aws` / `gcloud` / `az` — configured |
| Prometheus / Loki / Grafana | set `PROMETHEUS_URL` / `LOKI_URL` / `GRAFANA_URL` |

**Docker route:** give the container read access to your cluster/daemon:

```bash
docker run --rm -it \
  -v "$HOME/.kube:/home/agent/.kube:ro" \
  -v /var/run/docker.sock:/var/run/docker.sock \
  ghcr.io/devopsabhii/devops-ai-agent "why is my pod crash-looping?"
```

(`:ro` = read-only. The agent only reads, but least privilege is still
the right habit.)

---

## 8. Optional settings (skip this section if everything works)

Create a `.env` file only if you want to change something:

```bash
cp .env.example .env    # source installs; for pipx/pip use shell env vars
```

| Setting | When you'd use it |
| --- | --- |
| `MODELGO_MODEL=glm-5.3-flash` | Try a cheaper/faster model |
| `MODELGO_BASE_URL=http://localhost:11434/v1` + `MODELGO_MODEL=<ollama-model>` | Fully offline with [Ollama](https://ollama.com) — no cloud at all |
| `MODELGO_API_KEY=sk-...` | Power users with their own ModelGo account (bypasses the hosted gateway; your billing) |

---

## 9. When something doesn't work

| Symptom | Meaning | Fix |
| --- | --- | --- |
| `kubectl: command not found` (or any CLI) | That domain's CLI isn't installed | Install it, or ignore — other domains still work |
| `connection to the server localhost:8080 was refused` | No Kubernetes cluster configured | Point `~/.kube/config` at a cluster first |
| `[error] Rate limit hit` | Too many requests from one machine | Wait a minute and retry |
| `[error] The API key was rejected (HTTP 401)` | The hosted gateway rotated its client token | Update devopsiq: `pipx upgrade devopsiq` |
| `[setup] No model backend configured` | You are running a self-built copy without the gateway URL | Set `MODELGO_BASE_URL`, or `pipx install devopsiq` for the prebuilt one |

Still stuck? [Open a testing-feedback
issue](https://github.com/DevOpsAbhii/devops-ai-agent/issues/new?template=feedback.yml)
— paste error messages exactly as they appeared.

---

## 10. Where your data goes

- Tool output (your machine's facts) is sent to the model backend to
  reason about — that is the product working as intended. Nothing is
  executed against your infrastructure; the agent only reads.
- Conversations and investigation records are saved **locally** in
  `~/.devops-ai-agent/` so you can resume later.
- The hosted gateway never logs request bodies; it rate-limits and
  relays, nothing more.

---

*This guide is always current for the latest release. Deeper detail —
architecture, the full read-only tool surface, embedding as a library — lives in the
[README](README.md) and [INTEGRATION.md](INTEGRATION.md).*
