# devopsiq — Usage Guide

**Install, run, and use all three gates** — with real commands, real
examples, and real screenshots from the product. Read this after (or
instead of) `GETTING_STARTED.md` if you learn better from pictures.

> **30-second version:** `pipx install devopsiq` → run `devopsiq` → ask a
> question. The agent investigates **read-only** — it can look at your
> Kubernetes, Docker, services, logs and more, but it can never change
> anything. Switch domains with `/devops`, `/system` and `/general`.

---

## 1. What you get — and the three gates

devopsiq answers in one of three **domains (gates)**. A gate decides which
system prompt the model uses and which tools it may see. Switching is
instant and your conversation carries over.

| Gate | When to use it | Tools the model gets |
| --- | --- | --- |
| `/devops` (default) | Infrastructure & application problems — Kubernetes, Docker, Terraform, Helm, CI/CD, cloud, monitoring, git | All of them (formal investigations with hypotheses & evidence) |
| `/system` | Windows + Linux **host** administration — services, processes, memory, disks, ports, event logs, drivers | Host diagnostics only (`sys_*`, `win_*`, `system_info`) |
| `/general` | **Everything else** — ordinary questions, explanations, writing, coding help, everyday reasoning | **None** — pure conversation, nothing can touch your machine |

`/mode` shows the current gate and lists all three.

---

## 2. Installation

Pick one route. All of them need **no API key** — model questions go
through the project's hosted gateway.

**pipx (recommended — isolated CLI app):**
```bash
pip install pipx            # if you don't have it
pipx install devopsiq
```

**pip (into your own environment):**
```bash
pip install devopsiq
```

**From source (this repository):**
```bash
git clone https://github.com/DevOpsAbhii/devops-ai-agent.git
cd devops-ai-agent
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

**Docker:**
```bash
docker run --rm -it ghcr.io/devopsabhii/devops-ai-agent
```

**The browser UI (optional, separate install):**
```bash
pip install devopsiq fastapi uvicorn
pip install "devopsiq @ git+https://github.com/DevOpsAbhii/devops-ai-agent.git#subdirectory=webui"
devopsiq-web                 # then open http://127.0.0.1:8642
```

Verify (works offline — no model involved):
```bash
devopsiq /help
```

---

## 3. Running in the terminal (REPL)

```bash
devopsiq
```

You get a two-line greeting and a `You:` prompt. Every answer streams in
live while the model writes it, and a spinner with the running tool's name
(`⠦ docker_ps…`) fills the silence so you always know what is happening:

![devops gate — terminal](docs/screenshots/terminal_devops.png)

### Switching gates

Type `/system` or `/general` at the prompt — the confirmation appears
immediately and the **next** question is answered under the new gate:

![system gate — terminal](docs/screenshots/terminal_system.png)

In `/general` the model has **no tools at all** — it answers from what it
knows, and it says so honestly when a question would need real evidence
from your machines:

![general gate — terminal](docs/screenshots/terminal_general.png)

Leave with `exit`, `quit`, `Ctrl-D` or `Ctrl-C`.

---

## 4. Running the browser UI

```bash
devopsiq-web                 # or: .venv/bin/python webui/run.py from a checkout
```

Open **http://127.0.0.1:8642**. Same agent, same gates, same tools — in a
messenger-style glass chat.

**The default gate — `/devops`.** Ask about a container, pod, deployment or
pipeline. Tool activity shows as pills at the top of the answer
(`✓ docker_ps`), markdown renders line by line, and fenced code becomes a
readable panel:

![devops gate — web UI](docs/screenshots/webui_devops.png)

**The `/system` gate.** Switch with `/system` (the confirmation shows right
in the chat) and ask about a service, disk or log:

![system gate — web UI](docs/screenshots/webui_system.png)

**The `/general` gate.** Switch with `/general` — the confirmation even
tells you how many tools are active (spoiler: zero):

![general gate — web UI](docs/screenshots/webui_general.png)

**`/mode`** lists all three gates without switching:

![mode list — web UI](docs/screenshots/webui_mode_list.png)

**The thinking indicator.** The moment you hit Send, an animated
"Thinking" bubble appears — it hides when text streams or a tool runs, and
comes back while the model digests results, so silence never looks like a
hang:

![thinking indicator](docs/screenshots/webui_thinking.png)

> The web UI serves **one shared agent**: the active gate applies to every
> tab pointed at `127.0.0.1:8642` until you switch it back.

---

## 5. One-shot mode (scripts, cron, CI)

One question, one answer, one exit code (`0` = completed, `1` = setup/API
error) — safe to automate around:

```bash
devopsiq "why is api-5d6f crash-looping?"                    # default gate
devopsiq --mode system "is the disk about to fill?"          # host gate
devopsiq --mode general "explain what a reverse proxy does"  # general gate
devopsiq --json "why is api-5d6f crash-looping?"             # JSON report for pipelines
devopsiq --json --out report.json --resume "any update?"     # continue a prior run
devopsiq /report                                             # slash commands work one-shot too
```

| Flag | What it does |
| --- | --- |
| `--mode NAME` | Domain for this run: `devops` / `system` / `general` |
| `--json` | Prints the tracked investigation as one JSON document |
| `--out PATH` | Also writes that JSON to an exact path |
| `--resume` | Restores the newest saved conversation |
| `--model NAME` | Different model for this run |
| `--store-dir DIR` | Where investigation records save for this run |

---

## 6. Every command (works in the REPL, the web UI, and one-shot)

| Command | What it does |
| --- | --- |
| `/investigate <problem>` | Open a formal, tracked investigation |
| `/investigation` | Show live hypotheses / evidence (alias `/status`) |
| `/investigations` | List saved investigation records (alias `/history`) |
| `/report` | Show the canonical report of the current investigation |
| `/endinvestigation` | Clear the active record (alias `/end`) |
| `/conversations` / `/newchat` | List / clear saved chats |
| `/model [<name>]` | Show or change the model |
| `/approvals` | Approval-gate audit trail |
| `/devops` / `/system` / `/general` | Switch gates |
| `/mode [<name>]` | Show the gates, or switch |
| `/help` | The command list |

---

## 7. Good questions per gate

**`/devops`** — anything with an infrastructure suspect:
- "why is api-5d6f crash-looping?"
- "checkout pod OOM-kills every night at 2am — find out why"
- "what changed in the last deployment that could cause 502s?"
- "is my Terraform state in sync with what is deployed?"

**`/system`** — host-level suspects:
- "why is nginx restarting?"
- "what is eating all the memory right now?"
- "which ports are listening and who owns them?"
- "are any pending updates security-relevant?" / "check the system logs"

**`/general`** — everything else:
- "explain what a reverse proxy does" (theory, no tools needed)
- "write a systemd unit template for my app"
- "summarise this incident report into five bullet points"
- "what's the difference between blue-green and canary deployments?"

If you ask in the wrong gate, the agent tells you and suggests the switch —
for example, a Kubernetes question asked in `/system` gets "that needs
`/devops`".

---

## 8. Where your data lives

```
~/.devops-ai-agent/investigations/   saved investigation records (auto-saved)
~/.devops-ai-agent/conversations/    saved chats (auto-restored on next run)
~/.devops-ai-agent/config.json       /model preference
```

Nothing is sent anywhere except your questions to the model gateway; tool
output stays on your machine.

## 9. When something looks wrong

- **Missing CLI errors** ("kubectl not found", "no kubeconfig context") —
  the agent reports the exact error honestly; install the CLI it names.
- **Model/API errors** — check your connection; power users can set
  `MODELGO_API_KEY` / `MODELGO_BASE_URL` to bring their own backend.
- More help: `GETTING_STARTED.md`, the README, and
  `devopsiq /help`.
