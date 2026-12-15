"""Security tests: redaction, audit trail, validation, read-only posture.

Covers the security upgrades: secret redaction on the tool-output path
(registry chokepoint), the audit JSONL trail, argument validation
enforcement, and the guarantee that no tool reads Kubernetes Secret
values.
"""

import json
import os
import tempfile
import unittest

from tools.audit import audit_call, audit_path
from tools.base import Tool, ToolError
from tools.registry import execute_tool, get_tools, register, _TOOLS
from tools.sanitize import redact_secrets


class RedactionTests(unittest.TestCase):
    """Credential-shaped output must be scrubbed before the model sees it."""

    CASES = [
        ("aws key", "error at AKIAIOSFODNN7EXAMPLE in handler",
         "[REDACTED:aws-access-key]"),
        ("github token", "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456 refused",
         "[REDACTED:github-token]"),
        ("bearer", 'Authorization: Bearer abc.def.ghi-jkl_1234567890',
         "[REDACTED:bearer-token]"),
        ("api key", "apikey=AbCdEf1234567890abcdef accepted",
         "[REDACTED:api-key]"),
        ("jwt", "token eyJhbGciOiJIUzI1NiIsInR5.eyJzdWIiOiIxMjM0NTY3OH0."
                "SflKxwRJSMeKKF2QT4 signature rejected",
         "[REDACTED:jwt]"),
        ("password field", 'password: hunter2secret in config',
         "[REDACTED:password-field]"),
        ("mongo url", "connecting to mongodb://user:s3cret@host:27017/db",
         "[REDACTED:connection-string]"),
        ("private key", "-----BEGIN RSA PRIVATE KEY-----\nMIIE\n"
                        "-----END RSA PRIVATE KEY-----",
         "[REDACTED:private-key-block]"),
    ]

    def test_every_shape_is_redacted(self):
        for label, dirty, marker in self.CASES:
            with self.subTest(shape=label):
                clean = redact_secrets(dirty)
                self.assertIn(marker, clean)
                self.assertNotEqual(clean, dirty)

    def test_field_names_survive(self):
        # redaction keeps evidence readable: the KEY stays, the value goes
        clean = redact_secrets('api_key: AbCdEf1234567890abcdef')
        self.assertIn("api_key", clean.lower())
        self.assertIn("[REDACTED", clean)

    def test_normal_output_untouched(self):
        line = "nginx.service active since 09:14, restarts 2, memory 21MiB"
        self.assertEqual(redact_secrets(line), line)

    def test_registry_path_redacts(self):
        # end-to-end through the chokepoint: an executor that "logs" a
        # credential must return redacted text to the model
        calls = []

        def leaky(args):
            calls.append(1)
            return "connection failed for AKIAIOSFODNN7EXAMPLE at db"

        tool = Tool(name="_sec_probe", description="probe",
                    parameters={"type": "object", "properties": {}},
                    executor=leaky)
        register(tool)
        self.addCleanup(_TOOLS.pop, "_sec_probe")
        out = execute_tool("_sec_probe", "{}")
        self.assertNotIn("AKIAIOSFODNN7EXAMPLE", out)
        self.assertIn("[REDACTED:aws-access-key]", out)


class SanitizationHardeningTests(unittest.TestCase):
    """Unusual credential shapes: quoted values, encoded secrets,
    YAML multiline blocks, Unicode values, structured JSON data."""

    def test_quoted_value_with_spaces_is_fully_redacted(self):
        # a JSON/YAML quoted value may contain spaces — the tail must not
        # leak after the first token is redacted
        clean = redact_secrets('"password": "hunter 2 hunter"')
        self.assertNotIn("hunter", clean)
        self.assertIn("[REDACTED:password-field]", clean)

    def test_structured_json_password(self):
        blob = json.dumps({"username": "svc-app",
                           "password": "P@ssw0rd-Extra Long",
                           "port": 5432})
        clean = redact_secrets(blob)
        self.assertNotIn("P@ssw0rd", clean)
        self.assertIn("username", clean)   # structure stays readable
        self.assertIn("svc-app", clean)

    def test_base64_secret_after_key(self):
        clean = redact_secrets(
            "secret: aGVsbG8gd29ybGQgdGhpcyBpcyBhIGxvbmcgc2VjcmV0X3ZhbHVl")
        self.assertNotIn("aGVsbG8gd29ybGQ", clean)
        self.assertIn("[REDACTED", clean)

    def test_base64_without_secret_key_is_left_alone(self):
        # an ordinary base64 blob (e.g. an image manifest) is NOT a secret
        blob = "data: aGVsbG8gd29ybGQgdGhpcyBpcyBhIGxvbmcgYmFzZTY0"
        self.assertEqual(redact_secrets(blob), blob)

    def test_unicode_password_value(self):
        clean = redact_secrets("пароль: секретное-значение-12345")
        self.assertNotIn("секретное-значение-12345", clean)

    def test_ipv6_connection_string(self):
        clean = redact_secrets(
            "connect to mongodb://svc-user:s3cret@[::1]:27017/db")
        self.assertNotIn("s3cret", clean)
        self.assertIn("[REDACTED:connection-string]", clean)

    def test_postgres_url_ipv4_still_redacted(self):
        clean = redact_secrets(
            "postgresql://admin:hunter2@db.internal:5432/prod")
        self.assertNotIn("hunter2", clean)

    def test_github_fine_grained_pat(self):
        clean = redact_secrets(
            "token github_pat_11ABCDEF0123456789abcdefg in headers")
        self.assertNotIn("github_pat_11ABCDEF", clean)

    def test_yaml_multiline_first_line(self):
        # YAML block scalars: the FIRST line after the key is redacted
        clean = redact_secrets("password: hunter2-secret-value\n"
                               "  extra: retained")
        self.assertNotIn("hunter2-secret-value", clean)
        self.assertIn("extra: retained", clean)

    def test_multiline_private_key_block(self):
        blob = ("-----BEGIN PRIVATE KEY-----\n"
                "MIIEvQIBADANBg\nline2\nline3\n"
                "-----END PRIVATE KEY-----\nrest is public")
        clean = redact_secrets(blob)
        self.assertNotIn("MIIEvQIBADANBg", clean)
        self.assertIn("rest is public", clean)

    def test_registry_output_path_redacts_structured_data(self):
        def leaky(args):
            return json.dumps({"event": "auth-failed",
                               "password": "Sup3r-Secret-Value!",
                               "user": "svc"})

        register(Tool(name="_sec_json", description="probe",
                      parameters={"type": "object", "properties": {}},
                      executor=leaky))
        self.addCleanup(_TOOLS.pop, "_sec_json")
        out = execute_tool("_sec_json", "{}")
        self.assertNotIn("Sup3r-Secret-Value", out)
        self.assertIn("auth-failed", out)
        self.assertIn("svc", out)


class AuditTests(unittest.TestCase):
    """Every tool call leaves a JSONL trace; best-effort never raises."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="sec-audit-")
        self.file = os.path.join(self.dir, "audit.jsonl")
        os.environ["DEVOPSIQ_AUDIT_FILE"] = self.file
        self.addCleanup(os.environ.pop, "DEVOPSIQ_AUDIT_FILE")

    def test_audit_call_writes_jsonl(self):
        audit_call("k8s_pod_status", '{"pod": "app"}', 12.5, 800, True)
        audit_call("docker_ps", "{}", 3.0, 0, False, "docker not found")
        lines = [json.loads(l) for l in open(self.file)]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]["tool"], "k8s_pod_status")
        self.assertTrue(lines[0]["ok"])
        self.assertEqual(lines[1]["ok"], False)
        self.assertIn("docker not found", lines[1]["error"])

    def test_registry_writes_audit_for_every_call(self):
        def probe(args):
            return "ok" if args.get("boom") is None else (_ for _ in ()).throw(
                RuntimeError("boom"))

        register(Tool(name="_audit_probe", description="probe",
                      parameters={"type": "object", "properties": {}},
                      executor=probe))
        self.addCleanup(_TOOLS.pop, "_audit_probe")
        execute_tool("_audit_probe", "{}")
        execute_tool("_audit_probe", '{"boom": 1}')
        lines = [json.loads(l) for l in open(self.file)]
        self.assertEqual([l["ok"] for l in lines], [True, False])
        self.assertGreaterEqual(lines[0]["duration_ms"], 0)

    def test_unwritable_audit_file_never_breaks_tools(self):
        os.environ["DEVOPSIQ_AUDIT_FILE"] = "/proc/nope/audit.jsonl"
        register(Tool(name="_audit_bad", description="probe",
                      parameters={"type": "object", "properties": {}},
                      executor=lambda a: "fine"))
        self.addCleanup(_TOOLS.pop, "_audit_bad")
        self.assertEqual(execute_tool("_audit_bad", "{}"), "fine")


class ReadOnlyPostureTests(unittest.TestCase):
    """The read-only guarantee, re-verified for the upgraded surface."""

    def test_no_tool_reads_kubernetes_secrets(self):
        # No registered tool may address the Secret API at all: secrets'
        # VALUES must never reach the model, so there is no path that
        # fetches them.
        for tool in get_tools():
            blob = (tool.name + " " + tool.description).lower()
            self.assertNotIn("get secret", blob)
            self.assertNotIn("get secrets", blob)
            self.assertNotIn("secret value", blob)

    def test_every_tool_is_read_only_declared(self):
        for tool in get_tools():
            self.assertFalse(tool.mutating,
                             f"{tool.name} ships as mutating; no mutating "
                             "tool may exist until a use case earns it")

    def test_rca_orchestrator_validates_names(self):
        from tools.registry import execute_tool
        for name, args in (
            ("rca_pod_investigate", '{"pod": "-bad"}'),
            ("rca_deployment_investigate", '{"deployment": "a b c"}'),
        ):
            out = execute_tool(name, args)
            self.assertTrue(out.startswith("Tool error"),
                            f"{name} must reject invalid names, got: {out[:80]}")


if __name__ == "__main__":
    unittest.main()
