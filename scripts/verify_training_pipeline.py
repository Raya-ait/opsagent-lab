"""Run a separate local Prometheus -> Alertmanager -> SQLite 404 exercise."""
import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from opsagent.agent import Agent
from opsagent.common import now, request_json
from opsagent.demo import make_server as demo_server
from opsagent.server import make_server as api_server
from opsagent.service import IncidentService
from opsagent.store import Store


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def wait_for(predicate, timeout, label):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.5)
    raise RuntimeError("Timed out: " + label)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prometheus", default=str(ROOT / "data/monitoring-tools/prometheus.exe"))
    parser.add_argument("--alertmanager", default=str(ROOT / "data/monitoring-tools/alertmanager.exe"))
    parser.add_argument("--output", default="reports/training-404-pipeline.json")
    args = parser.parse_args()
    for binary in (args.prometheus, args.alertmanager):
        if not Path(binary).is_file():
            parser.error("Monitoring binary not found: " + binary)
    report = {"started_at": now(), "passed": False, "scenario": "business HTTP 404",
              "scope": "separate local processes; real Prometheus and Alertmanager; temporary SQLite",
              "mode": "replay", "external_model_used": False, "vm_changed": False,
              "feishu_messages_sent": False, "scrape_and_evaluation_interval_seconds": 1,
              "rule_window_seconds": 30, "rule_hold_seconds": 10}
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="opsagent-404-") as directory:
        work = Path(directory)
        demo = demo_server(port=0)
        store = Store(work / "incidents.db")
        service = IncidentService(store, Agent(), f"http://127.0.0.1:{demo.server_port}", "local-lab-token")
        token = uuid.uuid4().hex
        api = api_server(service, port=0, token=token)  # No notification worker is created.
        threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in (demo, api)]
        for thread in threads:
            thread.start()
        prom_port, am_port = free_port(), free_port()
        while am_port == prom_port:
            am_port = free_port()
        prom_url = f"http://127.0.0.1:{prom_port}"
        api_url = f"http://127.0.0.1:{api.server_port}"
        am_config = {"route": {"receiver": "lab", "group_by": ["alertname", "service"],
                               "group_wait": "1s", "group_interval": "1s", "repeat_interval": "1m"},
                     "receivers": [{"name": "lab", "webhook_configs": [{
                         "url": api_url + "/api/alerts", "send_resolved": True,
                         "http_config": {"authorization": {"type": "Bearer", "credentials": token}}}]}]}
        prom_config = {"global": {"scrape_interval": "1s", "evaluation_interval": "1s"},
                       "rule_files": [str(ROOT / "monitoring/alerts.yml")],
                       "alerting": {"alertmanagers": [{"static_configs": [{"targets": [f"127.0.0.1:{am_port}"]}]}]},
                       "scrape_configs": [{"job_name": "demo-api", "static_configs": [{"targets": [f"127.0.0.1:{demo.server_port}"]}]}]}
        (work / "alertmanager.json").write_text(json.dumps(am_config), encoding="utf-8")
        (work / "prometheus.json").write_text(json.dumps(prom_config), encoding="utf-8")
        processes, logs = [], []
        stopping = threading.Event()
        traffic = None

        def api_post(path, body):
            code, value = request_json(api_url + path, method="POST", body=body,
                                       headers={"Authorization": "Bearer " + token})
            if code not in {200, 202}:
                raise RuntimeError("Exercise API rejected " + path)
            return value

        def active_alerts():
            return request_json(prom_url + "/api/v1/alerts")[1]["data"]["alerts"]

        try:
            commands = [
                [args.alertmanager, "--config.file=" + str(work / "alertmanager.json"),
                 "--storage.path=" + str(work / "am-data"), f"--web.listen-address=127.0.0.1:{am_port}",
                 "--cluster.listen-address="],
                [args.prometheus, "--config.file=" + str(work / "prometheus.json"),
                 "--storage.tsdb.path=" + str(work / "prom-data"), f"--web.listen-address=127.0.0.1:{prom_port}"],
            ]
            for index, command in enumerate(commands):
                log = (work / f"process-{index}.log").open("wb")
                logs.append(log)
                processes.append(subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0))

            def ready():
                if any(p.poll() is not None for p in processes):
                    raise RuntimeError("A monitoring process exited; see process log in report")
                try:
                    return request_json(prom_url + "/api/v1/targets")[1].get("status") == "success"
                except (OSError, ValueError):
                    return False
            wait_for(ready, 25, "monitoring startup")

            def send_traffic():
                while not stopping.is_set():
                    try:
                        request_json(f"http://127.0.0.1:{demo.server_port}/work")
                    except (OSError, ValueError):
                        pass
                    stopping.wait(0.1)
            traffic = threading.Thread(target=send_traffic, daemon=True)
            traffic.start()
            time.sleep(4)
            assert not any(a["labels"]["alertname"] == "DemoHighNotFoundRate" for a in active_alerts())
            api_post("/api/lab/fault", {"mode": "not_found"})
            report["fault_injected_at"] = now()
            print("Business 404 injected; waiting for real Prometheus and Alertmanager (no manual detection).", flush=True)

            def diagnosed():
                for incident in store.list():
                    if incident["alertname"] == "DemoHighNotFoundRate" and incident["source"] == "alertmanager":
                        value = store.get(incident["id"])
                        if value["status"] not in {"NEW", "INVESTIGATING"}:
                            return value
                return None
            incident = wait_for(diagnosed, 90, "Alertmanager webhook and diagnosis")
            report.update({"incident_received_at": now(), "incident_id": incident["id"],
                           "source": incident["source"], "status_before_reset": incident["status"],
                           "diagnosis": incident["diagnosis"], "evidence": incident["evidence"]})
            assert incident["status"] == "NEEDS_REVIEW"
            assert incident["diagnosis"]["category"] == "http_not_found"
            assert incident["diagnosis"]["recommended_action"] == "manual_review"
            assert any(a["labels"]["alertname"] == "DemoHighNotFoundRate" and a["state"] == "firing" for a in active_alerts())
            print("Real Alertmanager incident stored in SQLite: " + incident["id"], flush=True)
            api_post("/api/lab/fault", {"mode": "none"})
            report["lab_operator_reset_at"] = now()
            result = api_post("/api/incidents/" + incident["id"] + "/verify", {})
            assert result["status"] == "RESOLVED" and result["verification"]["passed"]
            report.update({"final_status": result["status"], "verification": result["verification"],
                           "events": result["events"]})
            wait_for(lambda: not any(a["labels"]["alertname"] == "DemoHighNotFoundRate" for a in active_alerts()),
                     55, "Prometheus window recovery")
            report.update({"monitoring_recovered_at": now(), "passed": True})
        except Exception as exc:
            report["error"] = {"type": type(exc).__name__, "message": str(exc)[:400]}
            raise
        finally:
            stopping.set()
            if traffic is not None:
                traffic.join(timeout=4)
            for process in processes:
                if process.poll() is None:
                    process.terminate()
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            for log in logs:
                log.close()
            if not report["passed"]:
                report["monitoring_process_logs"] = [(work / f"process-{i}.log").read_text(
                    encoding="utf-8", errors="replace")[-3000:] for i in range(len(logs))]
            api.shutdown()
            api.server_close()
            service.close()
            demo.shutdown()
            demo.server_close()
            for thread in threads:
                thread.join()
            report["finished_at"] = now()
            output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({"passed": report["passed"], "report": str(output)}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
