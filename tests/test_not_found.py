import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.request import urlopen

from opsagent.agent import Agent, EvidenceTools, validate_diagnosis
from opsagent.common import request_json
from opsagent.demo import make_server as demo_server
from opsagent.server import make_server as api_server
from opsagent.service import Conflict, IncidentService
from opsagent.store import Store


class NotFoundTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.demo = demo_server(port=0)
        self.demo_thread = threading.Thread(target=self.demo.serve_forever, daemon=True)
        self.demo_thread.start()
        self.demo_url = f"http://127.0.0.1:{self.demo.server_port}"
        self.store = Store(Path(self.temp.name) / "incidents.db")
        self.service = IncidentService(self.store, Agent(), self.demo_url, "local-lab-token")
        self.api = api_server(self.service, port=0)
        self.api_thread = threading.Thread(target=self.api.serve_forever, daemon=True)
        self.api_thread.start()
        self.url = f"http://127.0.0.1:{self.api.server_port}"
        self.headers = {"Authorization": "Bearer local-ops-token"}

    def tearDown(self):
        self.api.shutdown()
        self.api.server_close()
        self.api_thread.join()
        self.service.close()
        self.demo.shutdown()
        self.demo.server_close()
        self.demo_thread.join()
        self.temp.cleanup()

    def wait(self, identifier):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            result = self.store.get(identifier)
            if result["status"] not in {"NEW", "INVESTIGATING"}:
                return result
            time.sleep(0.01)
        self.fail("Diagnosis did not finish")

    def metrics(self):
        with urlopen(self.demo_url + "/metrics", timeout=3) as response:
            return response.read().decode()

    def test_business_status_counter_excludes_management_and_process_health(self):
        self.service.set_fault("not_found")
        self.assertEqual(request_json(self.demo_url + "/work")[0], 404)
        self.assertEqual(request_json(self.demo_url + "/health")[0], 200)
        self.assertEqual(request_json(self.demo_url + "/unknown-management-path")[0], 404)
        snapshot = self.demo.state.snapshot()
        self.assertEqual(snapshot["requests_total"], 1)
        self.assertEqual(snapshot["errors_total"], 0)
        self.assertEqual(snapshot["not_found_total"], 1)
        self.assertEqual(snapshot["not_found_rate"], 1)
        text = self.metrics()
        self.assertIn('demo_http_responses_total{service="demo-api",status="404"} 1\n', text)
        self.assertIn('demo_requests_total{service="demo-api"} 1\n', text)
        self.assertEqual(self.demo.state.requests, 1)

    def test_mixed_statuses_have_consistent_denominators_and_separate_5xx(self):
        for mode in ("none", "not_found", "not_found", "errors"):
            self.service.set_fault(mode)
            request_json(self.demo_url + "/work")
        metrics = self.demo.state.snapshot()
        self.assertEqual(metrics["not_found_rate"], 0.5)
        self.assertEqual(metrics["error_rate"], 0.25)
        self.assertEqual(sum(self.demo.state.responses.values()), metrics["requests_total"])
        self.assertIn("demo_http_responses_total", self.metrics())

    def test_manual_probe_404_requires_review_and_recovers_after_operator_reset(self):
        self.service.set_fault("not_found")
        result = self.service.detect()
        self.assertFalse(result["healthy"])
        incident = self.wait(result["incident_id"])
        self.assertEqual(incident["alertname"], "DemoHighNotFoundRate")
        self.assertEqual(incident["status"], "NEEDS_REVIEW")
        self.assertEqual(incident["diagnosis"]["category"], "http_not_found")
        self.assertEqual(incident["diagnosis"]["recommended_action"], "manual_review")
        self.assertEqual(len(incident["evidence"]), 3)
        with self.assertRaises(Conflict):
            self.service.approve(incident["id"])
        self.assertEqual(self.service.verify_recovery(incident["id"])["status"], "VERIFY_FAILED")
        self.service.set_fault("none")
        closed = self.service.verify_recovery(incident["id"])
        self.assertEqual(closed["status"], "RESOLVED")
        self.assertTrue(closed["verification"]["passed"])
        self.assertFalse(any(e["kind"] == "runbook_executed" for e in closed["events"]))

    def test_alertmanager_shaped_webhook_is_deduplicated_in_sqlite(self):
        self.service.set_fault("not_found")
        self.service.probe(5)
        body = {"alerts": [{"status": "firing", "labels": {
            "service": "demo-api", "alertname": "DemoHighNotFoundRate"}}]}
        status, first = request_json(self.url + "/api/alerts", method="POST", headers=self.headers, body=body)
        _, duplicate = request_json(self.url + "/api/alerts", method="POST", headers=self.headers, body=body)
        self.assertEqual(status, 202)
        self.assertTrue(first["accepted"][0]["created"])
        self.assertFalse(duplicate["accepted"][0]["created"])
        incident = self.wait(first["accepted"][0]["incident_id"])
        self.assertEqual(incident["source"], "alertmanager")
        self.assertEqual(incident["status"], "NEEDS_REVIEW")
        body["alerts"][0]["status"] = "resolved"
        request_json(self.url + "/api/alerts", method="POST", headers=self.headers, body=body)
        self.assertEqual(self.store.get(incident["id"])["status"], "NEEDS_REVIEW")

    def test_model_404_category_is_supported_but_cannot_choose_reset_runbook(self):
        self.service.set_fault("not_found")
        self.service.probe(5)
        calls = []
        def model(messages):
            calls.append(len(messages))
            if len(calls) == 1:
                return {"tool_calls": [{"id": name, "type": "function", "function": {
                    "name": name, "arguments": '{"service":"demo-api"}'}}
                    for name in ("get_metrics", "get_logs", "check_health")]}
            return {"content": json.dumps({"summary": "Observed business 404", "root_cause": "Routing needs review",
                    "category": "http_not_found", "evidence_ids": ["E1", "E2", "E3"],
                    "recommended_action": "manual_review"})}
        tools = EvidenceTools(self.demo_url, "local-lab-token")
        result = Agent("llm", transport=model).diagnose({"service": "demo-api"}, tools)
        self.assertEqual(result["category"], "http_not_found")
        result["recommended_action"] = "reset_demo_fault"
        with self.assertRaisesRegex(ValueError, "manual review"):
            validate_diagnosis(result, tools.evidence)


if __name__ == "__main__":
    unittest.main()
