"""Reliability tests: parallel tool execution, execution budget, logging.

The agent loop upgrade promises:
- model-batched tool calls run IN PARALLEL (wall-clock speedup) with
  results appended in the model's ORIGINAL order;
- an execution budget bounds worst-case latency and raises a catchable,
  explicit error instead of running past it;
- DEVOPSIQ_LOG=json emits structured trace events on stderr.

All tests stub the model layer — no network, deterministic.
"""

import json
import os
import time
import unittest
from types import SimpleNamespace

from agent.agent import DevOpsAgent, execute_tool


def _stub_agent():
    return DevOpsAgent(api_key="test-key-for-offline-tests")


def _tool_calls(*specs):
    """specs: (name, args_json) pairs → SDK-shaped tool_calls."""
    return [
        SimpleNamespace(id=f"c{i}", type="function",
                        function=SimpleNamespace(name=n, arguments=a))
        for i, (n, a) in enumerate(specs)
    ]


def _message(tool_calls=None, content=None):
    msg = SimpleNamespace()
    msg.tool_calls = tool_calls
    msg.content = content
    return msg


def _response(message):
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class ParallelToolTests(unittest.TestCase):
    """Batched calls run concurrently; order is preserved; failures isolate."""

    def setUp(self):
        self.agent = _stub_agent()
        import agent.agent as agent_module
        self.agent_module = agent_module
        self._old_call = agent_module.DevOpsAgent._call_model
        self._old_exec = agent_module.execute_tool

        timings = {}

        def fake_exec(name, arguments):
            started = time.perf_counter()
            time.sleep(0.25)
            timings[name] = time.perf_counter() - started
            return f"result-of-{name}"

        agent_module.execute_tool = fake_exec
        self.timings = timings

        # Model: one round with THREE batched tool calls, then a text answer.
        responses = iter([
            _response(_message(tool_calls=_tool_calls(
                ("k8s_pod_status", '{"pod": "a"}'),
                ("k8s_events", "{}"),
                ("docker_ps", "{}"),
            ))),
            _response(_message(content="done")),
        ])
        agent_module.DevOpsAgent._call_model = \
            lambda self, request, stream=False: next(responses)

        self.addCleanup(self._restore)

    def _restore(self):
        self.agent_module.DevOpsAgent._call_model = self._old_call
        self.agent_module.execute_tool = self._old_exec

    def test_three_calls_run_in_parallel_and_in_order(self):
        started = time.perf_counter()
        reply = self.agent.ask("investigate")
        wall = time.perf_counter() - started
        # serially three 0.25s sleeps = 0.75s+; parallel ≈ 0.25–0.35s
        self.assertLess(wall, 0.7,
                        f"tool calls look serial (wall {wall:.2f}s)")
        self.assertEqual(reply, "done")
        tool_msgs = [m for m in self.agent.messages if m.get("role") == "tool"]
        self.assertEqual(
            [m["content"] for m in tool_msgs],
            ["result-of-k8s_pod_status", "result-of-k8s_events",
             "result-of-docker_ps"],
            "results must be appended in the model's ORIGINAL order",
        )
        ids = [m["tool_call_id"] for m in tool_msgs]
        self.assertEqual(ids, ["c0", "c1", "c2"])

    def test_single_call_still_works(self):
        responses = iter([
            _response(_message(tool_calls=_tool_calls(("docker_ps", "{}")))),
            _response(_message(content="ok")),
        ])
        self.agent_module.DevOpsAgent._call_model = \
            lambda self, request, stream=False: next(responses)
        self.assertEqual(self.agent.ask("x"), "ok")


class BudgetTests(unittest.TestCase):
    """The execution budget bounds worst-case latency, explicitly."""

    def setUp(self):
        self.agent = _stub_agent()
        import agent.agent as agent_module
        self.agent_module = agent_module
        self._old_call = agent_module.DevOpsAgent._call_model
        self._old_exec = agent_module.execute_tool
        self._old_budget = agent_module.BUDGET_SECONDS

        def fake_exec(name, arguments):
            time.sleep(0.05)
            return "evidence"

        agent_module.execute_tool = fake_exec

        def endless_tools(self, request, stream=False):
            return _response(_message(tool_calls=_tool_calls(
                ("k8s_pods", "{}"))))

        agent_module.DevOpsAgent._call_model = endless_tools
        self.addCleanup(self._restore)

    def _restore(self):
        self.agent_module.DevOpsAgent._call_model = self._old_call
        self.agent_module.execute_tool = self._old_exec
        self.agent_module.BUDGET_SECONDS = self._old_budget

    def test_budget_expires_with_explicit_error(self):
        started = time.perf_counter()
        with self.assertRaises(RuntimeError) as ctx:
            self.agent.ask("why?", budget_seconds=0.2)
        self.assertIn("budget expired", str(ctx.exception))
        self.assertIn("DEVOPSIQ_BUDGET_SECONDS", str(ctx.exception))
        self.assertLess(time.perf_counter() - started, 5,
                        "the budget must actually bound the run")

    def test_history_stays_consistent_after_budget_expiry(self):
        # The exchange that raised must still leave a coherent history:
        # the user turn + every completed tool exchange, no dangling tool
        # requests without answers.
        with self.assertRaises(RuntimeError):
            self.agent.ask("why?", budget_seconds=0.2)
        roles = [m["role"] for m in self.agent.messages]
        self.assertEqual(roles[0], "system")
        self.assertEqual(roles[1], "user")
        for i, m in enumerate(self.agent.messages):
            if m.get("role") == "assistant" and m.get("tool_calls"):
                self.assertTrue(i + 1 < len(self.agent.messages)
                                and self.agent.messages[i + 1]["role"]
                                == "tool",
                                "dangling tool request in history")

    def test_budget_env_var_applies_when_param_omitted(self):
        self.agent_module.BUDGET_SECONDS = 0.2
        with self.assertRaises(RuntimeError):
            self.agent.ask("why?")  # no param — env default must bite


class StructuredLogTests(unittest.TestCase):
    """DEVOPSIQ_LOG=json emits JSON events on stderr; default is silent."""

    def setUp(self):
        self.agent = _stub_agent()
        import agent.agent as agent_module
        self.agent_module = agent_module
        self._old_call = agent_module.DevOpsAgent._call_model
        self._old_exec = agent_module.execute_tool
        from agent import log as log_module
        self._old_log = log_module._ENABLED
        self.log_module = log_module

        responses = iter([
            _response(_message(tool_calls=_tool_calls(("docker_ps", "{}")))),
            _response(_message(content="ok")),
        ])
        agent_module.DevOpsAgent._call_model = \
            lambda self, request, stream=False: next(responses)
        agent_module.execute_tool = lambda n, a: "evidence"
        self.addCleanup(self._restore)

    def _restore(self):
        self.agent_module.DevOpsAgent._call_model = self._old_call
        self.agent_module.execute_tool = self._old_exec
        self.log_module._ENABLED = self._old_log

    def test_events_are_json_on_stderr_when_enabled(self):
        self.log_module._ENABLED = True
        import io, contextlib
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.agent.ask("x")
        events = [json.loads(l) for l in err.getvalue().splitlines()
                  if l.strip()]
        names = [e["event"] for e in events]
        self.assertIn("model_round", names)
        self.assertIn("tools_executed", names)
        tool_ev = next(e for e in events if e["event"] == "tools_executed")
        self.assertEqual(tool_ev["count"], 1)
        self.assertIn("duration_ms", tool_ev)

    def test_default_is_silent(self):
        self.log_module._ENABLED = False
        import io, contextlib
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.agent.ask("x")
        self.assertEqual(err.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
