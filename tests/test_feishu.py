import copy
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from opsagent.agent import Agent
from opsagent.common import request_json, send_json
from opsagent.feishu import DeliveryError, FeishuNotifier, card, signature
from opsagent.server import make_server
from opsagent.service import IncidentService
from opsagent.store import Store


WEBHOOK = "https://open.feishu.cn/open-apis/bot/v2/hook/test-only-never-called"
ALERT = {"status": "firing", "startsAt": "2026-12-01T08:00:00Z",
         "labels": {"service": "nginx-web", "alertname": "NginxStopped", "severity": "critical"},
         "annotations": {"summary": "Nginx 容器已停止"}}


class FeishuTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "incidents.db")
        self.clock_value = 1700000000.0
        self.sent = []
        def transport(payload):
            self.sent.append(copy.deepcopy(payload))
            return 200, {"code": 0}
        self.notifier = FeishuNotifier(self.store, True, WEBHOOK, "example-secret",
                                       transport=transport, clock=lambda: self.clock_value)

    def tearDown(self):
        self.notifier.close()
        self.temp.cleanup()

    def resolved(self):
        return {**ALERT, "status": "resolved", "endsAt": "2026-12-01T08:05:00Z"}

    def test_signature_matches_independent_node_crypto_vector(self):
        self.assertEqual(signature(1700000000, "example-secret"), "Gs3YRutIJpVN2FvEXKXHU6bEj2pVdSriQ0niig9EbUk=")

    def test_card_uses_plain_text_and_distinguishes_monitor_resolution(self):
        value = card({**self.resolved(), "annotations": {"summary": '<at id="all">everyone</at>'}}, "resolved")
        self.assertEqual(value["card"]["header"]["template"], "green")
        text = value["card"]["elements"][0]["text"]
        self.assertEqual(text["tag"], "plain_text")
        self.assertIn("业务恢复以平台验证结果为准", text["content"])
        self.assertIn("16:05:00 UTC+8", text["content"])

    def test_disabled_notifications_never_enqueue_or_send(self):
        disabled = FeishuNotifier(self.store)
        self.assertEqual(disabled.enqueue([ALERT]), [])
        self.assertFalse(disabled.process_one())
        with self.assertRaises(ValueError):
            disabled.test()

    def test_invalid_webhooks_are_configuration_errors_not_network_requests(self):
        for value in ("http://open.feishu.cn/open-apis/bot/v2/hook/x", "https://127.0.0.1/private",
                      "https://open.feishu.cn.evil.example/open-apis/bot/v2/hook/x",
                      "https://open.feishu.cn/open-apis/bot/v2/hook/x?secret=value", "https://["):
            with self.subTest(value=value):
                notifier = FeishuNotifier(self.store, True, value)
                self.assertFalse(notifier.active)
                self.assertIsNotNone(notifier.status()["config_error"])

    def test_duplicate_and_repeat_alerts_are_throttled(self):
        self.assertEqual(len(self.notifier.enqueue([ALERT])), 1)
        self.assertEqual(self.notifier.enqueue([ALERT]), [])
        self.notifier.process_one()
        self.clock_value += 599
        self.assertEqual(self.notifier.enqueue([ALERT]), [])
        self.clock_value += 1
        self.assertEqual(len(self.notifier.enqueue([ALERT])), 1)
        self.notifier.process_one()
        self.assertEqual(len(self.sent), 2)

    def test_recovery_supersedes_unsent_alert_and_late_firing(self):
        self.notifier.enqueue([ALERT])
        self.notifier.enqueue([self.resolved()])
        self.notifier.process_one()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("监控恢复", self.sent[0]["card"]["header"]["title"]["content"])
        self.clock_value += 1000
        self.assertEqual(self.notifier.enqueue([ALERT, self.resolved()]), [])
        self.assertEqual(self.notifier.status()["counts"]["SUPERSEDED"], 1)

    def test_transient_failures_have_bounded_retry_and_manual_retry(self):
        def fail(_):
            raise DeliveryError("network_error")
        self.notifier.transport = fail
        identifier = self.notifier.enqueue([ALERT])[0]
        for _ in range(5):
            self.assertTrue(self.notifier.process_one())
            self.clock_value += 1000
        self.assertFalse(self.notifier.process_one())
        self.assertEqual(self.notifier.status()["counts"]["FAILED"], 1)
        self.notifier.retry(identifier)
        self.notifier.transport = lambda _: (200, {"StatusCode": 0})
        self.notifier.process_one()
        self.assertEqual(self.notifier.status()["counts"]["SENT"], 1)

    def test_http_200_with_feishu_error_is_not_delivered(self):
        self.notifier.transport = lambda _: (200, {"code": 19024, "msg": "Keyword not found"})
        self.notifier.enqueue([ALERT])
        self.notifier.process_one()
        row = self.notifier.status()["recent"][0]
        self.assertEqual(row["status"], "FAILED")
        self.assertEqual(row["last_error"], "feishu_code_19024")
        self.assertEqual(row["attempts"], 1)

    def test_inflight_failure_after_recovery_cannot_retry_stale_firing(self):
        def transport(_):
            self.notifier.enqueue([self.resolved()])
            raise DeliveryError("network_error")
        self.notifier.transport = transport
        self.notifier.enqueue([ALERT])
        self.notifier.process_one()
        self.assertEqual(self.notifier.status()["counts"]["SUPERSEDED"], 1)
        self.notifier.transport = lambda _: (200, {"code": 0})
        self.notifier.process_one()
        self.assertEqual(self.notifier.status()["counts"]["SENT"], 1)

    def test_pending_notifications_survive_restart_without_persisting_secrets(self):
        identifier = self.notifier.enqueue([ALERT])[0]
        with self.store.connect() as db:
            db.execute("UPDATE feishu_deliveries SET status='SENDING',attempts=1 WHERE id=?", (identifier,))
        restarted = FeishuNotifier(self.store, True, WEBHOOK, "example-secret", transport=self.notifier.transport,
                                   clock=lambda: self.clock_value)
        restarted.process_one()
        self.assertEqual(restarted.status()["counts"]["SENT"], 1)
        with self.store.connect() as db:
            message = db.execute("SELECT message FROM feishu_deliveries WHERE id=?", (identifier,)).fetchone()["message"]
        for text in (message, json.dumps(restarted.status())):
            self.assertNotIn("example-secret", text)
            self.assertNotIn(WEBHOOK, text)
        self.assertIn("sign", self.sent[0])

    def test_failed_firing_cannot_be_manually_replayed_after_recovery(self):
        self.notifier.transport = lambda _: (200, {"code": 19024})
        identifier = self.notifier.enqueue([ALERT])[0]
        self.notifier.process_one()
        self.notifier.enqueue([self.resolved()])
        with self.assertRaises(ValueError):
            self.notifier.retry(identifier)
        self.assertEqual(self.notifier.status()["counts"]["SUPERSEDED"], 1)

    def test_expired_worker_lease_is_recovered_without_a_process_restart(self):
        identifier = self.notifier.enqueue([ALERT])[0]
        with self.store.connect() as db:
            db.execute("UPDATE feishu_deliveries SET status='SENDING',attempts=1,next_attempt=? WHERE id=?", (self.clock_value - 1, identifier))
        self.notifier.process_one()
        self.assertEqual(self.notifier.status()["counts"]["SENT"], 1)

    def test_actual_http_receiver_gets_signed_utf8_card_from_worker(self):
        received = []
        class Receiver(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass
            def do_POST(self):
                received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                send_json(self, 200, {"code": 0})
        server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            self.notifier.transport = lambda payload: request_json(f"http://127.0.0.1:{server.server_port}/bot", method="POST", body=payload)
            self.notifier.start()
            self.notifier.test()
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline and not self.notifier.status()["counts"].get("SENT"):
                time.sleep(0.02)
            self.assertEqual(self.notifier.status()["counts"].get("SENT"), 1)
            self.assertEqual(received[0]["msg_type"], "interactive")
            self.assertEqual(received[0]["sign"], signature(received[0]["timestamp"], "example-secret"))
            self.assertIn("通知测试", received[0]["card"]["header"]["title"]["content"])
        finally:
            self.notifier.close()
            server.shutdown()
            server.server_close()
            thread.join()

    def test_authenticated_webhook_queues_alerts_and_resolution_without_closing_incident(self):
        service = IncidentService(self.store, Agent(), "http://127.0.0.1:1", "test")
        server = make_server(service, port=0, notifier=self.notifier)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}"
        headers = {"Authorization": "Bearer local-ops-token"}
        try:
            status, _ = request_json(url + "/api/notifications/feishu/test", method="POST", body={})
            self.assertEqual(status, 401)
            self.assertEqual(self.notifier.status()["recent"], [])
            status, first = request_json(url + "/api/alerts", method="POST", headers=headers, body={"alerts": [ALERT]})
            self.assertEqual(status, 202)
            self.assertEqual(first["feishu_queued"], 1)
            identifier = first["accepted"][0]["incident_id"]
            self.notifier.process_one()
            _, duplicate = request_json(url + "/api/alerts", method="POST", headers=headers, body={"alerts": [ALERT]})
            self.assertEqual(duplicate["feishu_queued"], 0)
            _, result = request_json(url + "/api/alerts", method="POST", headers=headers, body={"alerts": [self.resolved()]})
            self.assertEqual(result["accepted"], [])
            self.assertEqual(result["feishu_queued"], 1)
            self.assertNotEqual(self.store.get(identifier)["status"], "RESOLVED")
            self.notifier.process_one()
            self.assertEqual(len(self.sent), 2)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
            service.close()


if __name__ == "__main__":
    unittest.main()
