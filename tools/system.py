"""Read-only Linux system tools (Phase 5; host-mode tools added later).

Nine tools for on-host operational problems: service status (systemctl),
service journal logs (journalctl), the whole journal tail with a priority
filter (sys_logs), the kernel ring buffer (sys_dmesg), open TCP ports
(ss), the top CPU and memory consumers (ps), disk usage per mount (df),
and pending package updates via the host's package manager. Same contract
and safety model as the other modules.

Safety model:
- Only fixed argv templates are ever built: `systemctl status <unit>
  --no-pager`, `journalctl -u <unit> --no-pager -n <lines>`, `ss -tlnp`,
  `ps aux --sort=-%cpu --no-headers`. No free-form command text, no shell.
- The unit name is validated against systemd's allowed character set
  (letters, digits, '.', '-', '_', '@', ':') with no leading dash — this
  blocks path separators ('/'), flag injection ("-l"), and garbage.
- Every command is read-only: status/log inspection and listing, nothing
  that starts, stops, edits, or reloads a unit.
- systemctl/journalctl/ss/ps must be installed on the host; if missing the
  exact error is returned — nothing is invented.
"""

import re
import shutil

from tools.base import Tool, ToolError, read_command_output
from tools.registry import register

# systemd unit names: letters, digits, and '.', '-', '_', '@', ':' — no '/',
# no leading dash, max 255 chars.
_UNIT_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._@:\-]{0,253})?")
_UNIT_LIMIT = 255

# journalctl can sit waiting on a busy journal; bound every call.
_TIMEOUT_S = 10


def _check_unit(value, kind: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) > _UNIT_LIMIT
        or not _UNIT_RE.fullmatch(value)
    ):
        raise ToolError(
            f"invalid systemd unit name {value!r}: expected letters, digits, "
            "'.', '-', '_', '@' or ':', max 255 chars (e.g. 'sshd', "
            "'docker.service', 'ssh@0.0.0.0:22')"
        )
    return value


def _sys_service_status(args: dict) -> str:
    unit = _check_unit(args.get("unit"), "unit")
    return read_command_output(
        ("systemctl", "status", unit, "--no-pager"), timeout=_TIMEOUT_S
    )


def _sys_service_logs(args: dict) -> str:
    unit = _check_unit(args.get("unit"), "unit")
    try:
        lines = int(args.get("lines", 100))
    except (TypeError, ValueError):
        raise ToolError("lines must be an integer between 1 and 500")
    if not 1 <= lines <= 500:
        raise ToolError("lines must be between 1 and 500")
    return read_command_output(
        ("journalctl", "-u", unit, "--no-pager", "-n", str(lines)),
        timeout=_TIMEOUT_S,
    )


def _sys_open_ports(args: dict) -> str:
    return read_command_output(("ss", "-tlnp"), timeout=_TIMEOUT_S)


def _sys_top_processes(args: dict) -> str:
    return read_command_output(
        ("ps", "aux", "--sort=-%cpu", "--no-headers"), timeout=_TIMEOUT_S
    )


def _sys_disk_usage(args: dict) -> str:
    return read_command_output(("df", "-h"), timeout=_TIMEOUT_S)


def _sys_top_memory(args: dict) -> str:
    return read_command_output(
        ("ps", "aux", "--sort=-%mem", "--no-headers"), timeout=_TIMEOUT_S
    )


# journalctl -p accepts exactly these severities — a fixed allowlist, not
# free text.
_LOG_PRIORITIES = (
    "emerg", "alert", "crit", "err", "warning", "notice", "info", "debug",
)


def _sys_logs(args: dict) -> str:
    """journalctl across ALL units — the 'check the system logs' tool."""
    count = args.get("count", 100)
    try:
        count = int(count)
    except (TypeError, ValueError):
        raise ToolError("count must be an integer between 1 and 500")
    if not 1 <= count <= 500:
        raise ToolError("count must be between 1 and 500")
    argv = ["journalctl", "--no-pager", "-n", str(count)]
    priority = args.get("priority")
    if priority is not None:
        priority = str(priority).strip().lower()
        if priority not in _LOG_PRIORITIES:
            raise ToolError(
                "priority must be one of: " + ", ".join(_LOG_PRIORITIES)
            )
        argv += ["-p", priority]
    return read_command_output(tuple(argv), timeout=_TIMEOUT_S)


def _sys_dmesg(args: dict) -> str:
    """Kernel ring buffer with human-readable timestamps."""
    return read_command_output(("dmesg", "-T"), timeout=_TIMEOUT_S)


# Read-only "what updates are pending" commands per package manager, in
# the order the executor probes PATH. None of these install or download
# anything; dnf/yum refresh metadata (network) but change no packages.
_UPDATERS = (
    ("apt", ("list", "--upgradable")),
    ("dnf", ("check-update",)),
    ("yum", ("check-update",)),
    ("zypper", ("list-updates",)),
    ("pacman", ("-Qu",)),
)


def _sys_updates(args: dict) -> str:
    """Pending OS package updates, via whatever package manager exists.

    On Linux, drivers ship inside the kernel and firmware packages, so
    'are any driver updates available' resolves here too: kernel, firmware
    and microcode packages in this list are exactly the driver story.
    """
    for manager, argv in _UPDATERS:
        if shutil.which(manager) is not None:
            return read_command_output(
                (manager,) + argv, timeout=90
            )
    raise ToolError(
        "no supported package manager found on this host — looked for: "
        + ", ".join(manager for manager, _ in _UPDATERS)
    )


SYS_SERVICE_STATUS = Tool(
    name="sys_service_status",
    description=(
        "Fetch the status of one systemd unit (service, socket, target, ...): "
        "loaded/active state, Main PID, and the most recent journal lines. The "
        "primary tool for 'why is this service down / restarting'. Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {
            "unit": {
                "type": "string",
                "description": "Unit name, e.g. 'sshd', 'docker.service', "
                "'multi-user.target', 'ssh@0.0.0.0:22'.",
            }
        },
        "required": ["unit"],
        "additionalProperties": False,
    },
    executor=_sys_service_status,
)

SYS_SERVICE_LOGS = Tool(
    name="sys_service_logs",
    description=(
        "Fetch the tail of a systemd unit's journal logs via journalctl. Use "
        "with sys_service_status to see the actual error lines a service wrote "
        "before failing/restarting. Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {
            "unit": {
                "type": "string",
                "description": "Unit name, e.g. 'sshd', 'docker.service'.",
            },
            "lines": {
                "type": "integer",
                "minimum": 1,
                "maximum": 500,
                "default": 100,
                "description": "How many lines to tail (1–500).",
            },
        },
        "required": ["unit"],
        "additionalProperties": False,
    },
    executor=_sys_service_logs,
)

SYS_OPEN_PORTS = Tool(
    name="sys_open_ports",
    description=(
        "List TCP ports currently listening on the host (ss -tlnp), with the "
        "process that owns each socket. Use for 'is port X in use', 'what is "
        "bound to this port', port conflicts. Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
    executor=_sys_open_ports,
)

SYS_TOP_PROCESSES = Tool(
    name="sys_top_processes",
    description=(
        "List the processes consuming the most CPU on the host (ps aux sorted "
        "by %cpu, no header). Use for 'what is eating CPU', runaway processes. "
        "Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
    executor=_sys_top_processes,
)

SYS_DISK_USAGE = Tool(
    name="sys_disk_usage",
    description=(
        "Disk usage of every mounted filesystem on the host (df -h): size, "
        "used/available, mount point. Use for 'is the disk full', 'which "
        "mount is filling up'. Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
    executor=_sys_disk_usage,
)

SYS_TOP_MEMORY = Tool(
    name="sys_top_memory",
    description=(
        "List the processes consuming the most memory on the host (ps aux "
        "sorted by %mem, no header). Use for 'what is eating RAM'. "
        "Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
    executor=_sys_top_memory,
)

SYS_LOGS = Tool(
    name="sys_logs",
    description=(
        "Tail the systemd journal across ALL units and services "
        "(journalctl) — the whole system's recent log lines, optionally "
        "filtered by priority. Use for 'check the system logs', 'any "
        "errors in the journal', 'what has been failing lately'. For a "
        "single service use sys_service_logs instead. Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {
            "priority": {
                "type": "string",
                "enum": list(_LOG_PRIORITIES),
                "description": "Optional minimum severity filter, e.g. "
                "'err' for errors and worse, 'warning' for warnings and "
                "worse. Omit for everything.",
            },
            "count": {
                "type": "integer",
                "minimum": 1,
                "maximum": 500,
                "default": 100,
                "description": "How many newest lines to tail (1-500).",
            },
        },
        "additionalProperties": False,
    },
    executor=_sys_logs,
)

SYS_DMESG = Tool(
    name="sys_dmesg",
    description=(
        "Kernel ring buffer with human-readable timestamps (dmesg -T): "
        "hardware events, driver load/fail messages, OOM kills, USB "
        "connects, firmware complaints. Use for 'driver problems', "
        "'hardware errors', 'kernel messages'. Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
    executor=_sys_dmesg,
)

SYS_UPDATES = Tool(
    name="sys_updates",
    description=(
        "Pending OS package updates via the host's package manager (apt "
        "list --upgradable / dnf check-update / zypper list-updates / "
        "pacman -Qu). On Linux, drivers ship inside kernel and firmware "
        "packages — look for linux-image, firmware-*, linux-firmware and "
        "microcode entries here to answer 'are there driver updates "
        "available'. Lists only; never installs. dnf/yum exit code 100 "
        "means updates ARE available — the list follows in that case. "
        "Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
    executor=_sys_updates,
)

register(SYS_SERVICE_STATUS)
register(SYS_SERVICE_LOGS)
register(SYS_OPEN_PORTS)
register(SYS_TOP_PROCESSES)
register(SYS_DISK_USAGE)
register(SYS_TOP_MEMORY)
register(SYS_LOGS)
register(SYS_DMESG)
register(SYS_UPDATES)