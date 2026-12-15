"""Deterministic Kubernetes RCA engine — evidence in, verdict out.

This module is the analysis core of the RCA upgrade (the "SRE playbook"
layer). It contains NO I/O and NO model calls: it takes already-collected
evidence strings (exactly what the read-only k8s tools return — kubectl
JSON, logs, event text) and matches them against a catalog of failure
signatures. Its contract is the antidote to hallucinated root causes:

- every claim in the output cites the evidence that produced it
  (source + verbatim snippet);
- confidence is DERIVED from the evidence (high/medium/low by how many
  independent signals matched), never asserted;
- alternative explanations are tracked explicitly (confirmed / refuted /
  unknown) instead of being silently dropped;
- when the evidence is insufficient the verdict is "unknown" plus a list
  of WHAT is missing — the engine never guesses to fill a report;
- a healthy workload matches no failure signature and is reported as
  such (a negative control, not a generic suggestion).

The engine is pure: deterministic, offline, unit-testable. tools/rca_tools.py
wraps it in registered read-only tools that collect the evidence by running
the existing kubectl tools; eval/ runs the catalog against fixture
scenarios to measure accuracy and prevent regressions.
"""

from __future__ import annotations

import json
import re

# The severity ladder for confidence, aligned with the investigation
# record's CONFIDENCE_LEVELS (high > medium > low).
CONFIDENCE_ORDER = ("low", "medium", "high")

# Exit codes with well-known meanings (container exit codes, not shell).
_EXIT_MEANINGS = {
    0: "clean exit",
    1: "application error (general failure)",
    126: "command found but not executable",
    127: "command not found",
    137: "SIGKILL — OOMKill or external kill (needs corroboration)",
    139: "segmentation fault (SIGSEGV)",
    143: "SIGTERM — graceful termination",
}


def _safe_json(text: str | None) -> dict | None:
    """Parse kubectl JSON if the evidence string is JSON; None otherwise."""
    if not text or not text.strip():
        return None
    # kubectl output via read_command_output starts with "$ kubectl …"
    start = text.find("{")
    if start < 0:
        return None
    try:
        data = json.loads(text[start:])
        return data if isinstance(data, dict) else None
    except (json.JSONDecodeError, ValueError):
        return None


def _events_text(evidence: dict) -> str:
    return evidence.get("events") or ""


def _container_statuses(pod: dict | None) -> list[dict]:
    return (
        ((pod or {}).get("status") or {}).get("containerStatuses") or []
    )


def _waiting_reason(cs: dict) -> str | None:
    return ((cs.get("state") or {}).get("waiting") or {}).get("reason")


def _last_terminated(cs: dict) -> dict | None:
    return (cs.get("lastState") or {}).get("terminated")


def _find_events(events: str, *patterns: str) -> list[str]:
    """Event lines matching any of the patterns (case-insensitive)."""
    hits = []
    for line in events.splitlines():
        low = line.lower()
        if any(p.lower() in low for p in patterns):
            hits.append(line.strip())
    return hits


def _quote_raw(raw: str | None, pattern: str) -> str | None:
    """Extract a VERBATIM snippet from raw evidence matching `pattern`.

    Citations must be quotable: an engineer must be able to grep the raw
    kubectl output and find exactly what the engine cites. If the pattern
    does not match (formatting variance), the caller cites nothing rather
    than paraphrasing — honesty over completeness.
    """
    if not raw:
        return None
    m = re.search(pattern, raw)
    return m.group(0) if m else None


class Diagnosis:
    """Accumulates evidence matches for one investigation run."""

    def __init__(self, failure_mode: str) -> None:
        self.failure_mode = failure_mode
        self.root_cause_category = "unknown"
        self.summary_parts: list[str] = []
        self.evidence: list[dict] = []
        self.hypotheses: list[dict] = []
        self.missing_evidence: list[str] = []
        self.next_steps: list[str] = []
        self._has_primary = False
        self._sources: set[str] = set()

    def cite(self, source: str, quote: str, primary: bool = False) -> None:
        """Record one matched piece of evidence (verbatim snippet)."""
        self.evidence.append({
            "source": source,
            "quote": quote.strip()[:300],
            "weight": "primary" if primary else "supporting",
        })
        self._sources.add(source)
        if primary:
            self._has_primary = True

    def hypothesize(self, statement: str, status: str, why: str) -> None:
        """Track an explanation — confirmed, refuted, or unknown."""
        self.hypotheses.append({
            "statement": statement,
            "status": status,          # confirmed | refuted | unknown
            "why": why,
        })

    def needs(self, what: str) -> None:
        self.missing_evidence.append(what)

    def suggest(self, step: str) -> None:
        self.next_steps.append(step)

    def _confidence(self) -> str:
        # Primary (definitive) signal alone earns medium; primary plus a
        # second independent source, or two independent sources, earn high.
        if self._has_primary and len(self._sources) >= 2:
            return "high"
        if self._has_primary:
            return "medium"
        if self.evidence:
            return "medium" if len(self._sources) >= 2 else "low"
        return "low"

    def render(self) -> dict:
        return {
            "failure_mode": self.failure_mode,
            "root_cause_category": self.root_cause_category,
            "summary": " ".join(self.summary_parts) or (
                "No failure signature matched the collected evidence."
                if self.failure_mode == "unknown" else ""
            ),
            "evidence": self.evidence,
            "hypotheses": self.hypotheses,
            "confidence": self._confidence(),
            "missing_evidence": self.missing_evidence,
            "next_steps": self.next_steps,
        }


def _container_window(raw: str | None, name: str, span: int = 800) -> str:
    """The raw-JSON window for ONE named container's status.

    Multi-container pods have several restartCount/exitCode fields; a
    bare regex would cite whichever comes FIRST (possibly a healthy
    container's). Anchoring after the container's own "name" fragment
    keeps every citation pinned to the container it describes. The
    window is verbatim raw text, so quotes stay grep-able.
    """
    if not raw or not name:
        return raw or ""
    anchor = re.search(r'"name"\s*:\s*"' + re.escape(name) + '"', raw)
    if not anchor:
        return raw
    return raw[anchor.start():anchor.start() + span]


def _claimed(d: Diagnosis) -> bool:
    """False when no signature has claimed the verdict yet."""
    return d.root_cause_category != "unknown"


def _match_probe_kill(d, evidence, pod, pvc, nodes, deployment,
                      previous_logs) -> bool:
    """Liveness/readiness probe failures killing or blocking the container."""
    probe_events = _find_events(_events_text(evidence),
                                "liveness probe failed",
                                "readiness probe failed", "probe failed")
    killing = _find_events(_events_text(evidence), "killing container")
    if not probe_events:
        return False
    claimed = not _claimed(d)
    for hit in probe_events[:3]:
        d.cite("events", hit, primary=True)
    for hit in killing[:2]:
        d.cite("events", hit)
    if claimed:
        d.failure_mode = "ProbeRestartLoop"
        d.root_cause_category = "probe-failure"
        d.summary_parts.append(
            "Kubelet is killing (or blocking) the container because its "
            "probe fails — the app is alive but unhealthy by the probe's "
            "definition."
        )
        d.hypothesize("The probe endpoint/timing is misconfigured (too "
                      "strict, or aimed at a slow path).", "confirmed",
                      "Probe-failure events in the evidence.")
        d.suggest("Compare the probe path/port/timeout with the app's real "
                  "startup and health behavior.")
    return True


def _match_oomkill(d, evidence, pod, pvc, nodes, deployment,
                   previous_logs) -> bool:
    """OOMKill (explicit) or ambiguous exit-137 kill; corroborates either way."""
    matched = False
    oom_confirmed = False
    raw_pod = evidence.get("pod_status")
    for cs in _container_statuses(pod or {}):
        last = _last_terminated(cs)
        reason = (last or {}).get("reason")
        exit_code = (last or {}).get("exitCode")
        # anchor the citation to THIS container's own JSON window
        window = _container_window(raw_pod, cs.get("name", ""))
        if reason == "OOMKilled":
            q = _quote_raw(window, r'"reason"\s*:\s*"OOMKilled"')
            if q:
                d.cite("pod-status", q, primary=True)
            matched = oom_confirmed = True
        elif exit_code == 137:
            q = _quote_raw(window, r'"exitCode"\s*:\s*137\b')
            if q:
                d.cite("pod-status", q)
            matched = True
        if (cs.get("restartCount") or 0) > 0 and _waiting_reason(cs) in (
                "CrashLoopBackOff", "Init:CrashLoopBackOff"):
            q = _quote_raw(window, r'"restartCount"\s*:\s*\d+')
            if q:
                d.cite("pod-status", q, primary=True)
    oom_events = [
        hit for hit in _find_events(
            _events_text(evidence), "oomkilled", "memory cgroup",
            "out of memory")
        # only POD-scoped OOM evidence claims the verdict — host/kernel
        # OOMs on nodes are a different incident and would otherwise be a
        # false positive against a healthy pod
        if "pod" in hit.lower()
    ]
    for hit in oom_events[:3]:
        d.cite("events", hit, primary=True)
        matched = oom_confirmed = True
    if not matched:
        return False
    if _claimed(d):
        return True   # corroborating cites only; the verdict is already owned
    d.failure_mode = "CrashLoopBackOff"
    if oom_confirmed:
        d.root_cause_category = "OOMKilled"
        d.summary_parts.append(
            "The container is crash-looping because it is being killed for "
            "exceeding its memory limit (OOMKilled)."
        )
        d.hypothesize("The container exceeds its memory limit and is "
                      "OOM-killed.", "confirmed",
                      "OOMKilled state and/or kernel OOM events are in the "
                      "evidence.")
        d.hypothesize("A non-OOM SIGKILL source (host action, probe).",
                      "refuted",
                      "An explicit OOMKilled reason or kernel OOM event "
                      "separates OOM kills from other SIGKILLs.")
        d.suggest("Raise the container's memory limit (or fix the leak) — "
                  "compare `kubectl top pod` usage against the limit.")
    else:
        d.root_cause_category = "sigkill-137-unconfirmed"
        d.summary_parts.append(
            "The container is crash-looping and exits with 137 (SIGKILL). "
            "OOMKill is the most likely cause, but no explicit OOM signal "
            "(terminated reason or kernel event) was collected."
        )
        d.hypothesize("OOMKill from exceeding the memory limit.",
                      "unknown",
                      "Exit 137 without an explicit OOMKilled reason is "
                      "ambiguous.")
        d.needs("Kernel OOM events or the terminated reason to confirm "
                "the OOMKill hypothesis.")
    return True


def _match_image_pull(d, evidence, pod, pvc, nodes, deployment,
                      previous_logs) -> bool:
    """ImagePullBackOff / ErrImagePull — categorize the exact pull failure."""
    reason_seen = None
    for cs in _container_statuses(pod or {}):
        wr_raw = _waiting_reason(cs) or ""
        # init containers report Init:ErrImagePull / Init:ImagePullBackOff;
        # classify as the underlying pull failure but QUOTE the raw reason
        wr = wr_raw.split(":", 1)[1] if wr_raw.startswith("Init:") else wr_raw
        if wr in ("ImagePullBackOff", "ErrImagePull", "CreateContainerError",
                  "CreateContainerConfigError"):
            reason_seen = wr
            q = _quote_raw(evidence.get("pod_status"),
                           r'"reason"\s*:\s*"' + re.escape(wr_raw) + '"')
            if q:
                d.cite("pod-status", q, primary=True)
    event_hits = _find_events(_events_text(evidence),
                              "failedtopullimage", "errimagepull",
                              "failed to pull", "manifest unknown",
                              "pull access denied", "unauthorized",
                              "authentication required", "toomanyrequests",
                              "rate limit")
    for hit in event_hits[:3]:
        d.cite("events", hit, primary=True)
    if reason_seen is None and not event_hits:
        return False
    if _claimed(d):
        return True
    d.failure_mode = "ImagePullBackOff"
    blob = ("\n".join(event_hits) or "").lower()
    if "toomanyrequests" in blob or "rate limit" in blob:
        d.root_cause_category = "image-pull-rate-limit"
        d.summary_parts.append(
            "The registry is rate-limiting image pulls (e.g. Docker Hub "
            "anonymous limits), so kubelet cannot pull the image."
        )
        d.suggest("Authenticate pulls (imagePullSecrets) or use a mirror.")
    elif "manifest unknown" in blob or "not found" in blob \
            or "does not exist" in blob:
        d.root_cause_category = "image-not-found"
        d.summary_parts.append(
            "The referenced image (or tag) does not exist in the registry — "
            "typically a typo'd name or a tag that was never pushed."
        )
        d.suggest("Verify the image name and tag in the pod spec exist in "
                  "the registry.")
    elif "unauthorized" in blob or "authentication required" in blob:
        d.root_cause_category = "image-pull-auth"
        d.summary_parts.append(
            "The registry rejected the pull as unauthorized — the image is "
            "private and valid imagePullSecrets are missing or expired."
        )
        d.suggest("Attach the correct imagePullSecret to the ServiceAccount "
                  "or verify the registry credentials.")
    else:
        d.root_cause_category = "image-pull-unknown"
        d.summary_parts.append(
            "kubelet cannot pull the image; the exact registry error is in "
            "the cited events."
        )
        d.suggest("Check the registry for the exact pull error.")
    d.hypothesize("The image reference (name/tag) in the pod spec is wrong "
                  "or unavailable.", "confirmed",
                  "ImagePullBackOff state and/or FailedToPullImage events.")
    d.needs("The exact image string from the pod spec to double-check "
            "against the registry.")
    return True


def _match_pending(d, evidence, pod, pvc, nodes, deployment,
                   previous_logs) -> bool:
    """Pending pod: the scheduling decision lives in events."""
    phase = ((pod or {}).get("status") or {}).get("phase")
    sched_events = _find_events(_events_text(evidence),
                                "failedscheduling", "unschedulable",
                                "nodes are available")
    init_crash = any(
        (_waiting_reason(cs) or "").startswith("Init:")
        for cs in _container_statuses(pod or {})
    )
    if init_crash:
        return False  # an init-container crash is a crash-loop, not a
        # scheduling problem — let the crashloop signature claim it
    if phase != "Pending" and not sched_events:
        return False   # a taint mention alone is not a scheduling verdict
    claimed = not _claimed(d)
    if claimed:
        d.failure_mode = "Pending"
    if sched_events:
        blob = "\n".join(sched_events).lower()
        for hit in sched_events[:3]:
            d.cite("events", hit, primary=True)
        if claimed:
            d.failure_mode = "Pending"
            if "insufficient" in blob:
                d.root_cause_category = "insufficient-capacity"
                d.summary_parts.append(
                    "The scheduler cannot fit the pod on any node — "
                    "requested CPU/memory exceeds free capacity."
                )
                d.suggest("Lower the requests, free capacity, or add a node.")
            elif "taint" in blob:
                d.root_cause_category = "taints-toleration"
                d.summary_parts.append(
                    "Every candidate node carries a taint the pod does not "
                    "tolerate."
                )
                d.suggest("Add the matching toleration or schedule onto "
                          "untainted nodes.")
            elif "affinity" in blob or "selector" in blob:
                d.root_cause_category = "affinity-mismatch"
                d.summary_parts.append(
                    "Node/pod affinity or anti-affinity rules exclude all "
                    "nodes."
                )
                d.suggest("Review the pod's affinity terms.")
            else:
                d.root_cause_category = "scheduling-unknown"
                d.summary_parts.append(
                    "The scheduler rejected the pod; the exact reason is in "
                    "the cited events."
                )
            d.hypothesize("The pod's requests or placement rules exclude "
                          "every node.", "confirmed",
                          "FailedScheduling events name the reason.")
    elif claimed:
        d.root_cause_category = "scheduling-unknown"
        d.summary_parts.append(
            "The pod is Pending but no scheduling events were collected — "
            "the events would name the scheduler's exact reason."
        )
        d.needs("Namespace events filtered to this pod — they carry the "
                "FailedScheduling reason.")
    q = _quote_raw(evidence.get("pod_status"), r'"phase"\s*:\s*"Pending"')
    if q:
        d.cite("pod-status", q, primary=claimed)
    if claimed and "waiting for a volume" in _events_text(evidence).lower():
        d.root_cause_category = "volume-binding"
        d.summary_parts.append(
            "The pod is waiting on volume binding/attach rather than "
            "scheduling capacity."
        )
    if claimed:
        d.needs("Node capacity (kubectl top nodes / describe node) to size "
                "a fix, if not already collected.")
    return True


def _match_volume(d, evidence, pod, pvc, nodes, deployment,
                  previous_logs) -> bool:
    """PVC / attach / mount failures."""
    pvc_json = pvc
    mount_events = _find_events(_events_text(evidence),
                                "failedattachvolume", "failedmount",
                                "volume bind", "waiting for a volume")
    pvc_pending = bool(pvc_json) and (
        (pvc_json.get("status") or {}).get("phase") == "Pending"
    )
    if not mount_events and not pvc_pending:
        return False
    claimed = not _claimed(d)
    for hit in mount_events[:3]:
        d.cite("events", hit, primary=True)
    if pvc_pending:
        q = _quote_raw(evidence.get("pvc"), r'"phase"\s*:\s*"Pending"')
        if q:
            d.cite("pvc", q, primary=True)
    if claimed:
        d.failure_mode = "VolumeMountFailure"
        if pvc_pending:
            d.root_cause_category = "pvc-pending"
            d.summary_parts.append(
                "A PersistentVolumeClaim the pod uses is still Pending — no "
                "volume was provisioned/bound, so the pod cannot start."
            )
            d.hypothesize("No StorageClass/provisioner can satisfy the "
                          "claim.", "confirmed",
                          "PVC phase=Pending with binding events.")
            d.suggest("Check the PVC events and the StorageClass "
                      "provisioner; verify capacity exists.")
        else:
            d.root_cause_category = "volume-attach-mount"
            d.summary_parts.append(
                "The volume attached to this pod failed to attach or mount "
                "on the node."
            )
            d.suggest("Inspect the cited events for the attach/mount error "
                      "and the node's volume plugin state.")
    return True


def _match_service_endpoints(d, evidence, pod, pvc, nodes, deployment,
                             previous_logs) -> bool:
    """Service with NO ready backends — 'connection refused' decoded.

    An Endpoints object without subsets (or with empty subsets) means no
    pod matches the selector AND is ready. The absence itself is the
    evidence: we cite the object's own name fragment, verbatim.
    """
    ep = _safe_json(evidence.get("endpoints"))
    raw_endpoints = evidence.get("endpoints")
    if not ep or not ep.get("items"):
        return False
    empty = []
    for item in ep.get("items", []):
        name = (item.get("metadata") or {}).get("name", "?")
        subsets = item.get("subsets")
        if not subsets or all(
            not (s.get("addresses") or []) for s in subsets
        ):
            empty.append(name)
    if not empty:
        return False
    claimed = not _claimed(d)
    for name in empty[:3]:
        q = _quote_raw(raw_endpoints, r'"name"\s*:\s*"' + re.escape(name)
                       + '"')
        if q:
            d.cite("endpoints", q, primary=True)
    # healthy-looking pods + empty endpoints = selector mismatch, the
    # strongest version of this diagnosis — cite the pods' health verbatim
    if claimed and pod:
        q = _quote_raw(evidence.get("pod_status"),
                       r'"phase"\s*:\s*"Running"')
        if q:
            d.cite("pod-status", q)
    if claimed:
        d.failure_mode = "ServiceNoEndpoints"
        d.root_cause_category = "service-no-endpoints"
        d.summary_parts.append(
            "The Service has NO ready endpoints — every request to it "
            "fails (connection refused / no endpoints available). Causes, "
            "in order of likelihood: the backing pods are not Ready, the "
            "Service selector does not match the pods' labels, or the "
            "targetPort does not match the container port."
        )
        d.hypothesize("Backing pods are failing or not Ready.",
                      "confirmed" if d.failure_mode in (
                          "CrashLoopBackOff", "Pending", "ProbeRestartLoop",
                      ) else "unknown",
                      "No endpoints exist when no pod both matches the "
                      "selector and passes readiness.")
        d.hypothesize("The Service selector does not match the pod labels.",
                      "unknown",
                      "Check selector vs pod labels when pods look healthy.")
        d.suggest("Compare the Service's selector with the pods' labels, "
                  "and check pod readiness (rca_pod_investigate on a "
                  "backing pod).")
        d.needs("The Service's selector and the pods' labels to separate "
                "readiness failure from selector mismatch.")
    return True


def _match_node_not_ready(d, evidence, pod, pvc, nodes, deployment,
                          previous_logs) -> bool:
    """Node conditions — NotReady / pressure."""
    nodes_json = nodes
    bad_nodes = []
    for item in (nodes_json or {}).get("items", []):
        name = item.get("metadata", {}).get("name", "?")
        for cond in (item.get("status") or {}).get("conditions") or []:
            if cond.get("type") == "Ready" and cond.get("status") != "True":
                bad_nodes.append((name, cond.get("status"),
                                  cond.get("message")
                                  or cond.get("reason") or ""))
    ready_events = _find_events(_events_text(evidence), "nodenotready",
                                "node is not ready")
    if not bad_nodes and not ready_events:
        return False
    claimed = not _claimed(d)
    raw_nodes = evidence.get("nodes")
    for name, status, message in bad_nodes[:3]:
        q = None
        if message:
            q = _quote_raw(raw_nodes, re.escape(message))
        if not q and status:
            q = _quote_raw(raw_nodes, r'"type"\s*:\s*"Ready",\s*'
                                      r'"status"\s*:\s*"' + status + '"')
        if q:
            d.cite("nodes", q, primary=True)
    for hit in ready_events[:3]:
        d.cite("events", hit, primary=claimed)
    if claimed:
        d.failure_mode = "NodeNotReady"
        d.root_cause_category = "node-not-ready"
        d.summary_parts.append(
            "One or more nodes are NotReady (kubelet heartbeat lost or "
            "pressure conditions), which explains pod eviction, restart and "
            "scheduling symptoms on them."
        )
        d.hypothesize("Kubelet lost contact (network) or the node is under "
                      "pressure.", "confirmed",
                      "Ready condition != True in the node status.")
        d.suggest("Inspect the node (kubelet status, disk pressure, kernel "
                  "events); drain its workloads if it stays down.")
    return True


def _match_deployment(d, evidence, pod, pvc, nodes, deployment,
                      previous_logs) -> bool:
    """Deployment-level failures: quota, rollout stall; corroborates pod verdicts."""
    deployment_json = deployment
    rs_json = _safe_json(evidence.get("replicasets"))

    # ReplicaSet rollout-stall: the newest revision has 0 ready replicas
    # while an older revision still serves — the classic stuck rollout.
    rs_stall = None
    if rs_json:
        for item in rs_json.get("items", []):
            spec_r = (item.get("spec") or {}).get("replicas") or 0
            ready = ((item.get("status") or {}).get("readyReplicas")) or 0
            name = (item.get("metadata") or {}).get("name", "?")
            revision = ((item.get("metadata") or {}).get("annotations")
                        or {}).get(
                "deployment.kubernetes.io/revision", "?")
            if spec_r and not ready:
                rs_stall = (name, revision, spec_r)
                break
    if rs_stall:
        raw_rs = evidence.get("replicasets")
        q = _quote_raw(raw_rs, r'"readyReplicas"\s*:\s*0|"name"\s*:\s*"'
                       + re.escape(rs_stall[0]) + '"')
        if q:
            d.cite("replicasets", q, primary=True)
        q = _quote_raw(raw_rs, r'"deployment.kubernetes.io/revision"\s*:\s*"'
                       + re.escape(rs_stall[1]) + '"')
        if q:
            d.cite("replicasets", q)
    if not deployment_json:
        if rs_stall and not _claimed(d):
            d.failure_mode = "RolloutStalled"
            d.root_cause_category = "rollout-stalled-replicaset"
            d.summary_parts.append(
                "The rollout is stuck: the new ReplicaSet "
                f"({rs_stall[0]}, revision {rs_stall[1]}) has 0 ready "
                "replicas while an older revision still serves traffic — "
                "the pods it creates are failing; run rca_pod_investigate "
                "on one."
            )
            return True
        return False
    status = deployment_json.get("status") or {}
    unavailable = status.get("unavailableReplicas")
    conditions = status.get("conditions") or []
    quota_events = _find_events(_events_text(evidence),
                                "exceeded quota", "forbidden: quotas",
                                "insufficient quota")
    available_false = any(
        c.get("type") == "Available" and c.get("status") == "False"
        for c in conditions
    )
    if (unavailable is None and not quota_events and not available_false
            and not rs_stall):
        return False
    claimed = not _claimed(d)
    if quota_events:
        for hit in quota_events[:2]:
            d.cite("events", hit, primary=True)
    if available_false:
        cond = next(c for c in conditions if c.get("type") == "Available")
        q = _quote_raw(evidence.get("deployment_status"),
                       re.escape(cond.get("message") or "Available"))
        if q:
            d.cite("deployment", q, primary=True)
    if isinstance(unavailable, int) and unavailable > 0:
        q = _quote_raw(evidence.get("deployment_status"),
                       r'"unavailableReplicas"\s*:\s*\d+')
        if q:
            d.cite("deployment", q)
    if claimed:
        d.failure_mode = "DeploymentDegraded"
        if quota_events:
            d.root_cause_category = "quota-exceeded"
            d.summary_parts.append(
                "The ReplicaSet cannot create pods: the namespace quota is "
                "exhausted."
            )
            d.suggest("Raise the ResourceQuota or reduce requests/replicas.")
        elif rs_stall:
            d.root_cause_category = "rollout-stalled-replicaset"
            d.summary_parts.append(
                "The rollout is stuck: the new ReplicaSet "
                f"({rs_stall[0]}, revision {rs_stall[1]}) has 0 ready "
                "replicas while an older revision still serves — the pods "
                "it creates fail; run rca_pod_investigate on one."
            )
            d.suggest("Read the failing pod's RCA (rca_pod_investigate) — "
                      "the Deployment is only the messenger.")
        else:
            d.root_cause_category = "rollout-degraded"
            d.summary_parts.append(
                "The Deployment reports fewer ready pods than desired — the "
                "rollout is degraded."
            )
            d.suggest("Check the pods this Deployment creates "
                      "(rca_pod_investigate on a failing one).")
    d.hypothesize("Pods the Deployment creates are failing (crash/pull/"
                  "schedule) — the Deployment is the messenger.",
                  "confirmed" if d.failure_mode in (
                      "CrashLoopBackOff", "ImagePullBackOff", "Pending",
                      "ProbeRestartLoop") else "unknown",
                  "Deployment unavailability follows from the pod-level "
                  "failure mode in this evidence set.")
    return True


def _match_crashloop(d, evidence, pod, pvc, nodes, deployment,
                     previous_logs) -> bool:
    """Generic CrashLoopBackOff: classify leftovers by exit code + logs."""
    if _claimed(d):
        return False  # a more specific matcher (OOM, probe...) owns the verdict
    looping = False
    exit_code = None
    is_init = False
    raw_pod = evidence.get("pod_status")
    for cs in _container_statuses(pod or {}):
        restarts = cs.get("restartCount") or 0
        waiting = _waiting_reason(cs) or ""
        if waiting == "CrashLoopBackOff" or waiting.startswith("Init:") or (
            restarts > 0 and _last_terminated(cs)
        ):
            looping = True
            is_init = is_init or waiting.startswith("Init:")
            window = _container_window(raw_pod, cs.get("name", ""))
            q = _quote_raw(window, r'"restartCount"\s*:\s*\d+')
            if q:
                d.cite("pod-status", q, primary=True)
            last = _last_terminated(cs)
            if last is not None:
                exit_code = last.get("exitCode")
                q = _quote_raw(window, r'"exitCode"\s*:\s*\d+')
                if q:
                    d.cite("pod-status", q)
    if not looping:
        return False
    d.failure_mode = "CrashLoopBackOff"
    if is_init:
        d.summary_parts.append(
            "The failure is in an INIT container — the main container never "
            "starts."
        )
    tail = (previous_logs or "").strip().lower()
    app_error = any(marker in tail for marker in
                    ("traceback", "exception", "error:", "panic:",
                     "fatal:", "segmentation fault", "unhandled"))
    if app_error:
        last_lines = [ln for ln in (previous_logs or "").strip().splitlines()
                      if ln.strip()][-3:]
        for ln in last_lines:
            d.cite("previous-logs", ln)
        d.root_cause_category = "application-error"
        d.summary_parts.append(
            "The application itself is crashing on startup (the previous "
            "container's log tail shows the failing error)."
        )
        d.hypothesize("An application-level error (bad config, dependency, "
                      "unhandled exception) crashes the process.",
                      "confirmed",
                      "Error patterns in the previous container's logs.")
    elif exit_code == 127:
        d.root_cause_category = "command-not-found"
        d.summary_parts.append(
            "The container's command/binary does not exist (exit 127)."
        )
        d.hypothesize("The image's entrypoint/command path is wrong.",
                      "confirmed", "Exit code 127.")
    elif exit_code == 126:
        d.root_cause_category = "command-not-executable"
        d.summary_parts.append(
            "The container's command exists but is not executable (exit 126)."
        )
    elif exit_code == 137:
        d.root_cause_category = "sigkill-external"
        d.summary_parts.append(
            "The container is SIGKILLed (exit 137) without an OOMKilled "
            "reason — killed externally (probe or host action)."
        )
        d.hypothesize("OOMKill", "unknown",
                      "Exit 137 without an explicit OOMKilled reason is "
                      "ambiguous; check the kernel events.")
    elif exit_code == 143:
        d.root_cause_category = "sigterm-repeated"
        d.summary_parts.append(
            "The container exits 143 (SIGTERM) repeatedly — something "
            "terminates it during startup (lifecycle hook, sidecar "
            "shutdown, or an explicit kill)."
        )
        d.hypothesize("A lifecycle preStop/termination handler or manager "
                      "is stopping the process.", "unknown",
                      "Exit 143 = SIGTERM; the source is not in this "
                      "evidence.")
    elif exit_code is not None:
        d.root_cause_category = "application-error"
        d.summary_parts.append(
            f"The application exits with code {exit_code} on startup."
        )
    else:
        d.root_cause_category = "unknown"
    d.suggest("Read the previous container's full logs (kubectl logs "
              "--previous) around the last crash and fix the startup "
              "failure the error names.")
    if not previous_logs:
        d.needs("Previous container logs — this verdict is built without "
                "them and confidence stays limited.")
    return True


def _match_healthy(d, evidence, pod, pvc, nodes, deployment,
                   previous_logs) -> bool:
    """Negative control: a healthy workload matches no failure signature."""
    phase = ((pod or {}).get("status") or {}).get("phase")
    restarts = sum((cs.get("restartCount") or 0)
                   for cs in _container_statuses(pod or {}))
    if phase in ("Running", "Succeeded") and restarts == 0:
        raw_pod = evidence.get("pod_status")
        q1 = _quote_raw(raw_pod, r'"phase"\s*:\s*"' + phase + '"')
        if q1:
            d.cite("pod-status", q1, primary=True)
        q2 = _quote_raw(raw_pod, r'"restartCount"\s*:\s*0')
        if q2:
            d.cite("pod-status", q2)
        d.failure_mode = "Healthy"
        d.root_cause_category = "none-detected"
        d.summary_parts.append(
            "No failure signature matched: the workload looks healthy in "
            "the collected evidence."
        )
        return True
    return False


# Precedence by specificity: probe events explain kill loops better than
# the bare exit code; OOM beats the generic crash classifier; crashloop
# classifies only what is left. Later matchers corroborate, not overwrite.
SIGNATURES = (
    _match_probe_kill,
    _match_oomkill,
    _match_image_pull,
    _match_volume,
    _match_pending,
    _match_service_endpoints,
    _match_node_not_ready,
    _match_deployment,
    _match_crashloop,
)


def diagnose(evidence: dict) -> dict:
    """Run the signature catalog over an evidence bundle.

    `evidence` maps sources to the exact strings the read-only tools
    return: pod_status (kubectl JSON), logs, previous_logs, events,
    deployment_status (kubectl JSON), nodes (kubectl JSON), pvc (kubectl
    JSON). Any key may be absent — the engine records what is missing.
    """
    pod = _safe_json(evidence.get("pod_status"))
    deployment = _safe_json(evidence.get("deployment_status"))
    nodes = _safe_json(evidence.get("nodes"))
    pvc = _safe_json(evidence.get("pvc"))
    previous_logs = evidence.get("previous_logs")

    d = Diagnosis("unknown")
    matched = False
    for matcher in SIGNATURES:
        try:
            if matcher(d, evidence, pod, pvc, nodes, deployment,
                       previous_logs):
                matched = True
        except Exception:  # noqa: BLE001 — one bad signature must not
            continue      # kill the whole diagnosis; the rest still run
    if not matched:
        # negative control: report health as health, not as a guess
        matched = _match_healthy(d, evidence, pod, pvc, nodes, deployment,
                                 previous_logs)
    result = d.render()

    # Honest gap reporting: evidence the engine would have used, absent.
    for key, label in (
        ("pod_status", "pod status JSON"),
        ("events", "namespace events"),
        ("previous_logs", "previous container logs (--previous)"),
        ("logs", "current container logs"),
        ("deployment_status", "owning Deployment status"),
        ("nodes", "node conditions"),
        ("pvc", "PVC status"),
    ):
        if not evidence.get(key):
            result["missing_evidence"].append(
                f"{label} ({key}) not collected")
    return result


def render_diagnosis(result: dict) -> str:
    """Render a diagnosis dict as the text a model (or human) reads."""
    lines = [f"RCA verdict — failure_mode: {result['failure_mode']}",
             f"root_cause_category: {result['root_cause_category']}",
             f"confidence: {result['confidence']}",
             "", result["summary"] or "(no summary)"]
    if result["evidence"]:
        lines += ["", "Evidence:"]
        for e in result["evidence"]:
            lines.append(f"  [{e['source']}/{e['weight']}] {e['quote']}")
    if result["hypotheses"]:
        lines += ["", "Hypotheses considered:"]
        for h in result["hypotheses"]:
            lines.append(f"  [{h['status']}] {h['statement']} — {h['why']}")
    if result["missing_evidence"]:
        lines += ["", "Missing evidence (limits confidence):"]
        for m in result["missing_evidence"]:
            lines.append(f"  - {m}")
    if result["next_steps"]:
        lines += ["", "Recommended next steps (read-only until you act):"]
        for s in result["next_steps"]:
            lines.append(f"  - {s}")
    return "\n".join(lines)
