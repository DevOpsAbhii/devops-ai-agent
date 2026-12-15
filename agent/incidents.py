"""Incident intelligence: remember every concluded investigation, recall
similar ones during new ones.

Storage: one JSON file per incident under
~/.devops-ai-agent/incidents/ (override with DEVOPSIQ_INCIDENTS_DIR —
tests point this at tempdirs). An incident captures the STRUCTURED
outcome of an RCA: failure mode, root-cause category, cited evidence,
proposed remediation — plus, optionally, what actually worked (outcome),
which turns history into reusable operational knowledge.

Recall: similarity scoring between the current situation and stored
incidents — root-cause category match (strongest signal), failure-mode
match, and token overlap over the problem statements (Jaccard). The
model gets a recall tool so past knowledge participates in new
investigations instead of being re-derived from zero.

Read-only surface: the registered tools only READ the store. Writes
happen (a) automatically when an investigation concludes (best-effort —
an unwritable store never breaks a conclusion) and (b) through the
outcome updater, which is the only write API and is invoked by the CLI/
caller, never by the model.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from tools.sanitize import redact_secrets

_WORD = re.compile(r"[a-z0-9]{3,}")
_STOP = {
    "the", "and", "for", "with", "why", "what", "how", "pod", "pods",
    "this", "that", "from", "into", "not", "but", "our", "all", "any",
    "its", "has", "have", "was", "were", "are", "issue", "problem",
    "error", "failing",
}


def incidents_dir() -> str:
    return os.getenv(
        "DEVOPSIQ_INCIDENTS_DIR",
        str(Path.home() / ".devops-ai-agent" / "incidents"),
    )


def _tokens(text: str) -> set[str]:
    return {w for w in _WORD.findall((text or "").lower()) if w not in _STOP}


def save_incident(problem: str, diagnosis: dict | None = None,
                  evidence: list[dict] | None = None,
                  remediation: list[str] | None = None,
                  outcome: str | None = None,
                  source: str = "rca") -> str | None:
    """Persist one incident; returns its path, or None on failure (never
    raises — saving knowledge must not break an investigation)."""
    # Retention hygiene: incidents persist for a long time — every text
    # field is redacted with the same engine as tool output, so a secret
    # that slipped past one path is still not stored forever.
    problem = redact_secrets(problem or "")
    diagnosis = {
        k: redact_secrets(str(v)) if v is not None else v
        for k, v in (diagnosis or {}).items()
    }
    evidence = [
        {**e, "quote": redact_secrets(str(e.get("quote", "")))}
        for e in (evidence or [])
    ]
    remediation = [redact_secrets(str(r)) for r in (remediation or [])]
    try:
        record = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "problem": problem,
            "failure_mode": (diagnosis or {}).get("failure_mode"),
            "root_cause_category": (diagnosis or {}).get(
                "root_cause_category"),
            "confidence": (diagnosis or {}).get("confidence"),
            "summary": (diagnosis or {}).get("summary"),
            "evidence": evidence or [],
            "remediation": remediation or [],
            "outcome": outcome,
            "source": source,
        }
        directory = Path(incidents_dir())
        directory.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        slug = re.sub(r"[^a-z0-9]+", "-",
                      (problem or "incident").lower())[:40].strip("-")
        path = directory / f"incident-{stamp}-{slug or 'x'}.json"
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(record, fh, indent=1, ensure_ascii=False)
            fh.write("\n")
        return str(path)
    except OSError:
        return None


def update_outcome(path_or_prefix: str, outcome: str) -> bool:
    """Record what actually worked on a stored incident. Caller-driven."""
    if outcome not in ("resolved", "partial", "unresolved"):
        raise ValueError(
            "outcome must be resolved, partial, or unresolved")
    directory = Path(incidents_dir())
    for path in sorted(directory.glob("*.json")):
        if path.name.startswith(os.path.basename(path_or_prefix)):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                data["outcome"] = outcome
                data["outcome_ts"] = time.strftime(
                    "%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                path.write_text(json.dumps(data, indent=1,
                                           ensure_ascii=False) + "\n",
                                encoding="utf-8")
                return True
            except (OSError, json.JSONDecodeError):
                return False
    return False


def _similarity(problem: str, record: dict,
                category: str | None) -> tuple[float, bool]:
    """(0..1 score, weak_match flag) — category match dominates; tokens
    refine. A category-only match (zero problem-token overlap) is capped
    and flagged: the same category recurs across unrelated incidents."""
    score = 0.0
    if category and record.get("root_cause_category") == category:
        score += 0.5
    have = _tokens(problem)
    known = _tokens(record.get("problem") or "") | _tokens(
        record.get("summary") or "")
    overlap = (len(have & known) / len(have | known)) if have and known else 0.0
    score += 0.5 * overlap
    weak = score > 0 and overlap < 0.15   # matched on category alone
    return min(1.0, round(score, 3)), weak


def find_similar(problem: str, category: str | None = None,
                 limit: int = 3) -> list[dict]:
    """The most similar stored incidents, best first (never raises)."""
    results = []
    try:
        directory = Path(incidents_dir())
        for path in sorted(directory.glob("*.json"), reverse=True):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            score, weak = _similarity(problem, record, category)
            if score <= 0.05:
                continue
            results.append({
                "similarity": score,
                "weak_match": weak,
                "ts": record.get("ts"),
                "problem": record.get("problem"),
                "failure_mode": record.get("failure_mode"),
                "root_cause_category": record.get("root_cause_category"),
                "summary": record.get("summary"),
                "remediation": record.get("remediation") or [],
                "outcome": record.get("outcome") or "unknown",
                "file": path.name,
            })
    except OSError:
        return []
    results.sort(key=lambda r: (-r["similarity"], r["ts"] or ""),
                 reverse=False)
    results.sort(key=lambda r: -r["similarity"])
    return results[:max(1, limit)]


def render_recall(problem: str, category: str | None = None) -> str | None:
    """Human/model-readable recall text, or None when nothing matches."""
    hits = find_similar(problem, category)
    if not hits:
        return None
    lines = [f"Known similar incidents ({len(hits)}):"]
    for h in hits:
        prefix = ("  - [weak match — same category, different situation; "
                  "verify relevance] "
                  if h.get("weak_match") else
                  f"  - [{h['similarity']:.0%} match] ")
        lines.append(f"{prefix}{h['ts']} — {h['problem']}")
        lines.append(f"      root cause: {h['root_cause_category']} — "
                     f"{h['summary'] or '(no summary)'}")
        if h["remediation"]:
            lines.append(f"      fixed by: {h['remediation'][0]}"
                         + (" (+%d more)" % (len(h["remediation"]) - 1)
                            if len(h["remediation"]) > 1 else ""))
        outcome_note = ""
        if h["outcome"] == "unresolved":
            outcome_note = " — UNRESOLVED: treat as unverified knowledge"
        lines.append(f"      outcome: {h['outcome']}{outcome_note}")
    return "\n".join(lines)
