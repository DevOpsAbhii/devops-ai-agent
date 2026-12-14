"""The RCA evaluation harness: run the deterministic engine over the
committed scenario corpus and measure quality.

Measures (per objective 6):
- failure-mode accuracy        (exact match against the scenario's expect)
- root-cause accuracy          (exact match)
- confidence honesty           (verdict confidence >= the scenario minimum)
- evidence relevance           (every cited quote must exist VERBATIM in the
                                scenario's evidence — the anti-hallucination
                                check: the engine may only cite what it was
                                given)
- runtime                      (per scenario and total)

Usage:
    python eval/run_eval.py            # human report; exit 1 on any failure
    python eval/run_eval.py --json     # machine-readable report to stdout
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.rca import CONFIDENCE_ORDER, diagnose  # noqa: E402

SCENARIO_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "scenarios")

CONF_MIN = {"low": 0, "medium": 1, "high": 2}


def _evidence_blob(evidence: dict) -> str:
    return "\n".join(str(v) for v in evidence.values() if v)


def load_scenarios() -> list[dict]:
    paths = sorted(glob.glob(os.path.join(SCENARIO_DIR, "*.json")))
    scenarios = []
    for path in paths:
        with open(path) as fh:
            scenarios.append(json.load(fh))
    return scenarios


def check_scenario(scenario: dict) -> dict:
    """Run one scenario; return a result record (verdict + failures)."""
    expect = scenario["expect"]
    started = time.perf_counter()
    verdict = diagnose(scenario["evidence"])
    elapsed_ms = (time.perf_counter() - started) * 1000.0

    failures = []
    if verdict["failure_mode"] != expect["failure_mode"]:
        failures.append(
            f"failure_mode: expected {expect['failure_mode']!r}, "
            f"got {verdict['failure_mode']!r}")
    if verdict["root_cause_category"] != expect["root_cause_category"]:
        failures.append(
            f"root_cause_category: expected "
            f"{expect['root_cause_category']!r}, "
            f"got {verdict['root_cause_category']!r}")
    got = CONFIDENCE_ORDER.index(verdict["confidence"])
    want = CONFIDENCE_ORDER.index(expect["confidence_min"])
    if got < want:
        failures.append(
            f"confidence: expected >= {expect['confidence_min']}, "
            f"got {verdict['confidence']}")

    # Anti-hallucination: every cited quote must exist in the evidence.
    blob = _evidence_blob(scenario["evidence"])
    for cited in verdict["evidence"]:
        if cited["quote"] and cited["quote"] not in blob:
            failures.append(
                f"fabricated evidence: {cited['source']!r} cites text not "
                f"present in the scenario: {cited['quote'][:80]!r}")

    for source in expect.get("evidence_must_cite", []):
        if not any(c["source"] == source for c in verdict["evidence"]):
            failures.append(
                f"evidence_must_cite: {source!r} not cited by the verdict")

    return {
        "name": scenario["name"],
        "failure_mode": verdict["failure_mode"],
        "root_cause_category": verdict["root_cause_category"],
        "confidence": verdict["confidence"],
        "evidence_cited": len(verdict["evidence"]),
        "elapsed_ms": round(elapsed_ms, 2),
        "failures": failures,
        "passed": not failures,
    }


def run(scenarios: list[dict] | None = None) -> dict:
    scenarios = scenarios if scenarios is not None else load_scenarios()
    results = [check_scenario(s) for s in scenarios]
    passed = sum(1 for r in results if r["passed"])
    total_ms = round(sum(r["elapsed_ms"] for r in results), 2)
    modes = {}
    for r in results:
        modes[r["failure_mode"]] = modes.get(r["failure_mode"], 0) + 1
    return {
        "total": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "accuracy": round(passed / len(results), 4) if results else 0.0,
        "total_runtime_ms": total_ms,
        "verdict_modes": modes,
        "results": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true",
                        help="emit the full report as JSON")
    args = parser.parse_args()

    if not os.path.isdir(SCENARIO_DIR):
        print(f"no scenario dir at {SCENARIO_DIR} — run "
              "eval/gen_scenarios.py first", file=sys.stderr)
        return 1

    report = run()
    if args.json:
        print(json.dumps(report, indent=1))
    else:
        print(f"RCA evaluation: {report['passed']}/{report['total']} passed "
              f"(accuracy {report['accuracy']:.0%}, "
              f"{report['total_runtime_ms']}ms total)")
        for r in report["results"]:
            mark = "PASS" if r["passed"] else "FAIL"
            print(f"  [{mark}] {r['name']}: {r['failure_mode']} / "
                  f"{r['root_cause_category']} ({r['confidence']}, "
                  f"{r['elapsed_ms']}ms)")
            for f in r["failures"]:
                print(f"         - {f}")
    return 0 if report["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
