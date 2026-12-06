import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from opsagent.agent import Agent, EvidenceTools, validate_diagnosis
from opsagent.common import request_json
from opsagent.demo import make_server as demo_server
from opsagent.server import make_server as api_server
from opsagent.service import Conflict, IncidentService
from opsagent.store import Store


class WorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.demo = demo_server(port=0, injected_latency=0.08)
        cls.thread = threading.Thread(target=cls.demo.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.demo.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.demo.shutdown()
        cls.demo.server_close()
        cls.thread.join()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "incidents.db")
        self.service = IncidentService(self.store, Agent(latency_threshold=0.05),
                                       self.url, "local-lab-token", latency_threshold=0.05)
        self.service.set_fault("none")

    def tearDown(self):
        self.service.close()
        self.temp.cleanup()

    def wait_diagnosis(self, identifier):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            incident = self.store.get(identifier)
            if incident["status"] not in {"NEW", "INVESTIGATING"}:
                return incident
            time.sleep(0.01)
        self.fail("Diagnosis did not finish")

    def create_fault(self, mode="errors"):
        self.service.set_fault(mode)
        result = self.service.detect()
        self.assertFalse(result["healthy"])
        return self.wait_diagnosis(result["incident_id"])

    def test_both_faults_complete_and_business_requests_are_verified(self):
        for mode, category in (("errors", "http_errors"), ("latency", "latency")):
            with self.subTest(mode=mode):
                incident = self.create_fault(mode)
                self.assertEqual(incident["status"], "AWAITING_APPROVAL")
                self.assertEqual(incident["diagnosis"]["category"], category)
                self.assertEqual(incident["diagnosis"]["mode"], "replay")
                self.assertEqual(len(incident["evidence"]), 3)
                result = self.service.approve(incident["id"])
                self.assertEqual(result["status"], "RESOLVED")
                self.assertTrue(result["verification"]["passed"])
                self.assertEqual(len(result["verification"]["samples"]), 3)

    def test_healthy_service_does_not_create_alert(self):
        self.assertTrue(self.service.detect()["healthy"])
        self.assertEqual(self.store.list(), [])

    def test_concurrent_alerts_are_deduplicated(self):
        self.service.set_fault("errors")
        self.service.probe(5)
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda _: self.service.ingest("DemoHighErrorRate", "demo-api"), range(12)))
        self.assertEqual(sum(created for _, created in results), 1)
        self.assertEqual(len({identifier for identifier, _ in results}), 1)
        self.wait_diagnosis(results[0][0])

    def test_concurrent_approvals_execute_runbook_once(self):
        incident = self.create_fault()
        def approve(_):
            try:
                return self.service.approve(incident["id"])["status"]
            except Conflict:
                return "CONFLICT"
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(approve, range(4)))
        self.assertEqual(results.count("RESOLVED"), 1)
        events = self.store.get(incident["id"])["events"]
        self.assertEqual(sum(e["kind"] == "runbook_executed" for e in events), 1)

    def test_noop_recovery_does_not_report_success(self):
        incident = self.create_fault()
        with patch.object(self.service, "set_fault", return_value={}):
            result = self.service.approve(incident["id"])
        self.assertEqual(result["status"], "VERIFY_FAILED")
        self.assertFalse(result["verification"]["passed"])

    def test_external_recovery_does_not_execute_runbook(self):
        incident = self.create_fault()
        self.service.set_fault("none")
        result = self.service.approve(incident["id"])
        self.assertEqual(result["status"], "RESOLVED")
        self.assertFalse(any(e["kind"] == "runbook_executed" for e in result["events"]))

    def test_expired_evidence_rejects_approval(self):
        incident = self.create_fault()
        old = (datetime.now(timezone.utc) - timedelta(minutes=6)).isoformat()
        self.store.transition(incident["id"], ("AWAITING_APPROVAL",), "AWAITING_APPROVAL", diagnosis_at=old)
        with self.assertRaises(Conflict):
            self.service.approve(incident["id"])

    def test_manual_recovery_can_be_verified_and_closed(self):
        incident = self.create_fault()
        failed = self.service.verify_recovery(incident["id"])
        self.assertEqual(failed["status"], "VERIFY_FAILED")
        self.service.set_fault("none")
        closed = self.service.verify_recovery(incident["id"])
        self.assertEqual(closed["status"], "RESOLVED")
        self.assertFalse(any(e["kind"] == "runbook_executed" for e in closed["events"]))

    def test_changed_fault_requires_new_diagnosis(self):
        incident = self.create_fault()
        self.service.set_fault("latency")
        result = self.service.approve(incident["id"])
        self.assertEqual(result["status"], "NEEDS_REVIEW")
        self.assertFalse(any(e["kind"] == "runbook_executed" for e in result["events"]))

    def test_interrupted_execution_is_not_retried_on_restart(self):
        identifier, _ = self.store.create("DemoHighErrorRate", "demo-api", "test")
        self.store.transition(identifier, ("NEW",), "EXECUTING")
        self.store.recover_interrupted()
        self.assertEqual(self.store.get(identifier)["status"], "NEEDS_REVIEW")

    def test_unknown_tool_and_service_are_rejected(self):
        tools = EvidenceTools(self.url, "local-lab-token")
        for name, args in (("execute_shell", {"service": "demo-api"}),
                           ("get_logs", {"service": "other-service"}),
                           ("get_logs", {"service": "demo-api", "url": "http://example.com"})):
            with self.subTest(name=name, args=args), self.assertRaises(ValueError):
                tools.call(name, args)
        self.assertEqual(tools.evidence, [])

    def test_fabricated_evidence_is_rejected(self):
        with self.assertRaises(ValueError):
            validate_diagnosis({"summary": "x", "root_cause": "x", "category": "http_errors",
                                "recommended_action": "reset_demo_fault", "evidence_ids": ["E99"]}, [])

    def test_tool_calling_model_adapter_with_test_double(self):
        self.service.set_fault("errors")
        self.service.probe(5)
        calls = []
        def model(messages):
            calls.append(messages[:])
            if len(calls) == 1:
                return {"content": None, "tool_calls": [
                    {"id": str(i), "type": "function", "function": {"name": name,
                     "arguments": '{"service":"demo-api"}'}}
                    for i, name in enumerate(("get_metrics", "get_logs", "check_health"))]}
            return {"content": json.dumps({"summary": "Test double diagnosis", "root_cause": "Observed HTTP 503",
                    "category": "http_errors", "evidence_ids": ["E1", "E2", "E3"],
                    "recommended_action": "reset_demo_fault"})}
        self.service.agent = Agent("llm", model="test-double", transport=model, latency_threshold=0.05)
        identifier, _ = self.service.ingest("DemoHighErrorRate", "demo-api")
        incident = self.wait_diagnosis(identifier)
        self.assertEqual(incident["status"], "AWAITING_APPROVAL")
        self.assertEqual(len(calls), 2)
        self.assertEqual(sum(m["role"] == "tool" for m in calls[1]), 3)

    def test_invalid_model_tool_routes_to_manual_review(self):
        self.service.agent = Agent("llm", transport=lambda _: {"tool_calls": [
            {"id": "bad", "function": {"name": "execute_shell", "arguments": '{}'}}]})
        incident = self.create_fault()
        self.assertEqual(incident["status"], "NEEDS_REVIEW")
        self.assertTrue(any(e["kind"] == "diagnosis_failed" for e in incident["events"]))

    def test_model_tool_budget_is_bounded(self):
        agent = Agent("llm", transport=lambda _: {"tool_calls": [{}] * 7})
        tools = EvidenceTools(self.url, "local-lab-token")
        with self.assertRaisesRegex(ValueError, "budget"):
            agent.diagnose({}, tools)
        self.assertEqual(tools.evidence, [])

    def test_webhook_auth_validation_and_resolved_notification(self):
        server = api_server(self.service, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}"
        try:
            self.assertEqual(request_json(url + "/api/lab/fault", method="POST", body={"mode": "errors"})[0], 401)
            headers = {"Authorization": "Bearer local-ops-token"}
            good = {"status": "firing", "labels": {"service": "demo-api", "alertname": "DemoHighErrorRate"}}
            bad = {"status": "firing", "labels": {"service": "other", "alertname": "Unknown"}}
            status, _ = request_json(url + "/api/alerts", method="POST", headers=headers, body={"alerts": [good, bad]})
            self.assertEqual(status, 400)
            self.assertEqual(self.store.list(), [])
            incident = self.create_fault()
            status, result = request_json(url + "/api/alerts", method="POST", headers=headers,
                                         body={"alerts": [{**good, "status": "resolved"}]})
            self.assertEqual(status, 202)
            self.assertEqual(result["accepted"], [])
            self.assertEqual(self.store.get(incident["id"])["status"], "AWAITING_APPROVAL")
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()

