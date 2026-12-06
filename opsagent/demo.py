"""A deliberately faultable HTTP service with bounded structured logs."""
import hmac
import math
import os
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from .common import now, read_json, request_json, send_json


class DemoState:
    def __init__(self, token, injected_latency=0.8):
        self.token = token
        self.injected_latency = injected_latency
        self.mode = "none"
        self.lock = threading.Lock()
        self.requests = 0
        self.errors = 0
        self.responses = {200: 0, 404: 0, 503: 0}
        self.duration_sum = 0.0
        self.recent = deque(maxlen=100)
        self.logs = deque(maxlen=100)

    def set_fault(self, mode):
        if mode not in {"none", "errors", "latency", "not_found"}:
            raise ValueError("mode must be none, errors, latency or not_found")
        with self.lock:
            self.mode = mode

    def work(self):
        with self.lock:
            mode = self.mode
        started = time.monotonic()
        time.sleep(self.injected_latency if mode == "latency" else 0.005)
        status = 503 if mode == "errors" else (404 if mode == "not_found" else 200)
        duration = time.monotonic() - started
        with self.lock:
            self.requests += 1
            self.errors += int(status >= 500)
            self.responses[status] += 1
            self.duration_sum += duration
            item = {"timestamp": now(), "route": "/work", "status": status,
                    "duration_seconds": round(duration, 4)}
            if status == 503:
                item["message"] = "Simulated upstream unavailable"
            elif status == 404:
                item["message"] = "Simulated business route not found"
            self.recent.append(item)
            self.logs.append(item)
        return status, {"service": "demo-api", "duration_seconds": round(duration, 4)}

    def snapshot(self):
        with self.lock:
            recent = list(self.recent)[-5:]
            durations = sorted(x["duration_seconds"] for x in recent)
            return {"service": "demo-api", "sampled_at": now(),
                    "window": "last 5 requests (lab sample, not a production SLI)", "sample_count": len(recent),
                    "error_rate": sum(x["status"] >= 500 for x in recent) / max(len(recent), 1),
                    "not_found_rate": sum(x["status"] == 404 for x in recent) / max(len(recent), 1),
                    "not_found_total": self.responses[404],
                    "p95_seconds": durations[math.ceil(len(durations) * 0.95) - 1] if durations else 0,
                    "requests_total": self.requests, "errors_total": self.errors}


def make_server(host="127.0.0.1", port=8001, token="local-lab-token", injected_latency=0.8):
    state = DemoState(token, injected_latency)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def authorized(self):
            return hmac.compare_digest(self.headers.get("X-Lab-Token", ""), state.token)

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/health":
                send_json(self, 200, {"service": "demo-api", "alive": True})
            elif path == "/work":
                status, payload = state.work()
                send_json(self, status, payload)
            elif path == "/metrics":
                with state.lock:
                    text = ("# TYPE demo_requests_total counter\n"
                            f'demo_requests_total{{service="demo-api"}} {state.requests}\n'
                            "# TYPE demo_errors_total counter\n"
                            f'demo_errors_total{{service="demo-api"}} {state.errors}\n'
                            "# TYPE demo_request_duration_seconds_sum counter\n"
                            f'demo_request_duration_seconds_sum{{service="demo-api"}} {state.duration_sum}\n'
                            "# TYPE demo_request_duration_seconds_count counter\n"
                            f'demo_request_duration_seconds_count{{service="demo-api"}} {state.requests}\n')
                    text += "# TYPE demo_http_responses_total counter\n" + "".join(
                        f'demo_http_responses_total{{service="demo-api",status="{code}"}} {count}\n'
                        for code, count in state.responses.items())
                raw = text.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; version=0.0.4")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            elif path in {"/lab/metrics", "/lab/logs"}:
                if not self.authorized():
                    send_json(self, 401, {"error": "Invalid lab token"})
                    return
                if path == "/lab/metrics":
                    send_json(self, 200, state.snapshot())
                else:
                    with state.lock:
                        logs = list(state.logs)[-20:]
                    send_json(self, 200, {"service": "demo-api", "entries": logs})
            else:
                send_json(self, 404, {"error": "Not found"})

        def do_POST(self):
            if urlsplit(self.path).path != "/lab/fault":
                send_json(self, 404, {"error": "Not found"})
                return
            if not self.authorized():
                send_json(self, 401, {"error": "Invalid lab token"})
                return
            try:
                mode = read_json(self).get("mode")
                state.set_fault(mode)
                send_json(self, 200, {"mode": mode, "scope": "local simulation"})
            except (ValueError, TypeError) as exc:
                send_json(self, 400, {"error": str(exc)})

    server = ThreadingHTTPServer((host, port), Handler)
    server.state = state
    return server


def main():
    server = make_server(os.getenv("DEMO_HOST", "127.0.0.1"),
                         int(os.getenv("DEMO_PORT", "8001")),
                         os.getenv("LAB_TOKEN", "local-lab-token"))
    if os.getenv("AUTO_TRAFFIC", "1") == "1":
        def traffic():
            while True:
                try:
                    request_json(f"http://127.0.0.1:{server.server_port}/work")
                except (OSError, ValueError):
                    pass
                time.sleep(0.5)
        threading.Thread(target=traffic, daemon=True).start()
    print(f"Demo API listening on {server.server_address}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

