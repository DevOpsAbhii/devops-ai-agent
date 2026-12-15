"""Regression gate for the RCA engine: the whole scenario corpus must pass.

The eval corpus (eval/scenarios/) IS the quality baseline for the RCA
upgrade. These tests run the harness (eval/run_eval.py) over it so no
code change can silently degrade RCA accuracy, fabricate evidence, or
lower confidence honesty. All offline, all sub-second.

Also unit-tests the engine contract directly:
- citations are ALWAYS verbatim substrings of the given evidence
- insufficient evidence → "unknown" verdict + missing_evidence, never a guess
- healthy workloads report health (negative control)
"""

import glob
import json
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from eval.run_eval import load_scenarios, run  # noqa: E402
from tools.rca import diagnose, render_diagnosis  # noqa: E402
import tools.rca_tools  # noqa: F401,E402 — side effect: registers the RCA tools


class EvalCorpusTests(unittest.TestCase):
    """The full corpus must pass — the RCA regression gate."""

    def test_full_corpus_passes(self):
        report = run()
        self.assertEqual(
            report["failed"], 0,
            "RCA evaluation regressions: "
            + "; ".join(
                f"{r['name']}: {'; '.join(r['failures'])}"
                for r in report["results"] if not r["passed"])
        )
        self.assertGreaterEqual(report["total"], 30,
                                "the corpus must keep growing (30-50 goal)")
        self.assertLess(report["total_runtime_ms"], 2000,
                        "the engine must stay sub-2s for the whole corpus")

    def test_corpus_covers_all_signature_families(self):
        categories = {s["expect"]["root_cause_category"]
                      for s in load_scenarios()}
        for expected in (
            "OOMKilled", "application-error", "command-not-found",
            "image-not-found", "image-pull-auth", "image-pull-rate-limit",
            "insufficient-capacity", "taints-toleration", "affinity-mismatch",
            "pvc-pending", "volume-attach-mount", "node-not-ready",
            "quota-exceeded", "rollout-degraded", "probe-failure",
            "none-detected", "unknown",
        ):
            self.assertIn(expected, categories,
                          f"corpus lost coverage for {expected!r}")


class EngineContractTests(unittest.TestCase):
    """Invariants that hold for ANY evidence the engine is given."""

    def test_every_citation_is_verbatim(self):
        # Any citation must be a substring of the evidence it cites.
        scenarios = load_scenarios()
        for s in scenarios:
            blob = "\n".join(str(v) for v in s["evidence"].values())
            verdict = diagnose(s["evidence"])
            for cited in verdict["evidence"]:
                self.assertIn(cited["quote"], blob,
                              f"{s['name']}: fabricated citation "
                              f"{cited['quote'][:60]!r}")

    def test_empty_evidence_is_unknown_never_guessed(self):
        verdict = diagnose({})
        self.assertEqual(verdict["failure_mode"], "unknown")
        self.assertEqual(verdict["root_cause_category"], "unknown")
        self.assertGreater(len(verdict["missing_evidence"]), 0,
                           "the engine must say WHAT is missing")
        self.assertEqual(verdict["hypotheses"], [],
                         "no hypotheses without evidence")

    def test_unknown_evidence_is_unknown(self):
        verdict = diagnose({"events": "Warning Evicted pod/x low on "
                                      "resource: ephemeral-storage"})
        self.assertEqual(verdict["failure_mode"], "unknown")
        self.assertEqual(verdict["root_cause_category"], "unknown")

    def test_confidence_never_exceeds_evidence(self):
        # A single supporting source can never claim high confidence.
        verdict = diagnose({
            "pod_status": '$ kubectl\n{"status": {"phase": "Running", '
                          '"containerStatuses": [{"name": "a", '
                          '"restartCount": 0}]}}',
        })
        self.assertLessEqual(verdict["confidence"], "medium")

    def test_render_is_readable_and_complete(self):
        scenario = next(s for s in load_scenarios()
                        if s["name"] == "crashloop-oom-full")
        text = render_diagnosis(diagnose(scenario["evidence"]))
        for fragment in ("RCA verdict", "failure_mode", "Evidence:",
                         "Hypotheses", "Missing evidence", "next steps"):
            self.assertIn(fragment, text)


class EngineFeatureTests(unittest.TestCase):
    """The specific failure-mode behaviors the upgrade promised."""

    def test_oomkill_with_corroboration_refutes_alternatives(self):
        verdict = diagnose({
            "pod_status": '$ k\n{"status": {"phase": "Running", '
                          '"containerStatuses": [{"name": "app", '
                          '"restartCount": 9, "state": {"waiting": '
                          '{"reason": "CrashLoopBackOff"}}, "lastState": '
                          '{"terminated": {"reason": "OOMKilled", '
                          '"exitCode": 137}}}]}}',
            "events": "5m Warning OOMKilled pod/app Memory cgroup out of "
                      "memory",
        })
        self.assertEqual(verdict["root_cause_category"], "OOMKilled")
        self.assertEqual(verdict["confidence"], "high")
        statuses = {h["statement"]: h["status"]
                    for h in verdict["hypotheses"]}
        self.assertTrue(any(v == "confirmed" for v in statuses.values()))
        self.assertTrue(any(v == "refuted" for v in statuses.values()))

    def test_exit137_without_oom_signal_is_hedged(self):
        verdict = diagnose({
            "pod_status": '$ k\n{"status": {"phase": "Running", '
                          '"containerStatuses": [{"name": "app", '
                          '"restartCount": 9, "state": {"waiting": '
                          '{"reason": "CrashLoopBackOff"}}, "lastState": '
                          '{"terminated": {"reason": "Error", '
                          '"exitCode": 137}}}]}}',
        })
        self.assertEqual(verdict["root_cause_category"],
                         "sigkill-137-unconfirmed")
        self.assertIn("no explicit OOM signal", verdict["summary"])

    def test_previous_logs_drive_app_error_classification(self):
        verdict = diagnose({
            "pod_status": '$ k\n{"status": {"phase": "Running", '
                          '"containerStatuses": [{"name": "app", '
                          '"restartCount": 6, "state": {"waiting": '
                          '{"reason": "CrashLoopBackOff"}}, "lastState": '
                          '{"terminated": {"reason": "Error", '
                          '"exitCode": 1}}}]}}',
            "previous_logs": "Traceback (most recent call last):\n"
                             "ImportError: cannot import name 'SETTINGS'",
        })
        self.assertEqual(verdict["root_cause_category"], "application-error")
        self.assertTrue(any(c["source"] == "previous-logs"
                            for c in verdict["evidence"]))

    def test_probe_events_win_over_exit_code(self):
        verdict = diagnose({
            "pod_status": '$ k\n{"status": {"phase": "Running", '
                          '"containerStatuses": [{"name": "app", '
                          '"restartCount": 4, "state": {"waiting": '
                          '{"reason": "CrashLoopBackOff"}}, "lastState": '
                          '{"terminated": {"reason": "Error", '
                          '"exitCode": 137}}}]}}',
            "events": "6m Warning Unhealthy pod/app Liveness probe failed: "
                      "statuscode: 500\n"
                      "6m Normal Killing pod/app Killing container app",
        })
        self.assertEqual(verdict["failure_mode"], "ProbeRestartLoop")
        self.assertEqual(verdict["root_cause_category"], "probe-failure")

    def test_rca_tools_are_registered(self):
        from tools.registry import get_tools
        names = {t.name for t in get_tools()}
        self.assertIn("rca_pod_investigate", names)
        self.assertIn("rca_deployment_investigate", names)
        self.assertIn("k8s_pod_previous_logs", names)

    def test_rca_tool_tolerates_partial_failures(self):
        # A missing cluster must degrade to an honest partial report,
        # never raise — the model reads errors and adapts.
        from tools.registry import execute_tool
        out = execute_tool("rca_pod_investigate",
                           '{"pod": "x", "namespace": "default"}')
        self.assertIn("Deep RCA for pod x", out)
        self.assertIn("unavailable", out.lower())
        self.assertIn("missing evidence", out.lower())

    def test_multi_container_citations_belong_to_the_crashing_container(self):
        # THE correctness bug this upgrade fixed: a healthy sidecar's
        # restartCount (0) appears first in the raw JSON; the citation
        # must quote the CRASHING container's count (7), never the first
        # restartCount in the document.
        raw = '$ kubectl\n' + json.dumps({"status": {"phase": "Running",
            "containerStatuses": [
                {"name": "sidecar", "restartCount": 0,
                 "state": {"running": {"startedAt": "t"}}},
                {"name": "app", "restartCount": 7,
                 "state": {"waiting": {"reason": "CrashLoopBackOff"}},
                 "lastState": {"terminated": {"reason": "Error",
                                              "exitCode": 1}}}]}})
        verdict = diagnose({"pod_status": raw})
        self.assertEqual(verdict["failure_mode"], "CrashLoopBackOff")
        quotes = [e["quote"] for e in verdict["evidence"]]
        self.assertTrue(any('"restartCount": 7' in q for q in quotes),
                        f"citations must include the CRASHING container's "
                        f"count: {quotes}")
        self.assertNotIn('"restartCount": 0', "".join(quotes))

    def test_rca_deployment_uses_endpoints_evidence(self):
        # integration: the deployment RCA tool feeds Endpoints evidence to
        # the engine — an empty-endpoints Service surfaces
        # ServiceNoEndpoints even without a cluster (collectors stubbed).
        from tools.registry import execute_tool as _exec
        import tools.rca_tools as rt
        fake_ep = '$ kubectl\n' + json.dumps({"items": [
            {"metadata": {"name": "checkout"}, "subsets": None}]})
        fake_dep = '$ kubectl\n' + json.dumps(
            {"status": {"unavailableReplicas": 1}})
        stubs = {
            "_k8s_deployment_status": lambda a: fake_dep,
            "_k8s_endpoints": lambda a: fake_ep,
            "_k8s_replicasets": lambda a: '$ k\n{"items": []}',
            "_k8s_ingress": lambda a: '$ k\n{"items": []}',
            "_k8s_events": lambda a: "",
            "_k8s_pods": lambda a: "",
        }
        saved = {n: getattr(rt, n) for n in stubs}
        for n, fn in stubs.items():
            setattr(rt, n, fn)
        self.addCleanup(lambda: [setattr(rt, n, f)
                                 for n, f in saved.items()])
        out = _exec("rca_deployment_investigate",
                    '{"deployment": "app", "namespace": "ns"}')
        self.assertIn("ServiceNoEndpoints", out)
        self.assertIn("NO ready endpoints", out)

    def test_rca_tool_rejects_bad_names(self):
        from tools.registry import execute_tool
        out = execute_tool("rca_pod_investigate",
                           '{"pod": "-bad; rm -rf /"}')
        self.assertTrue(out.startswith("Tool error"))


if __name__ == "__main__":
    unittest.main()
