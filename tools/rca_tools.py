"""RCA orchestrator tools: one call runs a deep, deterministic dive.

The model used to investigate a crash-looping pod by hand: pod status →
logs → events → previous logs → deployment → nodes → metrics, each a
separate round trip through the model (slow, token-heavy, and the
reasoning to connect them lived in the model). These tools collapse that
into ONE call: they run the EXISTING read-only kubectl tools directly
(reuse, not duplication — no new kubectl invocations are defined here),
tolerate partial failures gracefully, feed the collected evidence through
the deterministic engine in tools/rca.py, and return a structured verdict
whose every claim cites real evidence.

Read-only guarantee: everything here runs the same allowlisted kubectl
argv templates as tools/kubernetes.py — nothing new is executed, nothing
mutates, and no Kubernetes Secret values are ever requested.
"""

from __future__ import annotations

import json

from tools.base import Tool
from tools.kubernetes import (
    _check_name,
    _k8s_deployment_status,
    _k8s_endpoints,
    _k8s_events,
    _k8s_ingress,
    _namespace,
    _k8s_pod_logs,
    _k8s_pod_previous_logs,
    _k8s_pod_status,
    _k8s_pods,
    _k8s_pvc,
    _k8s_replicasets,
    _k8s_top_pods,
)
from tools.rca import _safe_json, diagnose, render_diagnosis
from tools.registry import register

_NAMESPACE_RE_NOTE = "names are validated by the underlying tools"


def _collect_pod_evidence(pod: str, namespace: str,
                          previous: bool = True) -> tuple[dict, list[str]]:
    """Run every relevant read-only source; tolerate partial failures.

    Returns (evidence, notes). Each failed source is ABSENT from evidence
    (the engine reports it as missing) and explained in notes — a cluster
    hiccup on one query must not sink the whole diagnosis.
    """
    evidence: dict[str, str] = {}
    notes: list[str] = []
    steps = [
        ("pod_status", _k8s_pod_status, {"pod": pod, "namespace": namespace}),
        ("logs", _k8s_pod_logs, {"pod": pod, "namespace": namespace}),
        ("events", _k8s_events, {"namespace": namespace, "involving": pod}),
    ]
    if previous:
        steps.append(("previous_logs", _k8s_pod_previous_logs,
                      {"pod": pod, "namespace": namespace}))
    for key, fn, args in steps:
        try:
            evidence[key] = fn(args)
        except Exception as exc:  # noqa: BLE001 — partial failure tolerated
            notes.append(f"{key}: unavailable ({type(exc).__name__}: {exc})")

    # Owner Deployment → its status (rollout/quota evidence)
    owner = None
    pod_json = _safe_json(evidence.get("pod_status"))
    for ref in ((pod_json or {}).get("metadata") or {}).get(
            "ownerReferences", []) or []:
        if ref.get("kind") == "Deployment":
            owner = ref.get("name")
            break
    if owner:
        try:
            evidence["deployment_status"] = _k8s_deployment_status(
                {"deployment": owner, "namespace": namespace})
        except Exception as exc:  # noqa: BLE001
            notes.append(f"deployment_status: unavailable "
                         f"({type(exc).__name__}: {exc})")

    # PVC claims referenced by the pod
    for volume in ((pod_json or {}).get("spec") or {}).get("volumes", []) or []:
        claim = ((volume.get("persistentVolumeClaim") or {}).get("claimName"))
        if claim:
            try:
                evidence["pvc"] = _k8s_pvc({"name": claim,
                                            "namespace": namespace})
            except Exception as exc:  # noqa: BLE001
                notes.append(f"pvc: unavailable ({type(exc).__name__}: {exc})")
            break

    # Resource metrics (optional: needs metrics-server)
    try:
        evidence["metrics"] = _k8s_top_pods({"namespace": namespace})
    except Exception as exc:  # noqa: BLE001
        notes.append(f"metrics: unavailable ({type(exc).__name__}: {exc})")
    return evidence, notes


def _rca_pod_investigate(args: dict) -> str:
    pod = _check_name(args.get("pod"), "pod")       # fail fast: validated
    namespace = _namespace(args)                    # exactly like the k8s tools
    args = {"pod": pod, "namespace": namespace}
    previous = args.get("previous_logs", True) is not False
    evidence, notes = _collect_pod_evidence(pod, namespace, previous=previous)
    result = diagnose({
        "pod_status": evidence.get("pod_status"),
        "logs": evidence.get("logs"),
        "previous_logs": evidence.get("previous_logs"),
        "events": evidence.get("events"),
        "deployment_status": evidence.get("deployment_status"),
        "pvc": evidence.get("pvc"),
        "nodes": evidence.get("nodes"),
    })
    report = [
        f"Deep RCA for pod {pod} (namespace {namespace}) — collected "
        f"{len(evidence)} evidence source(s) via read-only kubectl.",
    ]
    if notes:
        report.append("Collection notes: " + "; ".join(notes))
    report.append("")
    report.append(render_diagnosis(result))
    # Incident intelligence: past incidents similar to THIS verdict join
    # the report — history participates in the investigation.
    try:
        from agent.incidents import render_recall
        recall = render_recall(
            f"{pod} {result.get('summary', '')}",
            result.get("root_cause_category"))
        if recall:
            report.append("")
            report.append(recall)
    except Exception:  # noqa: BLE001 — recall must never break an RCA
        pass
    if evidence.get("metrics"):
        report.append("")
        report.append("Resource metrics (kubectl top pods):")
        report.append(evidence["metrics"])
    return "\n".join(report)[:8000]


RCA_POD_INVESTIGATE = Tool(
    name="rca_pod_investigate",
    description=(
        "Run a DEEP deterministic root-cause investigation of one pod in a "
        "single call: collects pod status, current and previous container "
        "logs, namespace events, the owning Deployment's status, PVC state "
        "and resource metrics via the read-only kubectl tools, then matches "
        "the evidence against failure signatures (OOMKilled, application "
        "error, ImagePullBackOff causes, probe kills, Pending/scheduling, "
        "PVC binding, NodeNotReady, deployment quota). Returns a structured "
        "verdict: failure mode, root-cause category, cited evidence, "
        "alternative hypotheses (confirmed/refuted), confidence "
        "(evidence-derived), missing evidence, and next steps. Use THIS "
        "before hand-walking the individual k8s_* tools for a failing "
        "pod. Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {
            "pod": {"type": "string", "description": "Name of the pod."},
            "namespace": {
                "type": "string",
                "description": "Namespace of the pod (default: \"default\").",
            },
            "previous_logs": {
                "type": "boolean",
                "default": True,
                "description": "Also fetch the crashed container's previous "
                "logs (kubectl logs --previous).",
            },
        },
        "required": ["pod"],
        "additionalProperties": False,
    },
    executor=_rca_pod_investigate,
)


def _rca_deployment_investigate(args: dict) -> str:
    deployment = _check_name(args.get("deployment"), "deployment")
    namespace = _namespace(args)
    evidence: dict[str, str] = {}
    notes: list[str] = []
    steps = [
        ("deployment_status", _k8s_deployment_status,
         {"deployment": deployment, "namespace": namespace}),
        ("events", _k8s_events, {"namespace": namespace,
                                 "involving": deployment}),
        ("replicasets", _k8s_replicasets, {"namespace": namespace}),
        ("endpoints", _k8s_endpoints, {"namespace": namespace}),
        ("ingress", _k8s_ingress, {"namespace": namespace}),
        ("pods", _k8s_pods, {"namespace": namespace}),
    ]
    for key, fn, a in steps:
        try:
            evidence[key] = fn(a)
        except Exception as exc:  # noqa: BLE001 — partial tolerated
            notes.append(f"{key}: unavailable ({type(exc).__name__}: {exc})")
    result = diagnose({
        "deployment_status": evidence.get("deployment_status"),
        "events": evidence.get("events"),
        "replicasets": evidence.get("replicasets"),
        "endpoints": evidence.get("endpoints"),
    })
    report = [
        f"RCA for Deployment {deployment} (namespace {namespace}) — "
        f"collected {len(evidence)} evidence source(s).",
    ]
    if notes:
        report.append("Collection notes: " + "; ".join(notes))
    report.append("")
    report.append(render_diagnosis(result))
    if evidence.get("pods"):
        report.append("")
        report.append("Pods in the namespace (look for this Deployment's "
                      "pods; run rca_pod_investigate on a failing one):")
        report.append(evidence["pods"][:2000])
    return "\n".join(report)[:8000]


RCA_DEPLOYMENT_INVESTIGATE = Tool(
    name="rca_deployment_investigate",
    description=(
        "Deterministic root-cause investigation of a failing Deployment in "
        "one call: collects the Deployment status, its events and the "
        "namespace pods via read-only kubectl, and matches deployment-level "
        "signatures (quota exhaustion, rollout stall, Available=False). "
        "Returns a structured verdict with cited evidence, hypotheses, "
        "confidence and next steps; when the fault is at the POD level the "
        "verdict says so and points at rca_pod_investigate for the failing "
        "pod. Read-only."
    ),
    parameters={
        "type": "object",
        "properties": {
            "deployment": {
                "type": "string",
                "description": "Name of the Deployment.",
            },
            "namespace": {
                "type": "string",
                "description": "Namespace (default: \"default\").",
            },
        },
        "required": ["deployment"],
        "additionalProperties": False,
    },
    executor=_rca_deployment_investigate,
)

register(RCA_POD_INVESTIGATE)
register(RCA_DEPLOYMENT_INVESTIGATE)
