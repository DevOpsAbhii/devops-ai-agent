"""The DevOps investigation agent.

Two modes of use:

REPL (default):
    python main.py

One-shot (for cron / CI / scripts):
    python main.py "why is api-5d6f crash-looping?"
    python main.py --json "why is api-5d6f crash-looping?"   # structured report
    python main.py --resume --json "any update?"             # continue prior run
    python main.py --store-dir DIR --out report.json "..."   # pipeline paths
    python main.py --model openai/gpt-4o-mini "..."          # one-run model override
    python main.py --mode system "is the C: drive about to fill?"  # host domain

One-shot mode sends the problem once, prints the agent's report, and exits
with a status code (0 = completed, 1 = setup/API error). With --json the
output is the tracked investigation as JSON (see agent/investigation.py:
render_report_json) instead of the markdown report, so a pipeline can act
on the verdict. --out additionally writes that JSON to an exact path.
Phase 7: the investigation record is auto-saved on every change
(~/.devops-ai-agent/investigations/ by default) and survives CLI exits.
Phase 11: the conversation is auto-saved too (~/.devops-ai-agent/conversations/,
AGENT_CHAT_DIR overrides) and restored at startup together with the
investigation it was linked to — you continue where you left off instead of
re-explaining the problem. /conversations lists saved chats; /newchat starts
fresh. Slash commands work in both modes (/investigate, /investigations,
/report, ...). Read-only: nothing here ever mutates a real system.

Type `exit` (or `quit`, or Ctrl-D / Ctrl-C) to leave the REPL.
"""

import json
import sys
import threading
from pathlib import Path
from typing import NamedTuple

from dotenv import load_dotenv
from openai import (
    APIError,
    APIConnectionError,
    APITimeoutError,
    APIStatusError,
    AuthenticationError,
    RateLimitError,
)

import agent.agent as agent_module
from agent.agent import DevOpsAgent
from agent.config import config_path, save_user_config
from agent.modes import mode_list_text, tools_for_mode
from tools import approval

EXIT_WORDS = {"exit", "quit"}

# Slash commands that operate on the investigation record, plus short aliases.
COMMAND_ALIASES = {
    "/investigate": "/investigate",
    "/inv": "/investigate",
    "/investigation": "/investigation",
    "/status": "/investigation",
    "/investigations": "/investigations",
    "/history": "/investigations",
    "/report": "/report",
    "/endinvestigation": "/endinvestigation",
    "/end": "/endinvestigation",
    "/model": "/model",
    "/conversations": "/conversations",
    "/newchat": "/newchat",
    "/new": "/newchat",
    "/approvals": "/approvals",
    "/help": "/help",
    "/?": "/help",
    "/devops": "/devops",
    "/system": "/system",
    "/general": "/general",
    "/mode": "/mode",
    "/modes": "/mode",
    "/usage": "/usage",
}


def handle_command(text: str, agent: DevOpsAgent) -> str | None:
    """Handle a slash command; return the text to print, or None to continue.

    Command lines are detected by main() and routed here without ever
    reaching the model. All commands are read-only with respect to real
    systems: they only inspect or clear the agent's in-memory record (and,
    for /investigations, list the saved copies on disk).
    """
    cmd, _, rest = text.partition(" ")
    canonical = COMMAND_ALIASES.get(cmd.lower())

    if canonical == "/investigate":
        problem = rest.strip()
        if not problem:
            return "Usage: /investigate <one-line problem statement>"
        return agent.begin_investigation(problem)
    if canonical == "/investigation":
        return agent.investigation_status_text() or "(no active investigation)"
    if canonical == "/investigations":
        return agent.list_investigations() or "(no saved investigations yet)"
    if canonical == "/report":
        return agent.investigation_report_text() or "(no investigation recorded)"
    if canonical == "/endinvestigation":
        return agent.end_investigation()
    if canonical == "/conversations":
        return agent.list_conversations() or "(no saved conversations yet)"
    if canonical == "/newchat":
        return agent.new_chat()
    if canonical == "/approvals":
        if rest.strip().lower() == "reset":
            n = approval.reset_approvals()
            return f"Forgot {n} session approval(s)."
        return (approval.audit_text()
                or "(no approval requests yet — every mutating tool call "
                   "would be confirmed here)")
    if canonical == "/model":
        return handle_model_command(rest, agent)
    if canonical in ("/devops", "/system", "/general"):
        return agent.set_mode(canonical.lstrip("/"))
    if canonical == "/mode":
        if rest.strip():
            try:
                return agent.set_mode(rest.strip())
            except ValueError as exc:
                return str(exc)
        return (
            f"Current mode: {agent.mode}\n"
            f"Available modes:\n{mode_list_text()}\n"
            "Switch: /mode <name> (or just /devops, /system)."
        )
    if canonical == "/usage":
        u = agent.usage
        return (
            f"Session model usage:\n"
            f"  requests: {u['requests']}\n"
            f"  prompt tokens: {u['prompt_tokens']:,}\n"
            f"  completion tokens: {u['completion_tokens']:,}\n"
            f"  total tokens: {u['total_tokens']:,}\n"
            f"Costs depend on the backend's pricing; tokens are counted "
            f"from every model response that reports usage.")
    if canonical == "/help":
        tool_count = len(agent.tools)
        return (
            "Commands:\n"
            "  /investigate <problem>   start an investigation (devops mode)\n"
            "  /investigation           status of the active one (/status)\n"
            "  /investigations          list saved ones (/history)\n"
            "  /report                  show the active investigation's report\n"
            "  /endinvestigation        close the active one (/end)\n"
            "  /conversations           list saved conversations\n"
            "  /newchat                 start a fresh conversation (/new)\n"
            "  /approvals               approval-gate audit trail\n"
            "  /usage                   token/latency accounting for this session\n"
            f"  /model [<name>]          show or switch the model\n"
            "Modes:\n"
            "  /devops                  infrastructure investigation mode (default)\n"
            "  /system                  Windows + Linux host administration\n"
            "  /general                 general questions — everything else\n"
            "  /mode [<name>]           show modes, or switch\n"
            f"\nTools: {tool_count} read-only diagnostics registered "
            f"({len(tools_for_mode(agent.mode, agent.tools))} active in "
            f"{agent.mode} mode).\n"
            "One-shot (for scripts): python main.py [flags] \"<problem>\"\n"
            "Type 'exit' to quit."
        )
    return (f"unknown command: {cmd}. Try /investigate <problem>, "
            "/investigation, /investigations, /report, /endinvestigation, "
            "/conversations, /newchat, /approvals, /model")


def handle_model_command(rest: str, agent: DevOpsAgent) -> str:
    """/model (show the active model and where it came from) or /model <name>.

    With a name: save it as the user's preference in the config file
    (~/.devops-ai-agent/config.json) and switch this session to it. The
    next run picks it up automatically — the flag and env still outrank it.
    """
    name = rest.strip()
    if not name:
        return (f"Model: {agent.model}\n"
                f"Config file: {config_path()} "
                "(save a default with /model <name>)")
    if len(name.split()) != 1:
        return "Model name must be a single token, e.g. /model openai/gpt-4o-mini"
    path = save_user_config({"model": name})
    agent.model = name
    return (f"Model set to {name} (saved in {path}).\n"
            "This session now uses it; the --model flag and MODELGO_MODEL "
            "still override it per run.")


class OneShotArgs(NamedTuple):
    """Parsed one-shot CLI arguments (task=None means "run the REPL")."""

    task: str | None
    as_json: bool
    store_dir: str | None  # --store-dir PATH (persistence override)
    resume: bool           # --resume (continue the newest in-progress record)
    out: str | None        # --out PATH (also write the JSON report there)
    model: str | None      # --model NAME (one-run model override)
    mode: str | None       # --mode NAME (one-run domain: devops | system)


_VALUE_FLAGS = ("--store-dir", "--out", "--model", "--mode")


def _flag_value(argv: list[str], flag: str) -> str | None:
    """Value of `flag <value>` in argv, or None when absent/missing."""
    for i, arg in enumerate(argv):
        if arg == flag and i + 1 < len(argv):
            return argv[i + 1]
    return None


def parse_args(argv: list[str]) -> OneShotArgs:
    """Split one-shot CLI args.

    task=None means "run the REPL". A bare task is any positional text;
    --json switches the one-shot output from markdown to the structured JSON
    report; --resume continues the newest in-progress record from the store;
    --store-dir PATH overrides the persistence directory for this run; --out
    PATH additionally writes the JSON report to an exact path; --model NAME
    overrides the model for this run (highest model precedence); --mode NAME
    picks the domain for this run (devops | system, default devops). Example:
    `python main.py --json --out r.json "why is it down?"` ->
    ("why is it down?", True, None, False, "r.json", None, None).
    """
    as_json = "--json" in argv
    do_resume = "--resume" in argv
    store_dir = _flag_value(argv, "--store-dir")
    out = _flag_value(argv, "--out")
    model = _flag_value(argv, "--model")
    mode = _flag_value(argv, "--mode")
    positionals: list[str] = []
    skip_next = False
    for arg in argv:
        if skip_next:
            skip_next = False
            continue
        if arg in _VALUE_FLAGS:
            skip_next = True  # its value was captured by _flag_value
            continue
        if arg in ("--json", "--resume"):
            continue
        positionals.append(arg)
    text = " ".join(positionals).strip()
    if not positionals or not text:
        return OneShotArgs(None, as_json, store_dir, do_resume, out, model,
                           mode)
    return OneShotArgs(text, as_json, store_dir, do_resume, out, model, mode)


def run_one_shot(
    task: str,
    as_json: bool = False,
    agent: DevOpsAgent | None = None,
    store_dir: str | None = None,
    resume: bool = False,
    out: str | None = None,
    model: str | None = None,
    mode: str | None = None,
) -> int:
    """Non-interactive single run: send `task`, print the result, exit cleanly.

    Exit code 1 on setup/API errors. With as_json (or out), the printed /
    written output is the tracked investigation as JSON; if the model never
    opened an investigation this is a hard failure (exit 1) — a caller asked
    for a report and there is none to give. The record is auto-saved on every
    mutation regardless; store_dir points persistence somewhere else for this
    run, resume continues the newest in-progress record before asking, out
    additionally writes the JSON report to an exact path, model overrides
    the model for this run, and mode picks the domain for this run.
    `agent` lets embedders reuse a configured agent
    (also the test seam); default builds a fresh one from the environment.
    """
    if agent is None:
        try:
            agent = DevOpsAgent(model=model)
        except ValueError as exc:
            print(f"[setup] {exc}", file=sys.stderr)
            return 1

    try:
        if mode is not None:
            agent.set_mode(mode)
    except ValueError as exc:
        print(f"[setup] {exc}", file=sys.stderr)
        return 1

    if store_dir is not None:
        agent.use_store_dir(store_dir)
    if resume:
        agent.resume_session()

    if task.startswith("/"):
        print(handle_command(task, agent))
        return 0

    # Interactive one-shot runs get the same live feedback as the REPL;
    # piped/captured runs (scripts, CI, tests) stay silent and byte-identical.
    spinner = Spinner(sys.stderr, enabled=sys.stderr.isatty())
    if spinner.enabled:
        _wire_spinner(spinner)

    spinner.begin()
    try:
        reply = agent.ask(task)
    except ValueError as exc:
        spinner.finish()
        print(f"[input] {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 — same top-level safety net as the REPL
        spinner.finish()
        print(f"[error] {describe_error(exc)}", file=sys.stderr)
        return 1
    spinner.finish()

    if as_json or out is not None:
        report = agent.investigation_report_json()
        if report is None:
            print(
                "[error] --json/--out requested but the run recorded no "
                "investigation",
                file=sys.stderr,
            )
            return 1
        rendered = json.dumps(report, indent=2, ensure_ascii=False)
        if out is not None:
            try:
                Path(out).write_text(rendered + "\n", encoding="utf-8")
            except OSError as exc:
                print(f"[error] could not write --out {out}: {exc}",
                      file=sys.stderr)
                return 1
        if as_json:
            print(rendered)
            return 0
    print(reply)
    return 0


class Spinner:
    """Terminal "thinking" indicator for the agent's silent gaps.

    Between pressing Enter and the first streamed token — and again while a
    tool runs or the model reasons over its results — the terminal used to
    show nothing at all. This fills those gaps in place: a braille spinner
    plus a label ("thinking…", or the running tool's name) rewrites the
    current line every tick, then hands the line back untouched the instant
    real text arrives through the _emit seam, so the streamed answer takes
    over exactly as before. The approval gate pauses it while the human is
    asked, and tool runs swap the label so a silent 30-second kubectl call
    is never mistaken for a hang.

    Disabled entirely when the output stream is not a TTY (pipes, tests,
    CI) — those keep the old, silent, machine-clean behavior byte for byte.
    """

    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
    TICK = 0.1

    def __init__(self, out, enabled: bool) -> None:
        self._out = out
        self.enabled = enabled
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._running = False
        self._label = "thinking…"
        self._prompt = ""       # text already on this line before the spinner
        self._own_line = False  # True once we moved below streamed text
        self._text_seen = False
        self._resumable = False
        self._width = 0
        self._frame = 0

    # -- lifecycle (REPL / one-shot threads) --------------------------------
    def begin(self, prompt: str = "") -> None:
        """Start of an exchange: spin where the prompt left off."""
        self._label = "thinking…"
        self._text_seen = False
        self._own_line = False
        self._resumable = False
        if not self.enabled:
            if prompt:
                self._out.write(prompt)  # exact old behavior when disabled
                self._out.flush()
            return
        self._prompt = prompt
        self._width = len(prompt)
        self._start()

    def finish(self) -> None:
        """End of an exchange: stop ticking and clean our line if we own it."""
        if self._halt():
            self._erase()

    def pause(self) -> None:
        """Temporarily stop (the approval gate); resume() undoes this."""
        self._resumable = self._halt()
        if self._resumable:
            self._erase()

    def resume(self) -> None:
        """Undo pause(): spin again on a fresh line below the Q&A."""
        if self.enabled and self._resumable:
            self._resumable = False
            self._own_line = True  # our old line was erased
            self._prompt = ""
            self._width = 0
            self._start()

    # -- event seams (called synchronously from the agent's thread) ---------
    def on_tool_start(self, name: str) -> None:
        with self._lock:
            self._label = f"{name}…"
            if self.enabled and self._text_seen and not self._own_line:
                # Text is mid-line; move below it — never overwrite it.
                self._out.write("\n")
                self._out.flush()
                self._own_line = True
                self._prompt = ""
                self._width = 0
            if self.enabled and self._running:
                self._paint()  # now: fast tools would outrun the next tick
        if self.enabled and not self._running:
            self._start()

    def on_tool_end(self, name: str) -> None:
        with self._lock:
            self._label = "thinking…"
            if self.enabled and self._running:
                self._paint()

    def on_text(self) -> None:
        """Real output is about to print: give the line back untouched."""
        if self._halt():
            self._erase()
            if not self._own_line and self._prompt:
                with self._lock:
                    self._out.write(self._prompt)
                    self._out.flush()
        self._text_seen = True

    # -- internals -----------------------------------------------------------
    def _start(self) -> None:
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._tick, daemon=True)
        self._running = True
        self._thread.start()

    def _halt(self) -> bool:
        was_running = self._running
        if was_running:
            self._stop.set()
            if self._thread is not None:
                self._thread.join(timeout=self.TICK * 3)
            self._thread = None
            self._running = False
        return was_running

    def _erase(self) -> None:
        with self._lock:
            self._out.write("\r" + " " * self._width + "\r")
            self._out.flush()

    def _tick(self) -> None:
        while True:
            with self._lock:
                if self._stop.is_set():
                    return
                self._paint()
            self._stop.wait(self.TICK)
            self._frame += 1

    def _paint(self) -> None:
        """One spinner frame written in place (caller holds _lock)."""
        try:
            line = (self._prompt + self.FRAMES[self._frame % len(self.FRAMES)]
                    + " " + self._label)
            self._width = max(self._width, len(line))
            self._out.write("\r" + line.ljust(self._width))
            self._out.flush()
        except UnicodeEncodeError:
            self.enabled = False  # terminal cannot render braille
            self._stop.set()


def _wire_spinner(spinner: "Spinner") -> None:
    """Patch the agent's existing seams so the spinner mirrors reality.

    The same seams the web UI bridges (webui/server.py): _emit — the
    streaming-print seam — hands the line back the moment real text flows,
    and execute_tool — the single tool chokepoint — swaps the label to the
    running tool's name so silent tool runs are visible. No-op otherwise:
    the bridges only exist while the spinner does.
    """
    original_emit = agent_module._emit

    def emit_bridge(text: str) -> None:
        spinner.on_text()
        original_emit(text)

    agent_module._emit = emit_bridge

    original_execute = agent_module.execute_tool

    def execute_bridge(name: str, arguments: str) -> str:
        spinner.on_tool_start(name)
        try:
            return original_execute(name, arguments)
        finally:
            spinner.on_tool_end(name)

    agent_module.execute_tool = execute_bridge


def describe_error(exc: Exception) -> str:
    """Map common SDK/API failures to short, safe messages (never leaks keys)."""
    if isinstance(exc, AuthenticationError):
        return (
            "The API key was rejected (HTTP 401). If MODELGO_API_KEY is set, "
            "check that it is correct and still valid; otherwise the proxy "
            "rejected the shipped client token — its PROXY_API_TOKEN may have "
            "been rotated."
        )
    if isinstance(exc, RateLimitError):
        return ("Rate limit hit — the model backend is throttling requests. "
                "Wait and retry.")
    if isinstance(exc, APITimeoutError):
        return ("The request to the model API timed out. Check your network "
                "and retry.")
    if isinstance(exc, APIConnectionError):
        return (
            "Could not reach the model API. Check your internet connection "
            "and that the base URL (proxy or MODELGO_BASE_URL) is correct."
        )
    if isinstance(exc, APIStatusError):
        return f"The model API returned an error (HTTP {exc.status_code})."
    if isinstance(exc, APIError):
        return "The API returned an unexpected error."
    return f"Unexpected error: {type(exc).__name__}"


def main() -> int:
    # Load .env (never overrides variables already set in the shell).
    load_dotenv()

    # One-shot mode: `python main.py [flags] <problem or /command>`.
    args = parse_args(sys.argv[1:])
    if args.task is not None:
        return run_one_shot(
            args.task,
            as_json=args.as_json,
            store_dir=args.store_dir,
            resume=args.resume,
            out=args.out,
            model=args.model,
            mode=args.mode,
        )

    try:
        agent = DevOpsAgent(model=args.model)
        if args.mode is not None:
            agent.set_mode(args.mode)
    except ValueError as exc:
        print(f"[setup] {exc}", file=sys.stderr)
        return 1

    # Phase 14: the REPL can ask the human at the terminal to approve a
    # mutating tool call (none exist yet — this is the gate they will use).
    def _ask_human(prompt: str) -> bool:
        spinner.pause()  # clear the spinner so the prompt is not garbled
        try:
            print(f"\n[approval needed] {prompt}")
            try:
                answer = input("Approve? [y/N] ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                return False
            return answer in ("y", "yes")
        finally:
            spinner.resume()  # agent keeps working — show it again

    # The thinking indicator: same seams the web UI bridges, wired for the
    # terminal. Off entirely when stdout is not a TTY (pipes, tests).
    spinner = Spinner(sys.stdout, enabled=sys.stdout.isatty())
    if spinner.enabled:
        _wire_spinner(spinner)

    approval.set_asker(_ask_human)

    if agent.client is None:
        # Model-less mode: the REPL still starts — record commands (slash
        # commands) work, only questions to the model are unavailable.
        print(f"[setup] {agent.model_error}", file=sys.stderr)
        print("[setup] Starting without a model — slash commands still work; "
              "questions need a backend (deploy proxy/ or set MODELGO_API_KEY).",
              file=sys.stderr)

    print("I am DevOpsAI Agent, created by DevOpsAbhii for this purpose — "
          "DevOps troubleshooting and investigation.")
    print(f"Ask me anything ({agent.mode} mode — /mode to switch domain, "
          "/help for commands, 'exit' to quit).")
    print()

    # Phase 7/11: pick up the newest conversation (and its linked
    # investigation) — or, when none is open, the newest in-progress record —
    # so a previous session's work and context are not lost.
    resumed = agent.resume_session()
    if resumed:
        print(resumed)
        print()

    while True:
        try:
            raw = input("You: ")
        except (EOFError, KeyboardInterrupt):
            print("\nBye.")
            return 0

        text = raw.strip()
        if not text:
            print("(Enter a message, or type 'exit' to quit.)")
            continue
        if text.lower() in EXIT_WORDS:
            print("Bye.")
            return 0
        if text.startswith("/"):
            print(handle_command(text, agent))
            print()
            continue

        try:
            # The REPL streams: the answer appears as the model writes it.
            # Until the first token lands (and while tools run), the spinner
            # fills the silence on this same line.
            spinner.begin("Agent: ")
            reply = agent.ask(text, stream=True)
        except ValueError as exc:
            spinner.finish()
            print(f"\n[input] {exc}")
            continue
        except Exception as exc:  # noqa: BLE001 — top-level safety net
            spinner.finish()
            print(f"\n[error] {describe_error(exc)}")
            continue
        spinner.finish()  # no-op once the streamed answer took over the line
        print("\n")


if __name__ == "__main__":
    sys.exit(main())