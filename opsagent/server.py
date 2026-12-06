import hmac
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .agent import Agent, EvidenceTools, PROFILES
from .common import read_json, send_json
from .feishu import FeishuNotifier
from .host_client import HostClient
from .service import Conflict, IncidentService
from .store import Store


def make_server(service, host="127.0.0.1", port=8000, token="local-ops-token", notifier=None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/":
                content = Path(__file__).with_name("static").joinpath("index.html").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
            elif path == "/health":
                send_json(self, 200, {"alive": True, "mode": service.agent.mode})
            elif path == "/api/status":
                send_json(self, 200, {"mode": service.agent.mode,
                          "llm_configured": bool(service.agent.api_key and service.agent.model and service.agent.base_url),
                          "service": "demo-api", "services": ["demo-api", "vm-host", "nginx-web"],
                          "host_enabled": service.host_client is not None,
                          "latency_threshold_seconds": service.latency_threshold})
            elif path == "/api/host":
                send_json(self, 200, service.host_status())
            elif path == "/api/nginx":
                send_json(self, 200, service.nginx_status())
            elif path == "/api/notifications/feishu":
                send_json(self, 200, notifier.status() if notifier else {
                    "enabled": False, "configured": False, "active": False, "signing_enabled": False,
                    "config_error": None, "counts": {}, "recent": []})
            elif path == "/metrics/host":
                content = service.host_metrics_text().encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; version=0.0.4")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
            elif path == "/api/incidents":
                send_json(self, 200, {"incidents": service.store.list()})
            elif path.startswith("/api/incidents/"):
                incident = service.store.get(path.rsplit("/", 1)[-1])
                send_json(self, 200 if incident else 404, incident or {"error": "Not found"})
            else:
                send_json(self, 404, {"error": "Not found"})

        def do_POST(self):
            if not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + token):
                send_json(self, 401, {"error": "Invalid operator token"})
                return
            path = urlsplit(self.path).path
            try:
                body = read_json(self)
                if path == "/api/tools/collect":
                    # External MCP clients reuse the same read-only evidence allowlist.
                    target, name = body.get("service"), body.get("tool")
                    if (set(body) != {"service", "tool"} or not isinstance(target, str)
                            or not isinstance(name, str) or name not in PROFILES.get(target, ())):
                        raise ValueError("Tool or service is outside the evidence allowlist")
                    tools = EvidenceTools(service.demo_url, service.lab_token, target,
                                          service.host_client, service.nginx_url)
                    send_json(self, 200, tools.call(name, {"service": target}))
                elif path == "/api/lab/fault":
                    send_json(self, 200, service.set_fault(body.get("mode")))
                elif path == "/api/lab/detect":
                    send_json(self, 200, service.detect())
                elif path in {"/api/lab/nginx/start", "/api/lab/nginx/stop"}:
                    if body != {}:
                        raise ValueError("Nginx runbooks do not accept arguments")
                    send_json(self, 200, service.lab_nginx(path.rsplit("/", 1)[-1]))
                elif path == "/api/nginx/detect":
                    send_json(self, 200, service.detect_nginx())
                elif path == "/api/notifications/feishu/test":
                    if notifier is None or body != {}:
                        raise ValueError("飞书未配置或请求参数无效")
                    send_json(self, 202, {"notification_id": notifier.test(), "status": "PENDING"})
                elif path == "/api/notifications/feishu/retry":
                    if notifier is None or set(body) != {"id"} or not isinstance(body["id"], str):
                        raise ValueError("无效的通知重试请求")
                    notifier.retry(body["id"])
                    send_json(self, 202, {"notification_id": body["id"], "status": "RETRY"})
                elif path == "/api/alerts":
                    # Alertmanager webhook shape; each alert's status is authoritative.
                    alerts = body.get("alerts")
                    if not isinstance(alerts, list) or len(alerts) > 20:
                        raise ValueError("alerts must be an array of at most 20 items")
                    pending = []
                    notifications = []
                    for alert in alerts:
                        if not isinstance(alert, dict):
                            raise ValueError("Each alert must be an object")
                        alert_status = alert.get("status", body.get("status"))
                        if alert_status not in {"firing", "resolved"}:
                            raise ValueError("Invalid alert status")
                        labels = alert.get("labels", {})
                        if not isinstance(labels, dict):
                            raise ValueError("Unsupported service or alert name")
                        service.validate_alert(labels.get("alertname"), labels.get("service"))
                        if not isinstance(alert.get("annotations", {}), dict):
                            raise ValueError("annotations must be an object")
                        notifications.append({**alert, "status": alert_status})
                        if alert_status == "firing":
                            pending.append(labels)
                    accepted = []
                    for labels in pending:
                        identifier, created = service.ingest(labels["alertname"], labels["service"])
                        accepted.append({"incident_id": identifier, "created": created})
                    # Notification delivery does not close an incident or prove business recovery.
                    queued = notifier.enqueue(notifications) if notifier else []
                    send_json(self, 202, {"accepted": accepted, "feishu_queued": len(queued)})
                elif path.startswith("/api/incidents/"):
                    parts = path.strip("/").split("/")
                    if len(parts) != 4 or parts[3] not in {"approve", "investigate", "verify"}:
                        send_json(self, 404, {"error": "Not found"})
                        return
                    identifier, action = parts[2:]
                    incident = service.store.get(identifier)
                    if incident is None:
                        raise KeyError(identifier)
                    if action == "approve":
                        send_json(self, 200, service.approve(identifier))
                    elif action == "verify":
                        send_json(self, 200, service.verify_recovery(identifier))
                    else:
                        if incident["status"] not in {"NEEDS_REVIEW", "VERIFY_FAILED", "AWAITING_APPROVAL"}:
                            raise Conflict("Incident cannot be investigated in this state")
                        service.pool.submit(service.investigate, identifier)
                        send_json(self, 202, {"incident_id": identifier})
                else:
                    send_json(self, 404, {"error": "Not found"})
            except KeyError:
                send_json(self, 404, {"error": "Not found"})
            except Conflict as exc:
                send_json(self, 409, {"error": str(exc)})
            except (ValueError, TypeError) as exc:
                send_json(self, 400, {"error": str(exc)[:200]})
            except Exception:
                send_json(self, 502, {"error": "Dependency request failed; check service availability"})

    return ThreadingHTTPServer((host, port), Handler)


def main():
    agent = Agent(mode=os.getenv("AGENT_MODE", "replay"),
                  base_url=os.getenv("LLM_BASE_URL", ""), api_key=os.getenv("LLM_API_KEY", ""),
                  model=os.getenv("LLM_MODEL", ""))
    socket_path = os.getenv("HOST_AGENT_SOCKET", "")
    host_client = HostClient(socket_path, os.getenv("HOST_AGENT_TOKEN", "")) if socket_path else None
    service = IncidentService(Store(os.getenv("DB_PATH", "data/incidents.db")), agent,
                              os.getenv("DEMO_URL", "http://127.0.0.1:8001"),
                              os.getenv("LAB_TOKEN", "local-lab-token"), host_client=host_client,
                              nginx_url=os.getenv("NGINX_URL", "http://127.0.0.1:8081"))
    notifier = FeishuNotifier(service.store, enabled=os.getenv("FEISHU_ENABLED", "false").lower() in {"1", "true", "yes"},
                              webhook_url=os.getenv("FEISHU_WEBHOOK_URL", ""), secret=os.getenv("FEISHU_SIGN_SECRET", ""),
                              site=os.getenv("FEISHU_SITE_NAME", "OpsAgent Lab"),
                              repeat_seconds=os.getenv("FEISHU_REPEAT_SECONDS", "600"))
    notifier.start()
    server = make_server(service, os.getenv("OPS_HOST", "127.0.0.1"),
                         int(os.getenv("OPS_PORT", "8000")), os.getenv("OPS_TOKEN", "local-ops-token"), notifier=notifier)
    print(f"OpsAgent Lab listening on {server.server_address}; mode={agent.mode}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        notifier.close()
        service.close()


if __name__ == "__main__":
    main()

