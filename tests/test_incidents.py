"""Incident intelligence tests: store, recall, outcomes, RCA integration.

The promise: every concluded investigation becomes recallable knowledge,
and similar past incidents participate in new RCAs — with the similarity
ranking dominated by root-cause category, then problem-token overlap.
All storage goes to tempdirs (DEVOPSIQ_INCIDENTS_DIR).
"""

import json
import os
import tempfile
import unittest

from agent.incidents import (
    find_similar,
    incidents_dir,
    render_recall,
    save_incident,
    update_outcome,
)


class IncidentStoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="inc-")
        os.environ["DEVOPSIQ_INCIDENTS_DIR"] = self.dir
        self.addCleanup(os.environ.pop, "DEVOPSIQ_INCIDENTS_DIR")

    def test_save_and_recall_by_category(self):
        save_incident(
            problem="checkout pod crash-looping after the 1.2.3 deploy",
            diagnosis={"failure_mode": "CrashLoopBackOff",
                       "root_cause_category": "OOMKilled",
                       "confidence": "high",
                       "summary": "memory limit too low during warm-up"},
            remediation=["raise memory limit to 512Mi"],
            outcome="resolved",
        )
        hits = find_similar("checkout pod is crash-looping again",
                            category="OOMKilled")
        self.assertEqual(len(hits), 1)
        self.assertGreaterEqual(hits[0]["similarity"], 0.5)
        self.assertEqual(hits[0]["outcome"], "resolved")
        self.assertEqual(hits[0]["remediation"],
                         ["raise memory limit to 512Mi"])

    def test_category_match_outranks_keyword_overlap(self):
        save_incident("unrelated words about DNS lookups timing out",
                      diagnosis={"root_cause_category": "OOMKilled"})
        save_incident("completely different incident about disks filling up",
                      diagnosis={"root_cause_category": "disk-pressure"})
        hits = find_similar("pod crash looping OOM again",
                            category="OOMKilled")
        self.assertEqual(hits[0]["root_cause_category"], "OOMKilled")

    def test_recall_text_is_readable(self):
        save_incident("payment api crashing on start",
                      diagnosis={"failure_mode": "CrashLoopBackOff",
                                 "root_cause_category": "application-error",
                                 "summary": "missing env var"},
                      remediation=["add MISSING_ENV to the deployment"],
                      outcome="resolved")
        text = render_recall("payment api crashing on start",
                             "application-error")
        self.assertIn("Known similar incidents", text)
        self.assertIn("application-error", text)
        self.assertIn("add MISSING_ENV", text)
        self.assertIn("resolved", text)

    def test_recall_returns_none_when_store_is_empty(self):
        self.assertIsNone(render_recall("anything at all"))

    def test_no_similarity_means_no_noise(self):
        save_incident("kernel panic on node7",
                      diagnosis={"root_cause_category": "node-not-ready"})
        hits = find_similar("totally unrelated topic about guitars",
                            category=None)
        self.assertEqual(hits, [])

    def test_update_outcome_round_trip(self):
        path = save_incident("ingress 502 after cert renewal",
                             diagnosis={"root_cause_category":
                                        "application-error"})
        self.assertTrue(update_outcome(os.path.basename(path), "resolved"))
        hits = find_similar("ingress 502", category="application-error")
        self.assertEqual(hits[0]["outcome"], "resolved")
        with self.assertRaises(ValueError):
            update_outcome(os.path.basename(path), "magic")

    def test_saved_incidents_are_redacted(self):
        # retention hygiene: a secret that reached the problem/summary
        # text must not be persisted for months in the incident store
        save_incident(
            "checkout outage, api_key: AbCdEf1234567890abcdef in logs",
            diagnosis={"root_cause_category": "application-error",
                       "summary": "token ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456 "
                                  "in the stack trace"},
        )
        stored = open(os.path.join(self.dir, os.listdir(self.dir)[0]),
                      encoding="utf-8").read()
        self.assertNotIn("AbCdEf1234567890abcdef", stored)
        self.assertNotIn("ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456", stored)
        self.assertIn("[REDACTED", stored)

    def test_category_only_match_is_flagged_weak(self):
        save_incident("nginx restarted by certbot renewal",
                      diagnosis={"root_cause_category": "OOMKilled"})
        hits = find_similar("completely different OOM story about java pods",
                            category="OOMKilled")
        self.assertEqual(len(hits), 1)
        self.assertTrue(hits[0]["weak_match"],
                        "a category-only match must not present as a "
                        "confident match")
        text = render_recall("completely different OOM story about java pods",
                             "OOMKilled")
        self.assertIn("weak match", text)

    def test_unresolved_outcome_is_flagged(self):
        save_incident("flapping ingress controller",
                      diagnosis={"root_cause_category": "rollout-degraded"},
                      outcome="unresolved")
        text = render_recall("flapping ingress controller",
                             "rollout-degraded")
        self.assertIn("UNRESOLVED", text)

    def test_unwritable_dir_never_raises(self):
        os.environ["DEVOPSIQ_INCIDENTS_DIR"] = "/proc/nope/incidents"
        try:
            self.assertIsNone(save_incident("anything", {}))
        finally:
            os.environ["DEVOPSIQ_INCIDENTS_DIR"] = self.dir


class IncidentToolTests(unittest.TestCase):
    """The model-facing recall/list surface (registry end-to-end)."""

    def setUp(self):
        import tools.incident_tools  # noqa: F401 — registers recall tools
        import tools.rca_tools  # noqa: F401 — registers the RCA tools
        from tools.registry import execute_tool
        self.execute_tool = execute_tool
        self.dir = tempfile.mkdtemp(prefix="inc-tools-")
        os.environ["DEVOPSIQ_INCIDENTS_DIR"] = self.dir
        self.addCleanup(os.environ.pop, "DEVOPSIQ_INCIDENTS_DIR")

    def test_recall_tool_reports_empty_store_honestly(self):
        out = self.execute_tool(
            "incident_recall", '{"problem": "pod crash-looping"}')
        self.assertIn("No similar incidents", out)

    def test_recall_tool_returns_matches(self):
        save_incident("checkout pod OOM during warm-up",
                      diagnosis={"root_cause_category": "OOMKilled",
                                 "summary": "limit 256Mi too small"},
                      outcome="resolved")
        out = self.execute_tool(
            "incident_recall",
            '{"problem": "checkout pod crash-looping", '
            '"category": "OOMKilled"}')
        self.assertIn("checkout pod OOM during warm-up", out)
        self.assertIn("resolved", out)

    def test_recall_requires_problem(self):
        out = self.execute_tool("incident_recall", "{}")
        self.assertTrue(out.startswith("Tool error"))

    def test_list_tool(self):
        save_incident("first incident",
                      diagnosis={"root_cause_category": "OOMKilled"})
        save_incident("second incident",
                      diagnosis={"root_cause_category": "node-not-ready"})
        out = self.execute_tool("incident_list", "{}")
        self.assertIn("Incidents on record (2 of 2", out)
        self.assertIn("second incident", out)

    def test_rca_output_includes_recall_when_history_matches(self):
        # The wiring is what matters: when history matches, the recall
        # section joins the RCA report. The verdict here is "unknown"
        # (no cluster in tests), so patch the lookup itself.
        import agent.incidents
        original = agent.incidents.render_recall
        agent.incidents.render_recall = lambda problem, category=None: (
            "Known similar incidents (1):\n  - [90% match] "
            "checkout container OOM during cache warm-up")
        try:
            out = self.execute_tool(
                "rca_pod_investigate", '{"pod": "does-not-exist-xyz"}')
        finally:
            agent.incidents.render_recall = original
        self.assertIn("Known similar incidents", out)
        self.assertIn("OOM during cache warm-up", out)

    def test_rca_omits_recall_when_no_history(self):
        # Honest default: no stored incident, no recall section.
        out = self.execute_tool(
            "rca_pod_investigate", '{"pod": "does-not-exist-xyz"}')
        self.assertNotIn("Known similar incidents", out)


class ConcludeIntegrationTests(unittest.TestCase):
    """Concluding an investigation stores a recallable incident."""

    def setUp(self):
        import tools.investigation  # noqa: F401 — registers the tools
        from tools.registry import execute_tool
        self.execute_tool = execute_tool
        self.dir = tempfile.mkdtemp(prefix="inc-conclude-")
        os.environ["DEVOPSIQ_INCIDENTS_DIR"] = self.dir
        self.addCleanup(os.environ.pop, "DEVOPSIQ_INCIDENTS_DIR")

    def test_conclude_stores_incident(self):
        self.execute_tool("investigation_begin",
                          '{"problem": "checkout 502s after deploy"}')
        out = self.execute_tool("investigation_conclude", json.dumps({
            "summary": "Bad image tag in the rollout",
            "root_cause": "image-not-found",
            "remediation": ["repoint the tag to 1.2.4"],
            "verification": ["kubectl rollout status"],
            "confidence": "high",
        }))
        self.assertIn("concluded", out.lower())
        hits = find_similar("502s after a deploy", category="image-not-found")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["remediation"], ["repoint the tag to 1.2.4"])
        self.assertIn("incident-", hits[0]["file"])


if __name__ == "__main__":
    unittest.main()
