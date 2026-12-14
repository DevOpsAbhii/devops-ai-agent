# Troubleshooting

Symptoms this project actually hits, with the fix that worked. (The
release-pipeline entries also live in the build guide PDF.)

## Model / gateway

| Symptom | Cause | Fix |
| --- | --- | --- |
| `[error] The API key was rejected (HTTP 401)` | `MODELGO_API_KEY` wrong/rotated, or the shipped proxy token was rotated | Check the key, or use the default proxy (no key) |
| `Could not reach the model API` | Network, or `MODELGO_BASE_URL` wrong | Verify connectivity and the URL; `curl $MODELGO_BASE_URL/models` |
| `Rate limit hit` | Backend throttling | Retry later; the loop already honors `Retry-After` |
| Investigation stops with `investigation budget expired` | `DEVOPSIQ_BUDGET_SECONDS` / `ask(budget_seconds=…)` deadline hit | Raise the budget, or narrow the question; the error names rounds used |

## Kubernetes tools

| Symptom | Cause | Fix |
| --- | --- | --- |
| `kubectl exited with code 1 … connection refused (localhost:8080)` | No kubeconfig context configured | `kubectl config get-contexts` → configure a context (`k8s_contexts` shows what the agent sees) |
| `required executable 'kubectl' is not installed` | kubectl missing on the host | Install it; the agent reports exactly this error, never a guess |
| `--previous` logs error "container has not restarted" | The pod never crashed | The RCA engine treats missing previous-logs as a gap, not a failure |
| `metrics unavailable` from `rca_*` | metrics-server absent | Optional — RCA degrades gracefully; install metrics-server for OOM sizing |

## RCA / evaluation

| Symptom | Cause | Fix |
| --- | --- | --- |
| `python eval/run_eval.py` → "no scenario dir" | Corpus not generated | `python eval/gen_scenarios.py` |
| Eval regressions after a code change | A signature matcher changed behavior | The failing scenario names the diff; fix the matcher, not the expectation (expectations are the baseline) |
| RCA verdict "unknown" with a long missing-evidence list | Not enough evidence collected | This is by design — the list tells you which tool to run next |

## Releases (CI)

| Symptom | Cause | Fix |
| --- | --- | --- |
| PyPI job fails `RekorClientError: 500` | sigstore transparency-log outage (transient) | `gh run rerun <id> --failed`, spaced ~5 min apart |
| `Tag vX.Y.Z does not match pyproject.toml version` | Tag/version divergence | Fix one, delete the remote tag, re-tag, push |
| PyPI still shows the old version after a green run | Index propagation lag (seconds) | Poll `pypi.org/pypi/devopsiq/X.Y.Z/json`; `pipx upgrade` may lag further — install the wheel URL directly if needed |
| Node.js 20 deprecation warnings | Old action versions | Fixed: checkout@v5 / setup-python@v6 |

## Web UI

| Symptom | Cause | Fix |
| --- | --- | --- |
| `Could not import module "webui.server"` from repo root | Dual import roots (project folder == package name) | Use `.venv/bin/python webui/run.py` or `devopsiq-web` |
| Webhook returns 403 "disabled" | `ALERTMANAGER_WEBHOOK_SECRET` unset | Set it (UI default is closed by design) |
| Webhook returns 401 | Bad/missing `X-Signature-256` | Sign the raw body with HMAC-SHA256 using the same secret |
| No auto-investigation despite firing alert | Severity not in `ALERTS_AUTO_SEVERITY`, or cooldown active | Check the severity config and the 600s default cooldown |
