"""Read-only Windows system tools.

Ten tools for Windows host administration, following the same contract
and safety model as every other module. They are PowerShell one-liners:

    win_services        Get-Service            (all services, or one in detail)
    win_processes       Get-Process            (top CPU consumers)
    win_disks           Get-Volume             (volumes, size + free space)
    win_events          Get-WinEvent           (tail of System/Application/Security)
    win_network         Get-NetTCPConnection   (listening TCP sockets)
    win_os_info         Get-CimInstance        (OS caption/version/build/boot)
    win_updates         Get-HotFix             (installed hotfixes, newest first)
    win_drivers         Win32_PnPSignedDriver  (installed drivers, oldest first)
    win_driver_status   Win32_PnPEntity        (devices in an error state)
    win_driver_updates  Windows Update COM     (pending DRIVER updates — search only)

Safety model:
- Only fixed PowerShell scripts are ever built. The ONLY interpolations are
  a service name (validated charset — no quotes, backticks, '$', pipes,
  semicolons, newlines), an event-log name (fixed allowlist of three), and
  integer counts (range-checked). No free-form command text, no shell.
- The binary is resolved as `powershell` (Windows PowerShell) or `pwsh`
  (PowerShell Core, also available on Linux); if neither exists the exact
  ToolError is returned — nothing is invented.
- Every command is read-only: Get-* inspection and listing only. Nothing
  starts, stops, sets, removes, or restarts anything.
- On a non-Windows host without PowerShell these tools report the missing
  binary honestly, the same way kubectl/gh tools report missing CLIs.
"""

import re
import shutil

from tools.base import Tool, ToolError, read_command_output
from tools.registry import register

# PowerShell cold start can be slow; bound every call generously.
_TIMEOUT_S = 20

# Windows service names: letters, digits, spaces, '.', '-', '_' — no quotes,
# backticks, '$', pipes, semicolons, newlines, no leading dash. Max 256.
_NAME_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9 ._\-]{0,254})?")
_NAME_LIMIT = 256

# Event logs the tool may tail — a fixed allowlist, not free text.
_EVENT_LOGS = ("System", "Application", "Security")


def _powershell() -> str:
    """Resolve the PowerShell binary, or fail with the exact reason."""
    for binary in ("powershell", "pwsh"):
        if shutil.which(binary) is not None:
            return binary
    raise ToolError(
        "neither 'powershell' nor 'pwsh' is installed on this host — the "
        "Windows tools need PowerShell (on Linux, install PowerShell Core: "
        "https://aka.ms/powershell), and these tools read a WINDOWS host's "
        "state only when run ON that host"
    )


def _check_name(value, kind: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) > _NAME_LIMIT
        or not _NAME_RE.fullmatch(value)
    ):
        raise ToolError(
            f"invalid {kind} {value!r}: expected letters, digits, spaces, "
            "'.', '-' or '_', max 256 chars, no quotes/pipes/specials"
        )
    return value


def _check_count(value, default: int, ceiling: int) -> int:
    if value is None:
        return default
    try:
        count = int(value)
    except (TypeError, ValueError):
        raise ToolError(f"count must be an integer between 1 and {ceiling}")
    if not 1 <= count <= ceiling:
        raise ToolError(f"count must be between 1 and {ceiling}")
    return count


def _run(script: str, timeout: int = _TIMEOUT_S) -> str:
    return read_command_output(
        (_powershell(), "-NoProfile", "-NonInteractive", "-Command", script),
        timeout=timeout,
    )


def _win_services(args: dict) -> str:
    name = args.get("name")
    if name is None or (isinstance(name, str) and not name.strip()):
        return _run(
            "Get-Service | Sort-Object Status, Name | Format-Table -AutoSize "
            "Status, Name, DisplayName"
        )
    name = _check_name(str(name).strip(), "service name")
    return _run(
        f"Get-Service -Name '{name}' | Format-List Name, DisplayName, "
        "Status, StartType, ServiceType"
    )


def _win_processes(args: dict) -> str:
    count = _check_count(args.get("count"), default=25, ceiling=100)
    return _run(
        "Get-Process | Sort-Object CPU -Descending | "
        f"Select-Object -First {count} Name, Id, CPU, "
        "@{N='MemMB'; E={ [math]::Round($_.WS / 1MB) }} | "
        "Format-Table -AutoSize"
    )


def _win_disks(args: dict) -> str:
    return _run(
        "Get-Volume | Sort-Object DriveLetter | Format-Table -AutoSize "
        "DriveLetter, FileSystemLabel, FileSystem, HealthStatus, "
        "@{N='SizeGB'; E={ [math]::Round($_.Size / 1GB, 1) }}, "
        "@{N='FreeGB'; E={ [math]::Round($_.SizeRemaining / 1GB, 1) }}"
    )


def _win_events(args: dict) -> str:
    log = args.get("log", "System")
    if log not in _EVENT_LOGS:
        raise ToolError(
            f"log must be one of {', '.join(_EVENT_LOGS)} (got {log!r})"
        )
    count = _check_count(args.get("count"), default=50, ceiling=200)
    return _run(
        f"Get-WinEvent -LogName {log} -MaxEvents {count} | "
        "Select-Object TimeCreated, Id, LevelDisplayName, ProviderName | "
        "Format-Table -AutoSize"
    )


def _win_network(args: dict) -> str:
    return _run(
        "Get-NetTCPConnection -State Listen | "
        "Select-Object LocalAddress, LocalPort, OwningProcess | "
        "Sort-Object LocalPort | Format-Table -AutoSize"
    )


def _win_os_info(args: dict) -> str:
    return _run(
        "Get-CimInstance Win32_OperatingSystem | Format-List Caption, "
        "Version, BuildNumber, OSArchitecture, LastBootUpTime, "
        "TotalVisibleMemorySize, FreePhysicalMemory"
    )


def _win_updates(args: dict) -> str:
    count = _check_count(args.get("count"), default=20, ceiling=100)
    return _run(
        f"Get-HotFix | Sort-Object InstalledOn -Descending | "
        f"Select-Object -First {count} HotFixID, Description, InstalledOn | "
        "Format-Table -AutoSize"
    )


def _win_drivers(args: dict) -> str:
    count = _check_count(args.get("count"), default=50, ceiling=500)
    return _run(
        "Get-CimInstance Win32_PnPSignedDriver | "
        "Sort-Object DriverDate | "
        f"Select-Object -First {count} DeviceName, Manufacturer, "
        "DriverVersion, DriverDate, IsSigned | "
        "Format-Table -AutoSize"
    )


def _win_driver_status(args: dict) -> str:
    return _run(
        "$r = Get-CimInstance Win32_PnPEntity | "
        "Where-Object { $_.ConfigManagerErrorCode -ne 0 }; "
        "if ($r) { $r | Select-Object Name, DeviceID, "
        "ConfigManagerErrorCode | Format-Table -AutoSize } "
        "else { 'No devices with driver errors — all PnP devices healthy' }"
    )


def _win_driver_updates(args: dict) -> str:
    # Windows Update COM search: driver-type updates that are NOT installed
    # yet. A search, never a download or install — read-only. The search
    # talks to the network and can be slow; bound it generously.
    return _run(
        "$s = New-Object -ComObject Microsoft.Update.Session; "
        "$sr = $s.CreateUpdateSearcher(); "
        "$r = $sr.Search(\"IsInstalled=0 and Type='Driver'\"); "
        "if ($r.Updates.Count -eq 0) { 'No driver updates available — all "
        "drivers are up to date per Windows Update' } else { $r.Updates | "
        "Select-Object Title, DriverVerDate, DriverProvider, DriverModel | "
        "Format-List }",
        timeout=180,
    )


WIN_SERVICES = Tool(
    name="win_services",
    description=(
        "Windows services via Get-Service: all of them (status + display "
        "name), or one service's full detail (status, start type). The "
        "primary tool for 'why is this Windows service stopped / disabled'. "
        "Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "Optional service name for full detail, e.g. "
                "'wuauserv', 'Spooler'. Omit to list all services.",
            }
        },
        "additionalProperties": False,
    },
    executor=_win_services,
)

WIN_PROCESSES = Tool(
    name="win_processes",
    description=(
        "Windows processes consuming the most CPU via Get-Process, with "
        "memory per process. Use for 'what is eating CPU/memory on this "
        "Windows host'. Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {
            "count": {
                "type": "integer",
                "minimum": 1,
                "maximum": 100,
                "default": 25,
                "description": "How many processes to list (1-100).",
            }
        },
        "additionalProperties": False,
    },
    executor=_win_processes,
)

WIN_DISKS = Tool(
    name="win_disks",
    description=(
        "Windows volumes via Get-Volume: size and free space per volume, "
        "filesystem and health status. Use for 'is the C: drive full'. "
        "Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
    executor=_win_disks,
)

WIN_EVENTS = Tool(
    name="win_events",
    description=(
        "Tail a Windows event log via Get-WinEvent: newest events with "
        "time, id, level and provider. Logs: System, Application, Security "
        "(Security needs an elevated shell). Use for 'what error did it log "
        "before crashing'. Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {
            "log": {
                "type": "string",
                "enum": list(_EVENT_LOGS),
                "default": "System",
                "description": "Which event log to tail.",
            },
            "count": {
                "type": "integer",
                "minimum": 1,
                "maximum": 200,
                "default": 50,
                "description": "How many newest events (1-200).",
            },
        },
        "additionalProperties": False,
    },
    executor=_win_events,
)

WIN_NETWORK = Tool(
    name="win_network",
    description=(
        "Windows TCP ports currently listening via Get-NetTCPConnection, "
        "with the owning process id. Use for 'is port X in use on this "
        "Windows host', port conflicts. Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
    executor=_win_network,
)

WIN_OS_INFO = Tool(
    name="win_os_info",
    description=(
        "Windows OS facts via Get-CimInstance: caption/version/build, "
        "architecture, last boot time, total and free physical memory. "
        "Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
    executor=_win_os_info,
)

WIN_UPDATES = Tool(
    name="win_updates",
    description=(
        "Windows hotfixes via Get-HotFix, newest first. Use for 'what "
        "patches are installed', 'when was it last updated'. Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {
            "count": {
                "type": "integer",
                "minimum": 1,
                "maximum": 100,
                "default": 20,
                "description": "How many hotfixes to list (1-100).",
            }
        },
        "additionalProperties": False,
    },
    executor=_win_updates,
)

WIN_DRIVERS = Tool(
    name="win_drivers",
    description=(
        "Installed PnP device drivers via Win32_PnPSignedDriver: device, "
        "manufacturer, driver version and date, sorted OLDEST first so "
        "stale drivers surface at the top. Use for 'driver status', "
        "'which drivers are outdated'. Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {
            "count": {
                "type": "integer",
                "minimum": 1,
                "maximum": 500,
                "default": 50,
                "description": "How many drivers to list (1-500).",
            }
        },
        "additionalProperties": False,
    },
    executor=_win_drivers,
)

WIN_DRIVER_STATUS = Tool(
    name="win_driver_status",
    description=(
        "Devices in an ERROR state via Win32_PnPEntity "
        "(ConfigManagerErrorCode != 0): missing/broken drivers, disabled "
        "or failed devices. An explicit 'all healthy' line when nothing "
        "is in error. Use for 'is anything failing driver-wise'. Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
    executor=_win_driver_status,
)

WIN_DRIVER_UPDATES = Tool(
    name="win_driver_updates",
    description=(
        "Searches Windows Update (COM API) for DRIVER updates that are "
        "not yet installed. A search only — never downloads or installs "
        "anything. May take up to a minute (network). Use for 'are there "
        "driver updates available'. Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
    executor=_win_driver_updates,
)

register(WIN_SERVICES)
register(WIN_PROCESSES)
register(WIN_DISKS)
register(WIN_EVENTS)
register(WIN_NETWORK)
register(WIN_OS_INFO)
register(WIN_UPDATES)
register(WIN_DRIVERS)
register(WIN_DRIVER_STATUS)
register(WIN_DRIVER_UPDATES)
