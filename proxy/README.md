# devopsiq model gateway

The zero-setup backend for the devopsiq agent. It is a small OpenAI-compatible
proxy that holds the **single real ModelGo key** server-side and forwards the
agent's chat requests to `api.modelgo.com` — so people who install `devopsiq`
never configure an API key at all.

```
devopsiq (user machine, no key)  ──►  this gateway  ──►  api.modelgo.com/v1
     ships pointed at the               holds MODELGO_API_KEY,
     gateway's /v1 URL                  rate-limits, streams replies back
```

It only relays `/v1/chat/completions` (the one call the agent makes) plus a
`/health` probe. Request bodies are never logged.

## Configuration (server-side only)

| Env var              | Default                    | Meaning                                             |
| -------------------- | -------------------------- | --------------------------------------------------- |
| `MODELGO_API_KEY`    | *(required)*               | The real ModelGo key. Never shipped, never logged.  |
| `MODELGO_UPSTREAM_URL` | `https://api.modelgo.com/v1` | Where chat requests are forwarded.             |
| `PROXY_API_TOKEN`    | *(unset = auth off)*       | When set, every request must carry `Authorization: Bearer <token>`. Set it to the `CLIENT_TOKEN` constant in `agent/agent.py` (default `devopsiq`) — or rotate both to lock out abusive copies. |
| `RATE_LIMIT_PER_MIN` | `30`                       | Max requests per client per minute; over-limit requests get `429` + `Retry-After`. |
| `UPSTREAM_TIMEOUT`   | `300`                      | Seconds the gateway waits on ModelGo (investigations run long tool loops). |

## Run locally

```bash
cd proxy
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
MODELGO_API_KEY=sk-... PROXY_API_TOKEN=devopsiq \
  .venv/bin/uvicorn main:app --port 8000
```

Point the agent at it (no key needed anywhere):

```bash
export MODELGO_BASE_URL=http://localhost:8000/v1
python main.py "why is my pod crash-looping?"
```

## Deploy

Any host that can run the Docker image works. Two common routes:

**Fly.io** (app config is committed as `fly.toml` — no interactive prompts)

```bash
cd proxy
fly apps create <your-app-name>   # once; then set the name in fly.toml
fly secrets set MODELGO_API_KEY=sk-... PROXY_API_TOKEN=devopsiq
fly deploy                        # remote build, TLS on https://<app-name>.fly.dev
```

**Plain VPS (systemd)**

```bash
cd proxy && docker build -t devopsiq-gateway .
docker run -d --name devopsiq-gateway --restart unless-stopped -p 127.0.0.1:8000:8000 \
  -e MODELGO_API_KEY=sk-... -e PROXY_API_TOKEN=devopsiq devopsiq-gateway
# front it with nginx/Caddy for TLS; keep 8000 off the public interface
```

Behind a reverse proxy, pass `X-Forwarded-For` through so per-client rate
limiting sees real client IPs (otherwise everyone shares the proxy's IP
budget). TLS terminates at the proxy.

## Go-live verification (two curls, once)

**1. Does ModelGo itself speak `/chat/completions`?** Their docs sample the
`/v1/responses` flavor; the agent uses the chat-completions flavor. Test
ModelGo **directly** first — this isolates provider compatibility from
gateway behavior (use a catalog model name from the ModelGo console):

```bash
curl -s https://api.modelgo.com/v1/chat/completions \
  -H "Authorization: Bearer sk-YOUR-REAL-KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"<catalog-model-name>","messages":[{"role":"user","content":"ping"}]}'
```

A JSON completion back means compatibility confirmed. A 404/422 here means
the agent needs a Responses-API adapter — capture the exact response body
before changing anything.

**2. Does the deployed gateway relay it?** Same payload through your
gateway (the shipped agent's token authenticates it):

```bash
curl -s https://your-gateway.example.com/v1/chat/completions \
  -H "Authorization: Bearer devopsiq" \
  -H "Content-Type: application/json" \
  -d '{"model":"<catalog-model-name>","messages":[{"role":"user","content":"ping"}]}'
```

Both green → set `DEFAULT_PROXY_URL` and ship the release.

## Wire the agent to it (one line, once)

After deploying, set the gateway's public URL in `agent/agent.py`:

```python
DEFAULT_PROXY_URL = "https://your-gateway.example.com/v1"
```

From the next build on, `pip install devopsiq` / the Docker image work with
**no configuration at all** for every user. If you rotate `PROXY_API_TOKEN`
on the gateway, update `CLIENT_TOKEN` in the same commit and release — the
old token stops working at the gateway the moment you rotate it.

## Security notes

- The real ModelGo key exists only as an env var on the gateway host. It is
  never in the repo, the image, the PyPI package, or any log.
- The shipped `CLIENT_TOKEN` is deliberately *not* a secret — it identifies
  the client and gates nothing by itself. Its value is that the gateway can
  rate-limit it and revoke it (rotate) independently of the billing key.
- Set spend caps for the key in the ModelGo console; the gateway rate limit
  and the cap together bound the blast radius of abuse.
- Consider enabling the gateway only for the agent's traffic patterns (POST
  `/v1/chat/completions`) — that is all this service exposes anyway.
