import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from .agent import EvidenceTools, HOST_THRESHOLDS
from .common import now, probe_http, request_json


ALLOWED_ALERTS = {
    "demo-api": {"DemoHighErrorRate", "DemoHighLatency", "DemoUnreachable", "DemoHighNotFoundRate"},
    "vm-host": {"HostHighCPU", "HostHighMemory", "HostDiskAlmostFull", "HostCollectorDown"},
    "nginx-web": {"NginxStopped", "NginxHTTPDown"},
}
HOST_ALERT_CATEGORY = {"HostHighCPU": "host_cpu", "HostHighMemory": "host_memory", "HostDiskAlmostFull": "host_disk"}


class Conflict(ValueError):
    pass


class IncidentService:
    def __init__(self, store, agent, demo_url, lab_token, latency_threshold=0.6,
                 host_client=None, nginx_url="http://127.0.0.1:8081"):
        self.store = store
        self.agent = agent
        self.demo_url = demo_url.rstrip("/")
        self.lab_token = lab_token
        self.latency_threshold = latency_threshold
        self.host_client = host_client
        self.nginx_url = nginx_url.rstrip("/")
        self.pool = ThreadPoolExecutor(max_workers=2)
        self.store.recover_interrupted()

    def close(self):
        self.pool.shutdown(wait=True)

    def set_fault(self, mode):
        if mode not in {"none", "errors", "latency", "not_found"}:
            raise ValueError("Unknown fault mode")
        status, result = request_json(self.demo_url + "/lab/fault", method="POST",
                                      headers={"X-Lab-Token": self.lab_token}, body={"mode": mode})
        if status != 200:
            raise ValueError("Demo service rejected fault control")
        return result

    def probe(self, count=3):
        samples = []
        for _ in range(count):
            start = time.monotonic()
            try:
                status, _ = request_json(self.demo_url + "/work", timeout=3)
                samples.append({"status": status, "duration_seconds": round(time.monotonic() - start, 4)})
            except (OSError, ValueError):
                samples.append({"status": 0, "duration_seconds": round(time.monotonic() - start, 4)})
        return samples

    def classify(self, samples):
        if any(x["status"] == 0 for x in samples):
            return "DemoUnreachable"
        if sum(x["status"] >= 500 for x in samples) / len(samples) >= 0.2:
            return "DemoHighErrorRate"
        if sum(x["status"] == 404 for x in samples) / len(samples) > 0.2:
            return "DemoHighNotFoundRate"
        if max(x["duration_seconds"] for x in samples) >= self.latency_threshold:
            return "DemoHighLatency"
        return None

    def detect(self):
        samples = self.probe(count=5)
        alertname = self.classify(samples)
        if alertname is None:
            return {"healthy": True, "samples": samples}
        identifier, created = self.ingest(alertname, "demo-api", "manual_probe")
        return {"healthy": False, "incident_id": identifier, "created": created, "samples": samples}

    def ingest(self, alertname, service, source="alertmanager"):
        self.validate_alert(alertname, service)
        identifier, created = self.store.create(alertname, service, source)
        if created:
            self.pool.submit(self.investigate, identifier)
        return identifier, created

    @staticmethod
    def validate_alert(alertname, service):
        if not isinstance(service, str) or not isinstance(alertname, str) or alertname not in ALLOWED_ALERTS.get(service, set()):
            raise ValueError("Unsupported service or alert name")

    def investigate(self, identifier):
        if not self.store.transition(identifier, ("NEW", "NEEDS_REVIEW", "VERIFY_FAILED", "AWAITING_APPROVAL"), "INVESTIGATING"):
            return
        alert = self.store.get(identifier)
        tools = EvidenceTools(self.demo_url, self.lab_token, alert["service"], self.host_client, self.nginx_url)
        try:
            result = self.agent.diagnose(
                {"alertname": alert["alertname"], "service": alert["service"]}, tools,
                lambda kind, detail: self.store.event(identifier, kind, detail))
            expected_category = {"DemoHighErrorRate": "http_errors", "DemoHighLatency": "latency",
                                 "NginxStopped": "nginx_stopped"}.get(alert["alertname"])
            expected_action = "start_nginx" if alert["service"] == "nginx-web" else "reset_demo_fault"
            actionable = result["recommended_action"] == expected_action and result["category"] == expected_category
            status = "AWAITING_APPROVAL" if actionable else "NEEDS_REVIEW"
            self.store.transition(identifier, ("INVESTIGATING",), status,
                                  diagnosis=result, evidence=tools.evidence, diagnosis_at=now())
        except Exception as exc:
            # Do not persist provider response bodies, credentials or arbitrary exception strings.
            self.store.event(identifier, "diagnosis_failed", {"error_type": type(exc).__name__,
                             "hint": "Check model configuration, evidence, output schema and tool budgets"})
            self.store.transition(identifier, ("INVESTIGATING",), "NEEDS_REVIEW", evidence=tools.evidence)

    def approve(self, identifier):
        incident = self.store.get(identifier)
        if incident is None:
            raise KeyError(identifier)
        if incident["status"] != "AWAITING_APPROVAL":
            raise Conflict("Incident is not awaiting approval")
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(incident["diagnosis_at"])).total_seconds()
        if age > 300:
            raise Conflict("Evidence is older than 5 minutes; investigate again")
        expected_action = {"demo-api": "reset_demo_fault", "nginx-web": "start_nginx"}.get(incident["service"])
        if expected_action is None or incident["diagnosis"]["recommended_action"] != expected_action:
            raise Conflict("This incident has no executable runbook")
        if not self.store.transition(identifier, ("AWAITING_APPROVAL",), "EXECUTING"):
            raise Conflict("Incident was already claimed")
        self.store.event(identifier, "operator_approved", {"runbook": expected_action})
        if incident["service"] == "nginx-web":
            return self._approve_nginx(identifier)
        try:
            before = self.probe()
            self.store.event(identifier, "preflight", {"samples": before})
            signal = self.classify(before)
            if signal is None:
                self.store.transition(identifier, ("EXECUTING",), "RESOLVED",
                                      verification={"samples": before, "method": "already recovered; no action executed"})
                return self.store.get(identifier)
            if signal != incident["alertname"]:
                self.store.transition(identifier, ("EXECUTING",), "NEEDS_REVIEW")
                self.store.event(identifier, "preflight_changed", {"current_signal": signal})
                return self.store.get(identifier)
            self.set_fault("none")
            self.store.event(identifier, "runbook_executed", {"name": "reset_demo_fault",
                             "scope": "reset local fault injection only"})
            self.store.transition(identifier, ("EXECUTING",), "VERIFYING")
            samples = self.probe()
            health_status, health = request_json(self.demo_url + "/health")
            healthy = (health_status == 200 and health.get("alive") is True
                       and all(200 <= s["status"] < 300 and s["duration_seconds"] < self.latency_threshold for s in samples))
            self.store.transition(identifier, ("VERIFYING",), "RESOLVED" if healthy else "VERIFY_FAILED",
                                  verification={"method": "3 fresh business requests + process health",
                                                "samples": samples, "health": health, "passed": healthy})
        except Exception as exc:
            self.store.event(identifier, "recovery_failed", {"error_type": type(exc).__name__})
            self.store.transition(identifier, ("EXECUTING", "VERIFYING"), "VERIFY_FAILED")
        return self.store.get(identifier)

    def verify_recovery(self, identifier):
        incident = self.store.get(identifier)
        if incident is None:
            raise KeyError(identifier)
        if not self.store.transition(identifier, ("NEEDS_REVIEW", "VERIFY_FAILED", "AWAITING_APPROVAL"), "VERIFYING"):
            raise Conflict("Incident cannot be verified in this state")
        self.store.event(identifier, "operator_requested_verification", {"action": "verify only; no runbook"})
        try:
            if incident["service"] != "demo-api":
                result = self._verify_nginx() if incident["service"] == "nginx-web" else self._verify_host(incident["alertname"])
                self.store.transition(identifier, ("VERIFYING",), "RESOLVED" if result["passed"] else "VERIFY_FAILED", verification=result)
                return self.store.get(identifier)
            samples = self.probe()
            status, health = request_json(self.demo_url + "/health")
            passed = (status == 200 and health.get("alive") is True and
                      all(200 <= s["status"] < 300 and s["duration_seconds"] < self.latency_threshold for s in samples))
            self.store.transition(identifier, ("VERIFYING",), "RESOLVED" if passed else "VERIFY_FAILED",
                                  verification={"method": "manual recovery: 3 fresh business requests + process health",
                                                "samples": samples, "health": health, "passed": passed})
        except Exception as exc:
            self.store.event(identifier, "verification_failed", {"error_type": type(exc).__name__})
            self.store.transition(identifier, ("VERIFYING",), "VERIFY_FAILED")
        return self.store.get(identifier)

    def host_status(self):
        if self.host_client is None:
            return {"enabled": False, "available": False, "reason": "Host collector is not configured"}
        try:
            host = self.host_client.request("/v1/host")
        except Exception as exc:
            return {"enabled": True, "available": False, "error_type": type(exc).__name__}
        result = {"enabled": True, "available": True, "host": host, "containers_available": False, "containers": []}
        try:
            result["containers"] = self.host_client.request("/v1/containers")["containers"]
            result["containers_available"] = True
        except Exception as exc:
            result["containers_error"] = type(exc).__name__
        return result

    def nginx_status(self):
        if self.host_client is None:
            return {"enabled": False, "available": False}
        try:
            state = self.host_client.request("/v1/nginx")
            return {"enabled": True, "available": True, **state,
                    "http": probe_http(self.nginx_url + "/health", timeout=2)}
        except Exception as exc:
            return {"enabled": True, "available": False, "error_type": type(exc).__name__}

    def lab_nginx(self, action):
        if self.host_client is None or action not in {"start", "stop"}:
            raise ValueError("Nginx host runbook is unavailable")
        return self.host_client.request("/v1/nginx/" + action, method="POST")

    def detect_nginx(self):
        state = self.nginx_status()
        if not state.get("available"):
            raise ValueError("Nginx host collector is unavailable")
        if state["http"]["up"]:
            return {"healthy": True, "state": state}
        container = state.get("container") or {}
        alertname = "NginxStopped" if state["exists"] and not container.get("running") else "NginxHTTPDown"
        identifier, created = self.ingest(alertname, "nginx-web", "manual_probe")
        return {"healthy": False, "incident_id": identifier, "created": created, "state": state}

    def _verify_nginx(self):
        samples, consecutive = [], 0
        for _ in range(10):
            sample = probe_http(self.nginx_url + "/health", timeout=1)
            samples.append(sample)
            consecutive = consecutive + 1 if sample["up"] else 0
            if consecutive == 3:
                break
            time.sleep(0.2)
        state = self.host_client.request("/v1/nginx")
        container = state.get("container") or {}
        return {"method": "3 consecutive real Nginx HTTP requests + managed container state", "samples": samples,
                "container": container, "passed": consecutive == 3 and container.get("running") is True and container.get("managed") is True}

    def _verify_host(self, alertname):
        data = self.host_status()
        if not data["available"]:
            return {"method": "fresh Linux host metrics", "passed": False, "status": data}
        host = data["host"]
        values = {"host_cpu": host["cpu"]["usage_percent"], "host_memory": host["memory"]["used_percent"],
                  "host_disk": host["disk"]["used_percent"]}
        category = HOST_ALERT_CATEGORY.get(alertname)
        passed = category is None or (values[category] is not None and values[category] <= HOST_THRESHOLDS[category])
        return {"method": "fresh Linux host metrics", "passed": passed, "host": host}

    def _approve_nginx(self, identifier):
        try:
            state = self.nginx_status()
            self.store.event(identifier, "preflight", state)
            if not state.get("available"):
                raise ValueError("Nginx collector is unavailable")
            if state["http"]["up"]:
                verification = self._verify_nginx()
                verification["action"] = "already recovered; no runbook executed"
                self.store.transition(identifier, ("EXECUTING",), "RESOLVED" if verification["passed"] else "VERIFY_FAILED", verification=verification)
                return self.store.get(identifier)
            container = state.get("container") or {}
            if not (state.get("exists") and container.get("managed") and not container.get("running")
                    and container.get("status") in {"created", "exited"} and not container.get("oom_killed")):
                self.store.transition(identifier, ("EXECUTING",), "NEEDS_REVIEW")
                self.store.event(identifier, "preflight_changed", {"action": "manual review; no runbook executed"})
                return self.store.get(identifier)
            self.lab_nginx("start")
            self.store.event(identifier, "runbook_executed", {"name": "start_nginx", "scope": "existing managed nginx-web container only"})
            self.store.transition(identifier, ("EXECUTING",), "VERIFYING")
            verification = self._verify_nginx()
            self.store.transition(identifier, ("VERIFYING",), "RESOLVED" if verification["passed"] else "VERIFY_FAILED", verification=verification)
        except Exception as exc:
            self.store.event(identifier, "recovery_failed", {"error_type": type(exc).__name__})
            self.store.transition(identifier, ("EXECUTING", "VERIFYING"), "VERIFY_FAILED")
        return self.store.get(identifier)

    def host_metrics_text(self):
        status = self.host_status()
        lines = ["# Host metrics are collected by a process on the Linux VM host.",
                 "ops_host_collector_enabled " + ("1" if status["enabled"] else "0"),
                 "ops_host_collection_success " + ("1" if status["available"] else "0")]
        if status["available"]:
            host = status["host"]
            values = {"ops_host_cpu_percent": host["cpu"]["usage_percent"],
                      "ops_host_memory_used_percent": host["memory"]["used_percent"],
                      "ops_host_disk_used_percent": host["disk"]["used_percent"],
                      "ops_host_uptime_seconds": host["uptime_seconds"]}
            lines.extend(f"{key} {float(value)}" for key, value in values.items() if value is not None)
            if status["containers_available"]:
                nginx = next((c for c in status["containers"] if c["service"] == "nginx-web"), None)
                if nginx:
                    lines.append("ops_nginx_running " + ("1" if nginx["running"] else "0"))
                    health = probe_http(self.nginx_url + "/health", timeout=2)
                    lines.append("ops_nginx_http_up " + ("1" if health["up"] else "0"))
        return "\n".join(lines) + "\n"
