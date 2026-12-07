# devopsiq-web — a browser UI for the DevOps AI agent

A separate build that adds a **chat UI in your browser** to devopsiq,
without changing a line of the CLI or the `devopsiq` package. Same agent,
same 61 read-only tools running on **your** machine, same hosted gateway —
zero API key configuration, like the CLI.

```
Browser ──► devopsiq-web (localhost:8642) ──► the untouched devopsiq agent
                                                  │  runs read-only tools HERE
                                                  ▼
                                             hosted gateway → ModelGo
```

What the UI adds over the terminal: streaming replies as the model writes,
live tool-activity pills (`⚙ k8s_pod_logs …`), the Phase 14 human-approval
gate as **Approve/Deny buttons** (default-deny everywhere else still
holds), and a live investigation panel — hypotheses with verdict chips,
evidence, root cause — while the agent works.

## Run it

**From a checkout of this repository** (no install):

```bash
cd ~/devops-ai-agent
.venv/bin/python webui/run.py
# open http://127.0.0.1:8642
```

(Or, equivalently:
`.venv/bin/python -m uvicorn webui.server:app --app-dir webui --port 8642`
— the `--app-dir webui` is required from the repo root, because the
project directory and the import package share the name `webui`.)

**As an installed app** (for users of the published package):

```bash
pip install devopsiq fastapi uvicorn          # runtime deps
pip install "devopsiq @ git+https://github.com/DevOpsAbhii/devops-ai-agent.git#subdirectory=webui"
devopsiq-web                                   # then open http://127.0.0.1:8642
```

Port/host overrides: `DEVOPSIQ_WEB_PORT`, `DEVOPSIQ_WEB_HOST`.

## Security notes — read before exposing anything

- **Binds `127.0.0.1` by default, on purpose.** The UI runs the agent's
  read-only tools on the machine it runs on; putting it on `0.0.0.0`
  would let anyone on your network read what those tools can read. Change
  `DEVOPSIQ_WEB_HOST` only if you understand that.
- Read-only is enforced by construction, exactly as in the CLI: fixed
  argv templates, no shell, no mutating verbs. If a mutating tool ever
  ships, the UI's Approve/Deny card is the Phase 14 gate asking you.
- Conversations and investigation records persist in
  `~/.devops-ai-agent/` — the same files the CLI uses, so both stay in
  sync.

## Relationship to the rest of the repo

| Piece | Role |
| --- | --- |
| `agent/`, `tools/`, `main.py` | the agent — **untouched** by this build |
| `proxy/` | the hosted model gateway (holds the ModelGo key) |
| `webui/` | this app: seams-only integration (`_emit`, `execute_tool`, `approval.set_asker`) |
