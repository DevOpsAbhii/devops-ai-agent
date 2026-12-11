"""Offline tests for modes: the /devops, /system and /general domain gates.

Covers the registry (agent/modes.py), tool filtering, prompt selection +
swap, the CLI commands, and the one-shot --mode flag. All offline.
"""

import tempfile
import os
import stat
import unittest

from agent.agent import DevOpsAgent
from agent.modes import (
    DEFAULT_MODE,
    MODES,
    mode_list_text,
    mode_prompt,
    normalize_mode,
    tools_for_mode,
)
from agent.prompts import (
    GENERAL_MODE_PROMPT,
    SYSTEM_MODE_PROMPT,
    SYSTEM_PROMPT,
)
from tools.registry import get_tools
from main import parse_args, handle_command


class ModeRegistryTests(unittest.TestCase):
    """The registry itself: valid, complete, defaults correct."""

    def test_default_mode_exists_and_is_devops(self):
        self.assertEqual(DEFAULT_MODE, "devops")
        self.assertIn("devops", MODES)
        self.assertIn("system", MODES)
        self.assertIn("general", MODES)

    def test_every_mode_has_prompt_and_tool_selection(self):
        for name, spec in MODES.items():
            with self.subTest(mode=name):
                self.assertTrue(spec["prompt"].strip())
                # tool_prefixes: None = pass everything through; a tuple
                # selects by prefix — an EMPTY tuple (general mode) means
                # no tools at all, which is a deliberate, valid choice.
                self.assertTrue(
                    spec["tool_prefixes"] is None
                    or isinstance(spec["tool_prefixes"], tuple)
                )
                self.assertTrue(spec["summary"].strip())

    def test_normalize_mode(self):
        self.assertEqual(normalize_mode(None), "devops")
        self.assertEqual(normalize_mode(""), "devops")
        self.assertEqual(normalize_mode(" SYSTEM "), "system")
        self.assertEqual(normalize_mode("General"), "general")
        with self.assertRaises(ValueError):
            normalize_mode("networking")

    def test_mode_list_text_lists_every_mode(self):
        listing = mode_list_text()
        for name in MODES:
            self.assertIn(name, listing)


class ToolFilteringTests(unittest.TestCase):
    """devops passes everything through; system keeps host tools only."""

    def setUp(self):
        self.tools = get_tools()
        self.names = {tool.name for tool in self.tools}

    def test_devops_mode_offers_every_tool(self):
        self.assertEqual(len(tools_for_mode("devops", self.tools)),
                         len(self.tools))

    def test_system_mode_offers_host_tools_only(self):
        names = {tool.name for tool in tools_for_mode("system", self.tools)}
        # the host diagnostics are in…
        for expected in (
            "system_info", "sys_service_status", "sys_service_logs",
            "sys_open_ports", "sys_top_processes", "sys_top_memory",
            "sys_disk_usage", "sys_logs", "sys_dmesg", "sys_updates",
            "win_services", "win_processes", "win_disks", "win_events",
            "win_network", "win_os_info", "win_updates",
            "win_drivers", "win_driver_status", "win_driver_updates",
        ):
            self.assertIn(expected, names)
        # …and the infrastructure/CI surface is out.
        for banned in (
            "k8s_pods", "docker_ps", "tf_plan", "helm_list", "gh_runs",
            "aws_identity", "prom_query", "newrelic_nrql", "ansible_inventory",
            "istioctl_proxy_status", "trivy_image_scan", "argocd_apps",
            "investigation_begin",
        ):
            self.assertNotIn(banned, names)

    def test_prefix_future_proofing(self):
        # A new sys_* / win_* tool is picked up by the system mode with no
        # modes.py change — that is the point of prefix selection.
        stub = type("T", (), {"name": "sys_future_thing"})()
        self.assertIn(stub, tools_for_mode("system", [stub]))

    def test_general_mode_offers_no_tools_at_all(self):
        # /general is ordinary conversation: zero tools, zero schemas,
        # no host access — and it stays that way as new tools register.
        self.assertEqual(tools_for_mode("general", self.tools), [])
        stub = type("T", (), {"name": "k8s_future_thing"})()
        self.assertEqual(tools_for_mode("general", [stub]), [])


class AgentModeTests(unittest.TestCase):
    """set_mode: prompt swap, validation, confirmation text."""

    def setUp(self):
        self.agent = DevOpsAgent(api_key="test-key-for-offline-tests")

    def test_default_mode_is_devops_with_its_prompt(self):
        self.assertEqual(self.agent.mode, "devops")
        self.assertEqual(self.agent.messages[0],
                         {"role": "system", "content": SYSTEM_PROMPT})

    def test_set_mode_swaps_system_slot_and_keeps_history(self):
        self.agent.messages.append({"role": "user", "content": "hi"})
        text = self.agent.set_mode("system")
        self.assertEqual(self.agent.mode, "system")
        self.assertEqual(self.agent.messages[0],
                         {"role": "system", "content": SYSTEM_MODE_PROMPT})
        self.assertIn("20 tools active", text)
        self.assertEqual(self.agent.messages[1]["content"], "hi")

    def test_set_mode_to_current_mode_is_idempotent(self):
        text = self.agent.set_mode("devops")
        self.assertIn("Already in devops mode", text)

    def test_set_mode_rejects_unknown(self):
        with self.assertRaises(ValueError):
            self.agent.set_mode("networking")

    def test_new_chat_keeps_the_active_mode(self):
        self.agent.set_mode("system")
        self.agent.new_chat()
        self.assertEqual(self.agent.mode, "system")
        self.assertEqual(self.agent.messages[0],
                         {"role": "system", "content": SYSTEM_MODE_PROMPT})

    def test_set_mode_general_swaps_prompt_and_sends_no_tools(self):
        text = self.agent.set_mode("general")
        self.assertEqual(self.agent.mode, "general")
        self.assertEqual(self.agent.messages[0],
                         {"role": "system", "content": GENERAL_MODE_PROMPT})
        self.assertIn("0 tools active", text)
        # and back out again — the gate is a switch, not a trap
        self.assertIn("Switched to devops mode", self.agent.set_mode("devops"))


class PromptContentTests(unittest.TestCase):
    """The critical shared rules must exist in EACH mode's prompt."""

    _SHARED_FRAGMENTS = (
        "EVIDENCE BEFORE CLAIMS",
        "IDENTITY AND MODEL CONFIDENTIALITY",
        "DevOpsAbhii",
        "All tools are READ-ONLY",
    )

    def test_shared_rules_in_every_prompt(self):
        for prompt in (SYSTEM_PROMPT, SYSTEM_MODE_PROMPT,
                       GENERAL_MODE_PROMPT):
            for fragment in self._SHARED_FRAGMENTS:
                with self.subTest(prompt=prompt[:40], fragment=fragment):
                    self.assertIn(fragment, prompt)

    def test_mode_prompt_returns_the_right_prompt(self):
        self.assertEqual(mode_prompt("devops"), SYSTEM_PROMPT)
        self.assertEqual(mode_prompt("system"), SYSTEM_MODE_PROMPT)
        self.assertEqual(mode_prompt("general"), GENERAL_MODE_PROMPT)

    def test_system_prompt_is_scoped_to_hosts(self):
        self.assertIn("Windows", SYSTEM_MODE_PROMPT)
        self.assertIn("Linux", SYSTEM_MODE_PROMPT)
        self.assertIn("/devops", SYSTEM_MODE_PROMPT)

    def test_general_prompt_is_tool_free_and_points_at_the_gates(self):
        self.assertIn("NO tools", GENERAL_MODE_PROMPT)
        self.assertIn("/devops", GENERAL_MODE_PROMPT)
        self.assertIn("/system", GENERAL_MODE_PROMPT)


class CliTests(unittest.TestCase):
    """/system, /devops, /mode commands and the one-shot --mode flag."""

    def setUp(self):
        self.agent = DevOpsAgent(api_key="test-key-for-offline-tests")

    def test_slash_switch_commands(self):
        self.assertIn("Switched to system mode",
                      handle_command("/system", self.agent))
        self.assertEqual(self.agent.mode, "system")
        self.assertIn("Switched to devops mode",
                      handle_command("/devops", self.agent))
        self.assertEqual(self.agent.mode, "devops")
        self.assertIn("Switched to general mode",
                      handle_command("/general", self.agent))
        self.assertEqual(self.agent.mode, "general")

    def test_mode_command_shows_and_switches(self):
        shown = handle_command("/mode", self.agent)
        self.assertIn("Current mode: devops", shown)
        self.assertIn("system", shown)
        handle_command("/mode system", self.agent)
        self.assertEqual(self.agent.mode, "system")

    def test_mode_command_rejects_unknown(self):
        self.assertIn("unknown mode",
                      handle_command("/mode networking", self.agent))

    def test_one_shot_mode_flag(self):
        args = parse_args(["--mode", "system", "is the disk full?"])
        self.assertEqual(args.mode, "system")
        self.assertEqual(args.task, "is the disk full?")
        self.assertIsNone(parse_args(["any update?"]).mode)
        self.assertIsNone(
            parse_args(["--mode"]).mode)  # flag without value is positional-


class WindowsToolTests(unittest.TestCase):
    """The win_* tools: stub powershell on PATH; validation is exact."""

    def setUp(self):
        # A stub 'powershell' that echoes its arguments — the same strategy
        # as the Phase 3/5 stub CLIs.
        self.dir = tempfile.mkdtemp(prefix="modes-win-")
        self.addCleanup(lambda: __import__("shutil").rmtree(
            self.dir, ignore_errors=True))
        stub = os.path.join(self.dir, "powershell")
        with open(stub, "w") as fh:
            fh.write('#!/bin/sh\necho "ARGS: $*"\n')
        os.chmod(stub, os.stat(stub).st_mode | stat.S_IEXEC)
        self._old_path = os.environ["PATH"]
        os.environ["PATH"] = self.dir + os.pathsep + self._old_path
        self.addCleanup(setenv, "PATH", self._old_path)

        from tools.windows import (
            _win_events,
            _win_services,
            _win_drivers,
            _win_driver_status,
            _win_driver_updates,
        )
        self._win_services = _win_services
        self._win_events = _win_events
        self._win_drivers = _win_drivers
        self._win_driver_status = _win_driver_status
        self._win_driver_updates = _win_driver_updates

    def test_win_services_lists_with_get_service(self):
        out = self._win_services({})
        self.assertIn("Get-Service", out)

    def test_win_services_one_service_is_quoted_and_validated(self):
        out = self._win_services({"name": "wuauserv"})
        self.assertIn("Get-Service -Name 'wuauserv'", out)
        for bad in ("'; rm -rf /", "a$b", "x`y", "-dash-first"):
            with self.subTest(bad=bad):
                with self.assertRaises(Exception):
                    self._win_services({"name": bad})

    def test_win_events_allowlist_and_count(self):
        self.assertIn("Get-WinEvent -LogName Application -MaxEvents 10",
                      self._win_events({"log": "Application", "count": 10}))
        with self.assertRaises(Exception):
            self._win_events({"log": "Custom"})
        with self.assertRaises(Exception):
            self._win_events({"count": 500})

    def test_win_driver_tools_are_fixed_readonly_scripts(self):
        self.assertIn("Win32_PnPSignedDriver", self._win_drivers({}))
        self.assertIn("Sort-Object DriverDate", self._win_drivers({}))
        self.assertIn("ConfigManagerErrorCode -ne 0",
                      self._win_driver_status({}))
        out = self._win_driver_updates({})
        self.assertIn("Microsoft.Update.Session", out)
        self.assertIn("Type='Driver'", out)
        self.assertNotIn("Install", out.replace("IsInstalled", ""))
        with self.assertRaises(Exception):
            self._win_drivers({"count": 1000})


class LinuxSystemToolTests(unittest.TestCase):
    """sys_logs / sys_dmesg / sys_updates: stubs + exact validation."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="modes-sys-")
        self.addCleanup(lambda: __import__("shutil").rmtree(
            self.dir, ignore_errors=True))
        for name, body in (
            ("journalctl", '#!/bin/sh\necho "JCTL: $*"\n'),
            ("dmesg", '#!/bin/sh\necho "DMESG: $*"\n'),
            ("apt", '#!/bin/sh\necho "APT: $*"\n'),
        ):
            stub = os.path.join(self.dir, name)
            with open(stub, "w") as fh:
                fh.write(body)
            os.chmod(stub, os.stat(stub).st_mode | stat.S_IEXEC)
        self._old_path = os.environ["PATH"]
        os.environ["PATH"] = self.dir + os.pathsep + self._old_path
        self.addCleanup(setenv, "PATH", self._old_path)

        from tools.system import _sys_logs, _sys_dmesg, _sys_updates
        self._sys_logs = _sys_logs
        self._sys_dmesg = _sys_dmesg
        self._sys_updates = _sys_updates

    def test_sys_logs_defaults_and_priority_filter(self):
        self.assertIn("JCTL: --no-pager -n 100",
                      self._sys_logs({}))
        out = self._sys_logs({"priority": "err", "count": 25})
        self.assertIn("-n 25", out)
        self.assertIn("-p err", out)
        for bad in ({"priority": "errors"}, {"count": 0}, {"count": 9001}):
            with self.subTest(bad=bad):
                with self.assertRaises(Exception):
                    self._sys_logs(bad)

    def test_sys_dmesg_uses_human_timestamps(self):
        self.assertIn("DMESG: -T", self._sys_dmesg({}))

    def test_sys_updates_uses_first_package_manager_found(self):
        out = self._sys_updates({})
        self.assertIn("APT: list --upgradable", out)


def setenv(key, value):
    os.environ[key] = value


if __name__ == "__main__":
    unittest.main()
