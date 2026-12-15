"""Documentation accuracy: feature counts must match the actual registry.

The tool count drifted historically (58 → 61 → 76 → 81) while prose kept
stale numbers. The registry is the source of truth: these tests parse the
hand-written docs and FAIL when a count no longer matches reality, so the
next drift is caught by CI instead of by readers.
"""

import os
import re
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

import agent.agent  # noqa: F401,E402 — registers every tool
from tools.registry import count_domains, get_tools  # noqa: E402


def _count() -> int:
    return len(get_tools())


def _domains() -> int:
    return count_domains()


class ToolCountAccuracyTests(unittest.TestCase):
    """Every tool count printed in prose must equal the live registry."""

    _COUNT_PATTERNS = (
        # README: "has **81 real, read-only tools**"
        (os.path.join(REPO, "README.md"),
         re.compile(r"(\d+)\s+real, read-only tools")),
        # INTEGRATION.md: "All 81 read-only tools work standalone"
        (os.path.join(REPO, "INTEGRATION.md"),
         re.compile(r"All\s+(\d+)\s+read-only tools")),
        # GETTING_STARTED: any "N read-only" mention
        (os.path.join(REPO, "GETTING_STARTED.md"),
         re.compile(r"(\d+)\s+(?:real,\s*)?read-only tools")),
    )

    def test_hand_written_counts_match_registry(self):
        seen = False
        for path, pattern in self._COUNT_PATTERNS:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            for m in pattern.finditer(text):
                seen = True
                claimed = int(m.group(1))
                self.assertEqual(
                    claimed, _count(),
                    f"{os.path.basename(path)} claims {claimed} tools; the "
                    f"registry registers {_count()} — update the docs or "
                    "the registry")
        self.assertTrue(seen, "no tool counts found in docs — patterns "
                              "rotted; fix the test patterns")

    def test_eval_scenario_count_in_prose_matches_corpus(self):
        # README states the eval suite size; it must equal the corpus
        from eval.run_eval import load_scenarios
        corpus = len(load_scenarios())
        m = re.search(
            r"(\d+)-scenario\s+evaluation suite",
            open(os.path.join(REPO, "README.md"), encoding="utf-8").read())
        self.assertIsNotNone(
            m, "README lost its evaluation-suite size reference")
        self.assertEqual(int(m.group(1)), corpus,
                         "README claims {m.group(1)} scenarios; the corpus "
                         f"holds {corpus}".replace("{m.group(1)}",
                                                   m.group(1)))

    def test_readme_k8s_table_lists_every_registered_k8s_tool(self):
        # every k8s_* tool in the registry must appear in README's
        # Kubernetes rows — new tools must be added there, not forgotten
        readme = open(os.path.join(REPO, "README.md"),
                      encoding="utf-8").read()
        for tool in get_tools():
            if tool.name.startswith("k8s_"):
                self.assertIn(f"`{tool.name}`", readme,
                              f"{tool.name} is registered but missing from "
                              "README's Kubernetes tool table")

    def test_audit_path_is_not_split_across_lines(self):
        # "~/.devops-ai-agent/\n  audit.jsonl" reads as a wrong path when
        # copied; the path must stay on one line
        readme = open(os.path.join(REPO, "README.md"), encoding="utf-8").read()
        self.assertNotIn(
            ".devops-ai-agent/\n  audit.jsonl", readme,
            "the audit path is split across lines — keep it on one line")
        self.assertIn("audit.jsonl", readme)

    def test_readme_badge_matches_discovered_test_count(self):
        # the badge number must equal what test discovery actually collects
        import unittest
        loader = unittest.TestLoader()
        suite = loader.discover(os.path.join(REPO, "tests"))
        discovered = suite.countTestCases()
        readme = open(os.path.join(REPO, "README.md"),
                      encoding="utf-8").read()
        m = re.search(r"tests-(\d+)%20offline", readme)
        self.assertIsNotNone(m, "test badge not found in README")
        self.assertEqual(int(m.group(1)), discovered,
                         f"README badge claims {m.group(1)} offline tests; "
                         f"discovery collects {discovered}")

    def test_readme_per_domain_counts_sum_to_registry_total(self):
        # every "(N tools)" pair in README's domain list must sum to the
        # registry total, and Kubernetes specifically must match
        readme = open(os.path.join(REPO, "README.md"),
                      encoding="utf-8").read()
        block = re.search(
            r"across sixteen domains \(registry-derived\):(.*?)`;",
            readme, re.S)
        self.assertIsNotNone(block, "README domain list not found")
        counts = [int(n) for n in
                  re.findall(r"\((\d+)\)", block.group(1))]
        self.assertEqual(sum(counts), _count(),
                         f"README domain counts {counts} sum to "
                         f"{sum(counts)}, registry has {_count()}")
        k8s_row = re.search(r"Kubernetes \((\d+)\)", block.group(1))
        self.assertEqual(int(k8s_row.group(1)),
                         sum(1 for t in get_tools()
                             if t.name.startswith("k8s_")),
                         "the Kubernetes domain count must match the "
                         "registry")

    def test_security_sections_agree_on_network_reach(self):
        # §6 must not claim zero internet access while §8 documents
        # internet-facing integrations; §5 must document the timestamp HMAC
        sec = open(os.path.join(REPO, "SECURITY.md"),
                   encoding="utf-8").read()
        self.assertNotIn("No tool talks to the internet", sec)
        self.assertNotIn("HMAC-SHA256 of the raw body", sec)
        self.assertIn("HMAC-SHA256 over the request body", sec)
        self.assertIn("AND the `X-Timestamp` value", sec)
        self.assertIn("sub-second timestamps", sec)
        self.assertIn("External network communication", sec)

    def test_domain_counts_match_registry_taxonomy(self):
        seen = False
        pattern = re.compile(
            r"(\d+)\s+real, read-only tools\s*\*{0,2}\s+across\s+"
            r"([a-z]+|\d+)\s+domains")
        word_numbers = {"eighteen": 18, "seventeen": 17, "sixteen": 16,
                        "fifteen": 15}
        for name in ("README.md",):
            with open(os.path.join(REPO, name), encoding="utf-8") as fh:
                for m in pattern.finditer(fh.read()):
                    seen = True
                    claimed = (word_numbers.get(m.group(2))
                               or int(m.group(2)))
                    self.assertEqual(claimed, _domains(),
                                     f"{name} claims {m.group(2)} domains; "
                                     f"the registry taxonomy has "
                                     f"{_domains()}")
        self.assertTrue(seen, "domain counts not found — pattern rotted")

    def test_registry_count_is_deterministic(self):
        # repeated reads (not reloads — tools self-register once) are stable
        self.assertEqual(len(get_tools()), _count())
        self.assertEqual(len(get_tools()), _count())

    def test_no_stale_references_to_old_counts(self):
        stale = re.compile(r"\b(58|61|70|76)\s+(?:real,\s*)?read-only tools\b")
        for name in ("README.md", "INTEGRATION.md", "GETTING_STARTED.md",
                     "USAGE_GUIDE.md", "webui/README.md"):
            path = os.path.join(REPO, name)
            with open(path, encoding="utf-8") as fh:
                for i, line in enumerate(fh, 1):
                    m = stale.search(line)
                    if m:
                        self.fail(f"{name}:{i} still claims "
                                  f"{m.group(1)} tools")


class WebUiCountTests(unittest.TestCase):
    """The dashboard badge counts what it actually offers."""

    def test_mode_list_counts_match(self):
        from agent.modes import MODES, tools_for_mode
        from tools.registry import get_tools
        all_tools = get_tools()
        for mode, spec in MODES.items():
            active = tools_for_mode(mode, all_tools)
            if spec["tool_prefixes"] is None:
                self.assertEqual(len(active), len(all_tools))
            else:
                self.assertLessEqual(len(active), len(all_tools))


if __name__ == "__main__":
    unittest.main()
