"""Generate the RCA evaluation scenario corpus (eval/scenarios/*.json).

One file per scenario. Each scenario bundles the evidence strings exactly
as the read-only tools return them (kubectl JSON / logs / events text)
and the expected verdict. The corpus is committed: it IS the regression
baseline. Re-run this generator to extend it.

Failure-mode matrix (7 signature families + controls):
  crashloop-oom (4)         crashloop-app (5)      imagepull (5)
  pending (5)               pvc (4)                node (4)
  deployment (4)            probe (2)              healthy (2)
  unknown (2)                                        → 37 scenarios
"""
import json
import os

OUT = os.path.join(os.path.dirname(__file__), "scenarios")


def pod(phase="Running", containers=()) -> str:
    return "$ kubectl get pod x -o json\n" + json.dumps(
        {"status": {"phase": phase, "containerStatuses": list(containers)}})


def cs(name="app", restarts=0, waiting=None, running=False,
       last=None) -> dict:
    c = {"name": name, "restartCount": restarts}
    if waiting:
        c["state"] = {"waiting": {"reason": waiting}}
    if running:
        c["state"] = {"running": {"startedAt": "2026-12-14T09:00:00Z"}}
    if last:
        c["lastState"] = {"terminated": last}
    return c


def oom_terminated():
    return {"reason": "OOMKilled", "exitCode": 137,
            "startedAt": "2026-12-14T09:00:00Z",
            "finishedAt": "2026-12-14T09:01:12Z"}


def ev(*lines) -> str:
    head = ("LAST SEEN  TYPE      REASON      OBJECT           MESSAGE")
    return head + "\n" + "\n".join(lines)


TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "main.py", line 12, in <module>\n'
    "    from config import SETTINGS\n"
    "ImportError: cannot import name 'SETTINGS' from 'config'"
)
NODE_NOT_READY = {"items": [{"metadata": {"name": "worker-1"},
                             "status": {"conditions": [
                                 {"type": "Ready", "status": "False",
                                  "message": "kubelet stopped posting "
                                             "status"}]}}]}
ALL_READY = {"items": [{"metadata": {"name": "worker-1"},
                        "status": {"conditions": [
                            {"type": "Ready", "status": "True"}]}}]}
PVC_PENDING = "$ kubectl get pvc data -o json\n" + json.dumps(
    {"status": {"phase": "Pending"}})

SCENARIOS = [
    # ---------------- crashloop-oom ----------------
    ("crashloop-oom-full", {
        "pod_status": pod(containers=[cs(restarts=9,
                                         waiting="CrashLoopBackOff",
                                         last=oom_terminated())]),
        "events": ev("5m  Warning  OOMKilled  pod/app  "
                     "Memory cgroup out of memory: Killed process 1"),
        "previous_logs": "2026-12-14T09:01:00 serving request 1024\n"
                         "2026-12-14T09:01:11 KILLED",
    }, "CrashLoopBackOff", "OOMKilled", "high", ["pod-status", "events"]),
    ("crashloop-oom-state-only", {
        "pod_status": pod(containers=[cs(restarts=9,
                                         waiting="CrashLoopBackOff",
                                         last=oom_terminated())]),
    }, "CrashLoopBackOff", "OOMKilled", "medium", ["pod-status"]),
    ("crashloop-oom-event-only", {
        "events": ev("5m  Warning  OOMKilled  pod/app  "
                     "Memory cgroup out of memory"),
    }, "CrashLoopBackOff", "OOMKilled", "medium", ["events"]),
    ("crashloop-exit137-ambiguous", {
        "pod_status": pod(containers=[cs(restarts=9,
                                         waiting="CrashLoopBackOff",
                                         last={"reason": "Error",
                                               "exitCode": 137})]),
    }, "CrashLoopBackOff", "sigkill-137-unconfirmed", "medium",
        ["pod-status"]),

    # ---------------- crashloop-app ----------------
    ("crashloop-app-traceback", {
        "pod_status": pod(containers=[cs(restarts=6,
                                         waiting="CrashLoopBackOff",
                                         last={"reason": "Error",
                                               "exitCode": 1})]),
        "previous_logs": TRACEBACK,
    }, "CrashLoopBackOff", "application-error", "high",
        ["pod-status", "previous-logs"]),
    ("crashloop-app-node-error", {
        "pod_status": pod(containers=[cs(restarts=3,
                                         waiting="CrashLoopBackOff",
                                         last={"reason": "Error",
                                               "exitCode": 1})]),
        "previous_logs": "FATAL: database password file not readable\n"
                         "exiting",
    }, "CrashLoopBackOff", "application-error", "high",
        ["pod-status", "previous-logs"]),
    ("crashloop-exit1-no-logs", {
        "pod_status": pod(containers=[cs(restarts=2,
                                         waiting="CrashLoopBackOff",
                                         last={"reason": "Error",
                                               "exitCode": 1})]),
    }, "CrashLoopBackOff", "application-error", "medium", ["pod-status"]),
    ("crashloop-exit127", {
        "pod_status": pod(containers=[cs(restarts=4,
                                         waiting="CrashLoopBackOff",
                                         last={"reason": "Error",
                                               "exitCode": 127})]),
    }, "CrashLoopBackOff", "command-not-found", "medium", ["pod-status"]),
    ("crashloop-exit126", {
        "pod_status": pod(containers=[cs(restarts=4,
                                         waiting="CrashLoopBackOff",
                                         last={"reason": "Error",
                                               "exitCode": 126})]),
    }, "CrashLoopBackOff", "command-not-executable", "medium",
        ["pod-status"]),

    # ---------------- imagepull ----------------
    ("imagepull-manifest-unknown", {
        "pod_status": pod(containers=[cs(waiting="ImagePullBackOff")]),
        "events": ev("1m  Warning  FailedToPullImage  pod/app  "
                     "manifest for app:1.2.3 not found"),
    }, "ImagePullBackOff", "image-not-found", "high",
        ["pod-status", "events"]),
    ("imagepull-repo-missing", {
        "pod_status": pod(containers=[cs(waiting="ErrImagePull")]),
        "events": ev("1m  Warning  ErrImagePull  pod/app  pull access "
                     "denied for checkout, repository does not exist"),
    }, "ImagePullBackOff", "image-not-found", "high",
        ["pod-status", "events"]),
    ("imagepull-auth", {
        "pod_status": pod(containers=[cs(waiting="ImagePullBackOff")]),
        "events": ev("1m  Warning  FailedToPullImage  pod/app  "
                     "unauthorized: authentication required"),
    }, "ImagePullBackOff", "image-pull-auth", "high",
        ["pod-status", "events"]),
    ("imagepull-rate-limit", {
        "pod_status": pod(containers=[cs(waiting="ErrImagePull")]),
        "events": ev("1m  Warning  ErrImagePull  pod/app  toomanyrequests: "
                     "You have reached your pull rate limit"),
    }, "ImagePullBackOff", "image-pull-rate-limit", "high",
        ["pod-status", "events"]),
    ("imagepull-pod-state-only", {
        "pod_status": pod(containers=[cs(waiting="ImagePullBackOff")]),
    }, "ImagePullBackOff", "image-pull-unknown", "medium", ["pod-status"]),

    # ---------------- pending ----------------
    ("pending-insufficient-cpu", {
        "pod_status": pod(phase="Pending", containers=[]),
        "events": ev("2m  Warning  FailedScheduling  pod/app  "
                     "0/3 nodes are available: 3 Insufficient cpu."),
    }, "Pending", "insufficient-capacity", "high", ["pod-status", "events"]),
    ("pending-insufficient-memory", {
        "pod_status": pod(phase="Pending", containers=[]),
        "events": ev("2m  Warning  FailedScheduling  pod/app  "
                     "0/3 nodes are available: 3 Insufficient memory."),
    }, "Pending", "insufficient-capacity", "high", ["pod-status", "events"]),
    ("pending-taints", {
        "pod_status": pod(phase="Pending", containers=[]),
        "events": ev("2m  Warning  FailedScheduling  pod/app  "
                     "0/3 nodes are available: 3 node(s) had untolerated "
                     "taint {node-role.kubernetes.io/master: }"),
    }, "Pending", "taints-toleration", "high", ["pod-status", "events"]),
    ("pending-affinity", {
        "pod_status": pod(phase="Pending", containers=[]),
        "events": ev("2m  Warning  FailedScheduling  pod/app  "
                     "0/3 nodes are available: 3 node(s) didn't match pod "
                     "affinity rules."),
    }, "Pending", "affinity-mismatch", "high", ["pod-status", "events"]),
    ("pending-no-events", {
        "pod_status": pod(phase="Pending", containers=[]),
    }, "Pending", "scheduling-unknown", "low", ["pod-status"]),

    # ---------------- pvc / volume ----------------
    ("pvc-mount-failed", {
        "pod_status": pod(containers=[cs(waiting="ContainerCreating")]),
        "events": ev("3m  Warning  FailedMount  pod/app  Unable to attach "
                     "or mount volumes: timed out waiting for the "
                     "condition"),
    }, "VolumeMountFailure", "volume-attach-mount", "medium", ["events"]),
    ("pvc-claim-pending", {
        "pod_status": pod(containers=[cs(waiting="ContainerCreating")]),
        "pvc": PVC_PENDING,
    }, "VolumeMountFailure", "pvc-pending", "medium", ["pvc"]),
    ("pvc-attach-failed", {
        "events": ev("4m  Warning  FailedAttachVolume  pod/app  "
                     "Multi-Attach error for volume pvc-123"),
    }, "VolumeMountFailure", "volume-attach-mount", "medium", ["events"]),
    ("pvc-pending-with-events", {
        "pvc": PVC_PENDING,
        "events": ev("4m  Warning  FailedScheduling  pod/app  waiting for "
                     "a volume to be created or bound"),
    }, "VolumeMountFailure", "pvc-pending", "high", ["pvc", "events"]),

    # ---------------- node ----------------
    ("node-not-ready", {
        "nodes": "$ kubectl get nodes -o json\n" + json.dumps(NODE_NOT_READY),
    }, "NodeNotReady", "node-not-ready", "medium", ["nodes"]),
    ("node-not-ready-with-events", {
        "nodes": "$ kubectl get nodes -o json\n" + json.dumps(NODE_NOT_READY),
        "events": ev("1m  Warning  NodeNotReady  node/worker-1  "
                     "node is not ready"),
    }, "NodeNotReady", "node-not-ready", "high", ["nodes", "events"]),
    ("node-ready-events-only", {
        "events": ev("1m  Warning  NodeNotReady  node/worker-1  "
                     "node is not ready"),
    }, "NodeNotReady", "node-not-ready", "medium", ["events"]),
    ("node-all-ready-negative", {
        "nodes": "$ kubectl get nodes -o json\n" + json.dumps(ALL_READY),
        "pod_status": pod(containers=[cs(running=True)]),
    }, "Healthy", "none-detected", "medium", ["pod-status"]),

    # ---------------- deployment ----------------
    ("deployment-quota-exceeded", {
        "events": ev("2m  Warning  FailedCreate  replicaset/app-7d9  "
                     "pods \"app-7d9-xyz\" is forbidden: exceeded quota: "
                     "resource-quota"),
        "deployment_status": "$ kubectl get deployment app -o json\n" +
                             json.dumps({"status": {"unavailableReplicas": 1,
                                                    "replicas": 2}}),
    }, "DeploymentDegraded", "quota-exceeded", "high", ["events"]),
    ("deployment-available-false", {
        "deployment_status": "$ kubectl get deployment app -o json\n" +
                             json.dumps({"status": {
                                 "unavailableReplicas": 2,
                                 "conditions": [
                                     {"type": "Available", "status": "False",
                                      "message": "Minimum availability "
                                                 "requires 2 replicas"}]}}),
    }, "DeploymentDegraded", "rollout-degraded", "medium", ["deployment"]),
    ("deployment-unavailable-only", {
        "deployment_status": "$ kubectl get deployment app -o json\n" +
                             json.dumps({"status": {
                                 "unavailableReplicas": 1}}),
    }, "DeploymentDegraded", "rollout-degraded", "low", ["deployment"]),
    ("deployment-healthy-negative", {
        "deployment_status": "$ kubectl get deployment app -o json\n" +
                             json.dumps({"status": {
                                 "readyReplicas": 3, "replicas": 3,
                                 "conditions": [
                                     {"type": "Available", "status": "True"}]}}),
        "pod_status": pod(containers=[cs(running=True)]),
    }, "Healthy", "none-detected", "medium", ["pod-status"]),

    # ---------------- probe kills ----------------
    ("probe-liveness-killing", {
        "pod_status": pod(containers=[cs(restarts=4,
                                         waiting="CrashLoopBackOff",
                                         last={"reason": "Error",
                                               "exitCode": 137})]),
        "events": ev("6m  Warning  Unhealthy  pod/app  "
                     "Liveness probe failed: HTTP probe failed with "
                     "statuscode: 500",
                     "6m  Normal  Killing  pod/app  Killing container app"),
    }, "ProbeRestartLoop", "probe-failure", "high", ["events"]),
    ("probe-readiness-fail", {
        "pod_status": pod(containers=[cs(running=True, restarts=0)]),
        "events": ev("2m  Warning  Unhealthy  pod/app  "
                     "Readiness probe failed: Get "
                     "http://10.0.0.5:8080/ready: dial timeout"),
    }, "ProbeRestartLoop", "probe-failure", "medium", ["events"]),

    # ---------------- healthy negatives ----------------
    ("healthy-running", {
        "pod_status": pod(containers=[cs(running=True)]),
    }, "Healthy", "none-detected", "medium", ["pod-status"]),
    ("healthy-succeeded", {
        "pod_status": pod(phase="Succeeded", containers=[cs(running=False)]),
    }, "Healthy", "none-detected", "low", ["pod-status"]),

    # ---------------- service endpoints / ingress (new evidence sources) ----
    ("endpoints-empty-service", {
        "endpoints": "$ kubectl get endpoints checkout -o json\n" + json.dumps(
            {"items": [{"metadata": {"name": "checkout"},
                        "subsets": None}]}),
    }, "ServiceNoEndpoints", "service-no-endpoints", "medium", ["endpoints"]),
    ("endpoints-empty-with-selector-mismatch-context", {
        "pod_status": pod(containers=[cs(running=True)]),
        "endpoints": "$ kubectl get endpoints checkout -o json\n" + json.dumps(
            {"items": [{"metadata": {"name": "checkout"}}]}),
    }, "ServiceNoEndpoints", "service-no-endpoints", "high",
        ["pod-status", "endpoints"]),
    ("endpoints-populated-negative", {
        "endpoints": "$ kubectl get endpoints checkout -o json\n" + json.dumps(
            {"items": [{"metadata": {"name": "checkout"},
                        "subsets": [{"addresses": [{"ip": "10.0.0.7"}],
                                     "ports": [{"port": 8080}]}]}]}),
        "pod_status": pod(containers=[cs(running=True)]),
    }, "Healthy", "none-detected", "medium", ["pod-status"]),

    # ---------------- rollout-stalled ReplicaSet ----------------
    ("rs-stall-with-deployment", {
        "deployment_status": "$ kubectl get deployment app -o json\n" +
                             json.dumps({"status": {"unavailableReplicas": 1}}),
        "replicasets": "$ kubectl get rs -o json\n" + json.dumps({"items": [
            {"metadata": {"name": "app-new9x",
                          "annotations": {"deployment.kubernetes.io/"
                                          "revision": "4"}},
             "spec": {"replicas": 1},
             "status": {"readyReplicas": 0}},
            {"metadata": {"name": "app-old4c",
                          "annotations": {"deployment.kubernetes.io/"
                                          "revision": "3"}},
             "spec": {"replicas": 2},
             "status": {"readyReplicas": 2}}]}),
    }, "DeploymentDegraded", "rollout-stalled-replicaset", "high",
        ["deployment", "replicasets"]),
    ("rs-stall-only", {
        "replicasets": "$ kubectl get rs -o json\n" + json.dumps({"items": [
            {"metadata": {"name": "app-new9x",
                          "annotations": {"deployment.kubernetes.io/"
                                          "revision": "4"}},
             "spec": {"replicas": 1},
             "status": {"readyReplicas": 0}}]}),
    }, "RolloutStalled", "rollout-stalled-replicaset", "medium",
        ["replicasets"]),

    # ---------------- multi-container + init + ambiguous + false positives --
    ("multi-container-one-crashing", {
        "pod_status": pod(containers=[
            cs(name="sidecar", running=True),
            cs(name="app", restarts=7, waiting="CrashLoopBackOff",
               last={"reason": "Error", "exitCode": 1}),
        ]),
        "previous_logs": "Traceback (most recent call last):\n"
                         "ModuleNotFoundError: no module named 'db'",
    }, "CrashLoopBackOff", "application-error", "high",
        ["pod-status", "previous-logs"]),
    ("multi-container-oom-second", {
        "pod_status": pod(containers=[
            cs(name="proxy", running=True),
            cs(name="worker", restarts=5, waiting="CrashLoopBackOff",
               last=oom_terminated()),
        ]),
        "events": ev("5m  Warning  OOMKilled  pod/app  "
                     "Memory cgroup out of memory: Killed process 1"),
    }, "CrashLoopBackOff", "OOMKilled", "high", ["pod-status", "events"]),
    ("init-crash-exit1", {
        "pod_status": pod(phase="Pending", containers=[
            cs(name="app", restarts=0, waiting="Init:CrashLoopBackOff",
               last={"reason": "Error", "exitCode": 1}),
        ]),
        "previous_logs": "Traceback (most recent call last):\n"
                         "RuntimeError: migration failed",
    }, "CrashLoopBackOff", "application-error", "high",
        ["pod-status", "previous-logs"]),
    ("init-image-pull", {
        "pod_status": pod(phase="Pending", containers=[
            cs(name="app", restarts=0,
               waiting="Init:ErrImagePull"),
        ]),
        "events": ev("2m  Warning  FailedToPullImage  pod/app  "
                     "manifest for init-sync:2.0 not found"),
    }, "ImagePullBackOff", "image-not-found", "high",
        ["pod-status", "events"]),
    ("false-positive-host-oom-event", {
        # host/kernel OOM on a NODE must not crash-loop a healthy pod
        "pod_status": pod(containers=[cs(running=True)]),
        "events": ev("3m  Warning  OOMKilling  node/worker-1  "
                     "Memory cgroup out of memory: Killed process 1234 "
                     "(java)"),
    }, "Healthy", "none-detected", "medium", ["pod-status"]),
    ("false-positive-taint-event-healthy-pod", {
        "pod_status": pod(containers=[cs(running=True)]),
        "events": ev("2m  Normal  TaintManager  node/worker-1  "
                     "marked with taint"),
    }, "Healthy", "none-detected", "medium", ["pod-status"]),
    ("ambiguous-137-clean-previous-logs", {
        "pod_status": pod(containers=[cs(restarts=8,
                                         waiting="CrashLoopBackOff",
                                         last={"reason": "Error",
                                               "exitCode": 137})]),
        "previous_logs": "handling request 9001\nhandling request 9002",
    }, "CrashLoopBackOff", "sigkill-137-unconfirmed", "medium",
        ["pod-status"]),
    ("exit143-sigterm-loop", {
        "pod_status": pod(containers=[cs(restarts=6,
                                         waiting="CrashLoopBackOff",
                                         last={"reason": "Error",
                                               "exitCode": 143})]),
    }, "CrashLoopBackOff", "sigterm-repeated", "medium", ["pod-status"]),
    ("readiness-only-no-restarts", {
        "pod_status": pod(containers=[cs(running=True)]),
        "events": ev("2m  Warning  Unhealthy  pod/app  "
                     "Readiness probe failed: dial timeout"),
    }, "ProbeRestartLoop", "probe-failure", "medium", ["events"]),
    ("negative-ingress-event-healthy-pod", {
        # the POD is healthy; the ingress issue is outside its scope and
        # the engine must not invent a diagnosis for evidence it cannot
        # analyze — report pod health, note nothing else
        "pod_status": pod(containers=[cs(running=True)]),
        "events": ev("1m  Warning  HostMismatch  ingress/app-ingress  "
                     "requested host does not match any rule"),
    }, "Healthy", "none-detected", "medium", ["pod-status"]),

    # ---------------- unknown (honest gaps) ----------------
    ("unknown-eviction", {
        "events": ev("1m  Normal  Evicted  pod/app  The node was low on "
                     "resource: ephemeral-storage"),
    }, "unknown", "unknown", "low", []),
    ("unknown-nothing", {}, "unknown", "unknown", "low", []),
]


def main():
    os.makedirs(OUT, exist_ok=True)
    # the corpus must EXACTLY match this generator — stale files from
    # renamed/removed scenarios would silently corrupt the baseline
    for stale in os.listdir(OUT):
        if stale.endswith(".json"):
            os.remove(os.path.join(OUT, stale))
    count = 0
    for name, evidence, mode, category, conf, cite in SCENARIOS:
        scenario = {
            "name": name,
            "evidence": {k: v for k, v in evidence.items() if v is not None},
            "expect": {
                "failure_mode": mode,
                "root_cause_category": category,
                "confidence_min": conf,
                "evidence_must_cite": cite,
            },
        }
        path = os.path.join(OUT, name + ".json")
        with open(path, "w") as fh:
            json.dump(scenario, fh, indent=1)
            fh.write("\n")
        count += 1
    print(f"wrote {count} scenarios to {OUT}")


if __name__ == "__main__":
    main()
