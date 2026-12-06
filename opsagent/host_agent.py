"""Linux host collector with a fixed runbook for one Compose Nginx service."""
import argparse
import hmac
import json
import os
import shutil
import socket
import socketserver
import stat
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .common import now, read_json, send_json


class HostMetrics:
    def __init__(self, proc_root="/proc", disk_root="/"):
        self.proc = Path(proc_root)
        self.disk_root = disk_root
        self.previous = None
        self.cpu_percent = None
        self.lock = threading.Lock()

    def sample_cpu(self):
        fields = self.proc.joinpath("stat").read_text().splitlines()[0].split()
        if fields[0] != "cpu" or len(fields) < 6:
            raise ValueError("Invalid /proc/stat")
        ticks = [int(x) for x in fields[1:9]]
        total, idle = sum(ticks), ticks[3] + ticks[4]
        with self.lock:
            if self.previous:
                delta = total - self.previous[0]
                if delta > 0:
                    self.cpu_percent = round(max(0, min(100, 100 * (1 - (idle - self.previous[1]) / delta))), 2)
            self.previous = (total, idle)

    def snapshot(self):
        memory = {}
        for line in self.proc.joinpath("meminfo").read_text().splitlines():
            key, value = line.split(":", 1)
            memory[key] = int(value.split()[0]) * 1024
        total = memory["MemTotal"]
        available = memory.get("MemAvailable", memory.get("MemFree", 0))
        disk = shutil.disk_usage(self.disk_root)
        with self.lock:
            cpu_percent = self.cpu_percent
        return {"source": "Linux VM host /proc and root filesystem", "hostname": socket.gethostname(),
                "sampled_at": now(), "uptime_seconds": float(self.proc.joinpath("uptime").read_text().split()[0]),
                "cpu": {"usage_percent": cpu_percent, "logical_cores": os.cpu_count(),
                        "load_average": list(os.getloadavg()) if hasattr(os, "getloadavg") else None},
                "memory": {"total_bytes": total, "available_bytes": available,
                           "used_percent": round(100 * (total - available) / total, 2)},
                "disk": {"mount": self.disk_root, "total_bytes": disk.total, "free_bytes": disk.free,
                         "used_percent": round(100 * disk.used / disk.total, 2)}}


class HostInspector:
    SERVICES = {"opsagent", "demo-api", "prometheus", "alertmanager", "nginx-web"}

    def __init__(self, project="opsagent-lab", metrics=None):
        self.project = project
        self.metrics = metrics or HostMetrics()
        self.action_lock = threading.Lock()

    def _docker(self, arguments):
        result = subprocess.run(["docker", "--host", "unix:///var/run/docker.sock", *arguments],
                                capture_output=True, text=True, errors="replace", timeout=12, check=False)
        if result.returncode:
            raise RuntimeError("Docker operation failed")
        output = result.stdout + (result.stderr if arguments[0] == "logs" else "")
        if len(output) > 1_000_000:
            raise ValueError("Docker response exceeds limit")
        return output

    def containers(self):
        identifiers = self._docker(["ps", "-aq", "--filter", "label=com.docker.compose.project=" + self.project]).split()
        if not identifiers:
            return {"project": self.project, "containers": []}
        if len(identifiers) > 30 or any(len(i) > 64 or not all(c in "0123456789abcdef" for c in i) for i in identifiers):
            raise ValueError("Unexpected Docker identifiers")
        raw = json.loads(self._docker(["inspect", *identifiers]))
        containers = []
        for item in raw:
            labels = item["Config"].get("Labels") or {}
            service = labels.get("com.docker.compose.service")
            if labels.get("com.docker.compose.project") != self.project or service not in self.SERVICES:
                continue
            state = item["State"]
            containers.append({"id": item["Id"], "name": item["Name"].lstrip("/"), "service": service,
                               "image": item["Config"]["Image"], "managed": True,
                               "status": state["Status"], "running": state["Running"],
                               "exit_code": state.get("ExitCode"), "oom_killed": state.get("OOMKilled", False),
                               "restart_count": item.get("RestartCount", 0),
                               "started_at": state.get("StartedAt"), "finished_at": state.get("FinishedAt")})
        return {"project": self.project, "containers": containers}

    def nginx(self):
        matches = [c for c in self.containers()["containers"] if c["service"] == "nginx-web"]
        if len(matches) > 1:
            raise ValueError("Multiple Nginx containers require manual review")
        return {"exists": bool(matches), "container": matches[0] if matches else None}

    def logs(self):
        target = self.nginx()
        if not target["exists"]:
            return {"service": "nginx-web", "entries": [], "reason": "Container does not exist"}
        output = self._docker(["logs", "--tail", "30", "--timestamps", target["container"]["id"]])
        return {"service": "nginx-web", "source": "docker logs --tail 30", "entries": [line[:1000] for line in output.splitlines()[-30:]]}

    def action(self, action):
        if action not in {"start", "stop"}:
            raise ValueError("Runbook is outside the allowlist")
        with self.action_lock:
            target = self.nginx()
            if not target["exists"]:
                raise ValueError("Create the project Nginx container before using this runbook")
            container = target["container"]
            if action == "start" and container.get("oom_killed"):
                raise ValueError("Nginx has an OOM record; inspect memory before starting it")
            if action == "start" and container["status"] not in {"exited", "created", "running"}:
                raise ValueError("Nginx state requires manual review")
            changed = container["running"] != (action == "start")
            if changed:
                arguments = ["stop", "--time", "3", container["id"]] if action == "stop" else ["start", container["id"]]
                self._docker(arguments)
            print(json.dumps({"timestamp": now(), "action": action + "_nginx", "changed": changed,
                              "container_id": container["id"][:12]}), flush=True)
            return {"action": action + "_nginx", "changed": changed, **self.nginx()}


class UnixHTTPServer(ThreadingHTTPServer):
    address_family = getattr(socket, "AF_UNIX", socket.AF_INET)

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "localhost", 0


def make_server(path, token, inspector, gid=1000):
    if not token:
        raise ValueError("HOST_AGENT_TOKEN is required")
    socket_path = Path(path)
    socket_path.parent.mkdir(parents=True, exist_ok=True)
    if socket_path.exists():
        if not stat.S_ISSOCK(socket_path.stat().st_mode):
            raise ValueError("Refusing to replace a non-socket file")
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        probe.settimeout(1)
        try:
            probe.connect(str(socket_path))
        except ConnectionRefusedError:
            socket_path.unlink()
        else:
            raise ValueError("Host collector is already running")
        finally:
            probe.close()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def dispatch(self, method):
            if not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + token):
                send_json(self, 401, {"error": "Invalid host token"})
                return
            try:
                if method == "GET":
                    routes = {"/v1/host": inspector.metrics.snapshot, "/v1/containers": inspector.containers,
                              "/v1/nginx": inspector.nginx, "/v1/nginx/logs": inspector.logs}
                    if self.path not in routes:
                        send_json(self, 404, {"error": "Not found"})
                        return
                    value = routes[self.path]()
                else:
                    if self.path not in {"/v1/nginx/start", "/v1/nginx/stop"}:
                        send_json(self, 404, {"error": "Not found"})
                        return
                    if read_json(self) != {}:
                        raise ValueError("Runbook arguments are not supported")
                    value = inspector.action(self.path.rsplit("/", 1)[-1])
                send_json(self, 200, value)
            except ValueError as exc:
                send_json(self, 409, {"error": str(exc)})
            except Exception as exc:
                send_json(self, 503, {"error": type(exc).__name__})

        def do_GET(self):
            self.dispatch("GET")

        def do_POST(self):
            self.dispatch("POST")

    server = UnixHTTPServer(str(socket_path), Handler)
    os.chmod(socket_path, 0o660)
    os.chown(socket_path, os.getuid(), gid)
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", required=True)
    parser.add_argument("--project", default="opsagent-lab")
    parser.add_argument("--gid", type=int, default=1000)
    args = parser.parse_args()
    if os.name != "posix":
        parser.error("The host collector must run on the Linux virtual machine")
    inspector = HostInspector(args.project)
    inspector.metrics.sample_cpu()
    stopping = threading.Event()
    def sampler():
        while not stopping.wait(1):
            try:
                inspector.metrics.sample_cpu()
            except (OSError, ValueError):
                pass
    threading.Thread(target=sampler, daemon=True).start()
    server = make_server(args.socket, os.getenv("HOST_AGENT_TOKEN", ""), inspector, args.gid)
    print("Host collector listening on the project Unix socket", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stopping.set()
        server.server_close()


if __name__ == "__main__":
    main()
