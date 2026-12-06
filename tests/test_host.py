import copy
import json
import os
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from opsagent.agent import Agent, EvidenceTools, PROFILES, validate_diagnosis
from opsagent.common import send_json
from opsagent.host_agent import HostInspector, HostMetrics, make_server
from opsagent.host_client import HostClient, HostError, UnixConnection
from opsagent.service import Conflict, IncidentService
from opsagent.store import Store


class FakeHost:
    def __init__(self):
        self.running = False
        self.oom = False
        self.cpu = 12
        self.starts = 0
        self.noop = False

    def entry(self):
        return {"id": "a" * 64, "name": "opsagent-lab-nginx-web-1", "service": "nginx-web",
                "managed": True, "running": self.running, "status": "running" if self.running else "exited",
                "oom_killed": self.oom, "exit_code": 137 if self.oom else 0}

    def request(self, path, method="GET"):
        if path == "/v1/host":
            return {"hostname": "fixture-vm", "source": "Linux VM host", "sampled_at": "2026-11-30T00:00:00+00:00",
                    "uptime_seconds": 1000, "cpu": {"usage_percent": self.cpu, "logical_cores": 2},
                    "memory": {"used_percent": 25, "total_bytes": 4096, "available_bytes": 3072},
                    "disk": {"used_percent": 20, "free_bytes": 8000, "total_bytes": 10000}}
        if path == "/v1/containers":
            return {"containers": [self.entry()]}
        if path == "/v1/nginx":
            return {"exists": True, "container": self.entry()}
        if path == "/v1/nginx/logs":
            return {"entries": ["Nginx worker process exited"]}
        if path == "/v1/nginx/start" and method == "POST":
            self.starts += 1
            if not self.noop:
                self.running = True
            return {"changed": not self.noop}
        raise AssertionError("Unexpected host operation: " + method + " " + path)


class NginxWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.host = FakeHost()
        target = self.host
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass
            def do_GET(self):
                send_json(self, 200 if target.running else 503, {"service": "nginx-web"})
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.store = Store(Path(self.temp.name) / "incidents.db")
        self.service = IncidentService(self.store, Agent(), "http://127.0.0.1:1", "test",
                                       host_client=self.host, nginx_url=f"http://127.0.0.1:{self.http.server_port}")

    def tearDown(self):
        self.service.close()
        self.http.shutdown()
        self.http.server_close()
        self.thread.join()
        self.temp.cleanup()

    def wait(self, identifier):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            result = self.store.get(identifier)
            if result["status"] not in {"NEW", "INVESTIGATING"}:
                return result
            time.sleep(0.01)
        self.fail("Nginx diagnosis timed out")

    def incident(self):
        identifier, _ = self.service.ingest("NginxStopped", "nginx-web")
        return self.wait(identifier)

    def test_real_http_and_container_evidence_required_before_start(self):
        incident = self.incident()
        self.assertEqual(incident["status"], "AWAITING_APPROVAL")
        self.assertEqual({e["tool"] for e in incident["evidence"]}, set(PROFILES["nginx-web"]))
        self.assertEqual(self.host.starts, 0)
        result = self.service.approve(incident["id"])
        self.assertEqual(result["status"], "RESOLVED")
        self.assertTrue(result["verification"]["passed"])
        self.assertEqual(self.host.starts, 1)

    def test_oom_container_is_manual_review(self):
        self.host.oom = True
        incident = self.incident()
        self.assertEqual(incident["status"], "NEEDS_REVIEW")
        with self.assertRaises(Conflict):
            self.service.approve(incident["id"])
        self.assertEqual(self.host.starts, 0)

    def test_oom_after_diagnosis_rejects_preflight(self):
        incident = self.incident()
        self.host.oom = True
        result = self.service.approve(incident["id"])
        self.assertEqual(result["status"], "NEEDS_REVIEW")
        self.assertEqual(self.host.starts, 0)

    def test_noop_nginx_start_fails_business_verification(self):
        incident = self.incident()
        self.host.noop = True
        result = self.service.approve(incident["id"])
        self.assertEqual(result["status"], "VERIFY_FAILED")
        self.assertFalse(result["verification"]["passed"])

    def test_external_recovery_skips_nginx_start(self):
        incident = self.incident()
        self.host.running = True
        self.assertEqual(self.service.approve(incident["id"])["status"], "RESOLVED")
        self.assertEqual(self.host.starts, 0)

    def test_parallel_nginx_approval_starts_once(self):
        incident = self.incident()
        def approve(_):
            try:
                return self.service.approve(incident["id"])["status"]
            except Conflict:
                return "CONFLICT"
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(approve, range(4)))
        self.assertEqual(results.count("RESOLVED"), 1)
        self.assertEqual(self.host.starts, 1)

    def test_host_resource_alert_never_has_a_runbook(self):
        self.host.cpu = 96
        identifier, _ = self.service.ingest("HostHighCPU", "vm-host")
        incident = self.wait(identifier)
        self.assertEqual(incident["diagnosis"]["category"], "host_cpu")
        self.assertEqual(incident["status"], "NEEDS_REVIEW")
        with self.assertRaises(Conflict):
            self.service.approve(identifier)
        self.assertEqual(self.service.verify_recovery(identifier)["status"], "VERIFY_FAILED")
        self.host.cpu = 10
        self.assertEqual(self.service.verify_recovery(identifier)["status"], "RESOLVED")
        self.assertEqual(self.host.starts, 0)

    def test_unknown_host_is_not_exported_as_zero_cpu(self):
        with patch.object(self.host, "request", side_effect=HostError("offline")):
            result = self.service.host_metrics_text()
        self.assertIn("ops_host_collection_success 0", result)
        self.assertNotIn("ops_host_cpu_percent", result)

    def test_nginx_model_adapter_uses_scoped_tools(self):
        messages = []
        def model(current):
            messages.append(current[:])
            if len(messages) == 1:
                return {"tool_calls": [{"id": name, "type": "function", "function": {
                    "name": name, "arguments": '{"service":"nginx-web"}'}} for name in PROFILES["nginx-web"]]}
            return {"content": json.dumps({"summary": "Nginx stopped", "root_cause": "Container exited and HTTP failed",
                    "category": "nginx_stopped", "recommended_action": "start_nginx", "evidence_ids": ["E1", "E2", "E3", "E4"]})}
        self.service.agent = Agent("llm", transport=model, model="test-double")
        incident = self.incident()
        self.assertEqual(incident["status"], "AWAITING_APPROVAL")
        self.assertEqual(sum(m["role"] == "tool" for m in messages[1]), 4)
        bad = copy.deepcopy(incident["diagnosis"])
        bad["recommended_action"] = "reset_demo_fault"
        with self.assertRaises(ValueError):
            validate_diagnosis(bad, incident["evidence"], service="nginx-web")


class CollectorTests(unittest.TestCase):
    def test_cpu_delta_and_available_memory_use_linux_host_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            root.joinpath("stat").write_text("cpu 100 0 50 850 0 0 0 0 999 0\n")
            root.joinpath("meminfo").write_text("MemTotal: 2048 kB\nMemAvailable: 512 kB\n")
            root.joinpath("uptime").write_text("3600.5 100.0\n")
            metrics = HostMetrics(root, directory)
            metrics.sample_cpu()
            root.joinpath("stat").write_text("cpu 120 0 70 910 0 0 0 0 1999 0\n")
            metrics.sample_cpu()
            result = metrics.snapshot()
            self.assertEqual(result["cpu"]["usage_percent"], 40)
            self.assertEqual(result["memory"]["used_percent"], 75)
            self.assertEqual(result["uptime_seconds"], 3600.5)

    def fixture(self, project="opsagent-lab", oom=False):
        return {"Id": "a" * 64, "Name": "/nginx", "Config": {"Image": "nginx:test",
                "Env": ["SECRET=not-for-the-model"], "Labels": {"com.docker.compose.project": project,
                    "com.docker.compose.service": "nginx-web"}},
                "State": {"Status": "exited", "Running": False, "ExitCode": 0, "OOMKilled": oom}}

    def test_container_inspection_redacts_environment_and_rejects_other_projects(self):
        inspector = HostInspector()
        calls = []
        raw = self.fixture(project="somebody-else")
        def docker(args):
            calls.append(args)
            return "abc\n" if args[0] == "ps" else json.dumps([raw])
        with patch.object(inspector, "_docker", side_effect=docker):
            with self.assertRaises(ValueError):
                inspector.action("start")
            self.assertFalse(any(c[0] == "start" for c in calls))
            raw["Config"]["Labels"]["com.docker.compose.project"] = "opsagent-lab"
            self.assertNotIn("SECRET", json.dumps(inspector.containers()))

    def test_collector_independently_rejects_oom_start(self):
        inspector = HostInspector()
        with patch.object(inspector, "_docker", side_effect=lambda args: "abc" if args[0] == "ps" else json.dumps([self.fixture(oom=True)])):
            with self.assertRaisesRegex(ValueError, "OOM"):
                inspector.action("start")

    def test_host_client_rejects_arbitrary_endpoints(self):
        client = HostClient("not-a-socket", "test")
        for path, method in (("/v1/shell", "POST"), ("/v1/host", "POST"), ("http://other-host/", "GET")):
            with self.subTest(path=path), self.assertRaises(ValueError):
                client.request(path, method)

    @unittest.skipUnless(os.name == "posix", "Unix-socket integration runs on Linux")
    def test_unix_transport_authentication_and_server_runbook_arguments(self):
        class Inspector:
            metrics = type("Metrics", (), {"snapshot": lambda self: {"hostname": "fixture"}})()
            containers = nginx = logs = lambda self: {}
            def action(self, _):
                raise AssertionError("Untrusted arguments must not reach a runbook")
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "collector.sock")
            server = make_server(path, "test-token", Inspector(), gid=os.getgid())
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                self.assertEqual(HostClient(path, "test-token").request("/v1/host")["hostname"], "fixture")
                with self.assertRaises(HostError):
                    HostClient(path, "wrong").request("/v1/host")
                conn = UnixConnection(path)
                conn.request("POST", "/v1/nginx/start", body=b'{"command":"anything"}',
                             headers={"Authorization": "Bearer test-token", "Content-Type": "application/json"})
                response = conn.getresponse()
                self.assertEqual(response.status, 409)
                response.read()
                conn.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join()


if __name__ == "__main__":
    unittest.main()
