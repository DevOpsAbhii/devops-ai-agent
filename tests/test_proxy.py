"""Offline suite for the model gateway (proxy/main.py).

The upstream (ModelGo) is faked — nothing here touches a network. These
tests need fastapi (the gateway's own dependency, proxy/requirements.txt);
when it is absent the whole class skips rather than fails, because the
devopsiq package itself does not depend on it.
"""

import gzip
import json
import os
import unittest

try:
    from fastapi.testclient import TestClient

    import proxy.main as gateway  # noqa: E402 — imports fastapi transitively

    HAVE_FASTAPI = True
except ImportError:  # pragma: no cover — only exercised without the proxy deps
    HAVE_FASTAPI = False


def _fake_upstream(status: int = 200,
                   body: bytes = b'{"choices": []}',
                   content_type: str = "application/json",
                   content_encoding: str | None = None,
                   chunks: list[bytes] | None = None):
    """A stand-in for the outbound httpx.AsyncClient.

    Records every request the gateway builds (so tests can assert the
    server key was injected and the body relayed verbatim) and answers
    with a fixed in-memory response — streamed in chunks when given.
    aiter_bytes() mimics httpx semantics: the advertised content-encoding
    is decoded transparently.
    """

    class FakeResponse:
        def __init__(self):
            self.status_code = status
            self.headers = {"content-type": content_type}
            if content_encoding:
                self.headers["content-encoding"] = content_encoding

        async def aiter_raw(self):
            if chunks:
                for chunk in chunks:
                    yield chunk
            else:
                yield body

        async def aiter_bytes(self):
            if self.headers.get("content-encoding") == "gzip":
                yield gzip.decompress(body)
            else:
                async for part in self.aiter_raw():
                    yield part

        async def aclose(self):
            pass

    class FakeClient:
        def __init__(self):
            self.requests: list[dict] = []

        def build_request(self, method, url, content=None, headers=None):
            return {
                "method": method,
                "url": url,
                "content": content,
                "headers": dict(headers or {}),
            }

        async def send(self, request, stream=False):
            self.requests.append(request)
            return FakeResponse()

        async def aclose(self):
            pass

    return FakeClient()


@unittest.skipUnless(HAVE_FASTAPI, "fastapi not installed (see proxy/requirements.txt)")
class GatewayTests(unittest.TestCase):
    """The gateway relays, injects the server key, and defends itself."""

    def setUp(self):
        names = ("MODELGO_API_KEY", "MODELGO_UPSTREAM_URL",
                 "PROXY_API_TOKEN", "RATE_LIMIT_PER_MIN", "UPSTREAM_TIMEOUT")
        self._saved = {name: os.environ.get(name) for name in names}
        os.environ["MODELGO_API_KEY"] = "sk-server-test"
        os.environ["MODELGO_UPSTREAM_URL"] = "https://upstream.test/v1"
        os.environ["RATE_LIMIT_PER_MIN"] = "1000"
        os.environ.pop("PROXY_API_TOKEN", None)
        self.app = gateway.create_app()
        self.upstream = _fake_upstream()
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.app.state.http = self.upstream
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        self.client.__exit__(None, None, None)
        for name, value in self._saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def _post(self, **kwargs):
        return self.client.post("/v1/chat/completions",
                                json={"model": "test-model",
                                      "messages": [{"role": "user",
                                                    "content": "hi"}]},
                                **kwargs)

    def test_health_endpoint(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")

    def test_forwards_body_and_injects_server_key(self):
        response = self._post()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b'{"choices": []}')
        sent = self.upstream.requests[0]
        self.assertEqual(sent["method"], "POST")
        self.assertEqual(sent["url"], "https://upstream.test/v1/chat/completions")
        self.assertEqual(sent["headers"]["Authorization"], "Bearer sk-server-test")
        self.assertEqual(
            json.loads(sent["content"])["model"], "test-model"
        )

    def test_upstream_error_status_passes_through(self):
        self.app.state.http = _fake_upstream(status=401,
                                             body=b'{"error": {"message": "nope"}}')
        response = self._post()
        # The gateway must not swallow upstream failures as 502s: the agent's
        # retry logic classifies 401 as permanent and stops early.
        self.assertEqual(response.status_code, 401)
        self.assertIn(b"nope", response.content)

    def test_streamed_chunks_relay_in_order(self):
        self.app.state.http = _fake_upstream(
            content_type="text/event-stream",
            chunks=[b'data: {"delta": "hel', b'lo"}\n\n', b"data: [DONE]\n\n"],
        )
        response = self._post()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "text/event-stream")
        self.assertIn(b'hello', response.content)
        self.assertIn(b"[DONE]", response.content)

    def test_gzip_upstream_body_is_decoded_for_clients(self):
        payload = json.dumps({"choices": [], "note": "compressed"}).encode()
        self.app.state.http = _fake_upstream(
            body=gzip.compress(payload),
            content_encoding="gzip",
        )
        response = self._post()
        self.assertEqual(response.status_code, 200)
        # The body must arrive DECODED with no content-encoding header:
        # SDK clients (httpx) decompress only when the header is present,
        # so advertising identity while sending gzip bytes crashes their
        # UTF-8 decode (caught live by the 0.1.7 PyPI smoke test).
        self.assertEqual(response.json()["note"], "compressed")
        self.assertNotIn("content-encoding",
                         {k.lower() for k in response.headers})

    def test_missing_server_key_is_a_502(self):
        os.environ.pop("MODELGO_API_KEY", None)
        app = gateway.create_app()
        with TestClient(app) as client:
            response = client.post("/v1/chat/completions", json={"a": 1})
        self.assertEqual(response.status_code, 502)
        self.assertIn("MODELGO_API_KEY", response.json()["error"]["message"])

    def test_client_token_enforced_only_when_set(self):
        os.environ["PROXY_API_TOKEN"] = "tok-123"
        app = gateway.create_app()
        with TestClient(app) as client:
            client.app.state.http = _fake_upstream()
            self.assertEqual(
                client.post("/v1/chat/completions", json={"a": 1}).status_code,
                401,
            )
            self.assertEqual(
                client.post("/v1/chat/completions", json={"a": 1},
                            headers={"Authorization": "Bearer wrong"}).status_code,
                401,
            )
            self.assertEqual(
                client.post("/v1/chat/completions", json={"a": 1},
                            headers={"Authorization": "Bearer tok-123"}).status_code,
                200,
            )

    def test_rate_limit_answers_429_with_retry_after(self):
        os.environ["RATE_LIMIT_PER_MIN"] = "2"
        app = gateway.create_app()
        with TestClient(app) as client:
            client.app.state.http = _fake_upstream()
            self.assertEqual(
                client.post("/v1/chat/completions", json={"a": 1}).status_code,
                200)
            self.assertEqual(
                client.post("/v1/chat/completions", json={"a": 1}).status_code,
                200)
            over = client.post("/v1/chat/completions", json={"a": 1})
        self.assertEqual(over.status_code, 429)
        self.assertIn("retry-after", {k.lower() for k in over.headers})
        self.assertIn("Rate limit", over.json()["error"]["message"])


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(HAVE_FASTAPI,
                     "fastapi/httpx not installed (see proxy/requirements.txt)")
class GatewayHardeningTests(unittest.TestCase):
    """Token rotation, revocation, and payload caps (gateway hardening)."""

    def _make_client(self, **env):
        os.environ.update(env)
        self.addCleanup(lambda: [os.environ.pop(k, None)
                                 for k in env])
        app = gateway.create_app()
        client = TestClient(app)
        client.__enter__()                 # run lifespan: app.state.http
        self.addCleanup(client.__exit__, None, None, None)
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in env])
        return client

    def _headers(self, token):
        return {"Authorization": f"Bearer {token}",
                "Content-Type": "application/json"}

    def test_current_token_still_works(self):
        client = self._make_client(
            MODELGO_API_KEY="sk-test",
            PROXY_API_TOKEN="tok-current",
            PROXY_API_TOKENS_PREVIOUS="tok-old",
            REVOKED_CLIENT_TOKENS="tok-leaked",
        )
        r = client.post("/v1/chat/completions", json={"messages": []},
                        headers=self._headers("tok-current"))
        self.assertNotEqual(r.status_code, 401)

    def test_previous_rotation_token_accepted(self):
        client = self._make_client(
            MODELGO_API_KEY="sk-test",
            PROXY_API_TOKEN="tok-current",
            PROXY_API_TOKENS_PREVIOUS="tok-old",
        )
        r = client.post("/v1/chat/completions", json={"messages": []},
                        headers=self._headers("tok-old"))
        self.assertNotEqual(r.status_code, 401)

    def test_revoked_token_rejected_with_revoked_message(self):
        client = self._make_client(
            MODELGO_API_KEY="sk-test",
            PROXY_API_TOKEN="tok-current",
            REVOKED_CLIENT_TOKENS="tok-leaked",
        )
        r = client.post("/v1/chat/completions", json={"messages": []},
                        headers=self._headers("tok-leaked"))
        self.assertEqual(r.status_code, 401)
        self.assertIn("revoked", r.json()["error"]["message"])

    def test_unknown_token_rejected_without_revoked_hint(self):
        client = self._make_client(
            MODELGO_API_KEY="sk-test",
            PROXY_API_TOKEN="tok-current",
            REVOKED_CLIENT_TOKENS="tok-leaked",
        )
        r = client.post("/v1/chat/completions", json={"messages": []},
                        headers=self._headers("totally-unknown"))
        self.assertEqual(r.status_code, 401)
        self.assertNotIn("revoked", r.json()["error"]["message"].lower())

    def test_oversized_body_rejected_before_upstream(self):
        client = self._make_client(
            MODELGO_API_KEY="sk-test",
            PROXY_API_TOKEN="tok-current",
            MAX_BODY_BYTES="64",
        )
        r = client.post("/v1/chat/completions",
                        json={"messages": ["x" * 200]},
                        headers=self._headers("tok-current"))
        self.assertEqual(r.status_code, 413)
