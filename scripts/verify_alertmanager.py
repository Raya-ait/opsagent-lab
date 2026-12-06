"""Verify the real Prometheus -> Alertmanager -> incident pipeline in the lab."""
import argparse
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--prometheus-url", default="http://127.0.0.1:9090")
    parser.add_argument("--scenario", choices=("demo", "nginx", "not-found"), default="demo")
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--output", default="reports/vm-alertmanager.json")
    args = parser.parse_args()

    def api(path, body=None, base=None):
        headers = {"Content-Type": "application/json"}
        if base is None:
            headers["Authorization"] = "Bearer " + os.getenv("OPS_TOKEN", "local-ops-token")
        request = Request((base or args.url).rstrip("/") + path,
                          data=None if body is None else json.dumps(body).encode(),
                          headers=headers)
        with urlopen(request, timeout=15) as response:
            return json.load(response)

    scenario = args.scenario
    alertname = {"nginx": "NginxStopped", "demo": "DemoHighErrorRate", "not-found": "DemoHighNotFoundRate"}[scenario]
    target_job = "vm-host" if scenario == "nginx" else "demo-api"
    report = {"started_at": datetime.now(timezone.utc).isoformat(), "passed": False,
              "scenario": scenario, "scope": "real monitoring pipeline; controlled service fault; lab autoapproval"}
    if scenario == "not-found":
        report["scope"] = "real monitoring pipeline; controlled business 404; manual-review policy; scripted lab reset and verification"
    started = time.monotonic()
    injected = False
    try:
        status = api("/api/status")
        report["mode"] = status["mode"]
        existing = api("/api/incidents")["incidents"]
        if any(i["alertname"] == alertname and i["status"] != "RESOLVED" for i in existing):
            raise RuntimeError("Close existing " + alertname + " incidents before this experiment")
        existing_ids = {i["id"] for i in existing}
        targets = api("/api/v1/targets", base=args.prometheus_url)["data"]["activeTargets"]
        report["targets"] = [{"job": t["labels"].get("job"), "health": t["health"],
                              "last_error": t.get("lastError", "")} for t in targets]
        if not any(t["job"] == target_job and t["health"] == "up" for t in report["targets"]):
            raise RuntimeError("Prometheus target is not up: " + target_job)
        if scenario == "nginx":
            host = api("/api/host")
            before = api("/api/nginx")
            if not host.get("available") or not before.get("http", {}).get("up"):
                raise RuntimeError("Host collector and Nginx must be healthy before this experiment")
            report["host_before"] = host["host"]
            report["nginx_before"] = before
            api("/api/lab/nginx/stop", {})
        else:
            api("/api/lab/fault", {"mode": "not_found" if scenario == "not-found" else "errors"})
        injected = True
        print("Fault enabled for " + scenario + "; waiting for a real Alertmanager webhook (no manual detection).", flush=True)
        deadline = time.monotonic() + args.timeout
        identifier = None
        while time.monotonic() < deadline:
            incidents = api("/api/incidents")["incidents"]
            matches = [i for i in incidents if i["id"] not in existing_ids
                       and i["source"] == "alertmanager" and i["alertname"] == alertname]
            if matches:
                identifier = matches[0]["id"]
                break
            time.sleep(2)
        if identifier is None:
            raise RuntimeError("No new Alertmanager incident arrived within the time limit")
        print("Received Alertmanager incident: " + identifier, flush=True)
        incident = api("/api/incidents/" + identifier)
        while time.monotonic() < deadline:
            incident = api("/api/incidents/" + identifier)
            if incident["status"] not in {"NEW", "INVESTIGATING"}:
                break
            time.sleep(1)
        report["incident_id"] = identifier
        report["source"] = incident["source"]
        report["diagnosis"] = incident["diagnosis"]
        report["evidence"] = incident["evidence"]
        report["detection_and_diagnosis_seconds"] = round(time.monotonic() - started, 3)
        if scenario == "not-found":
            if incident["status"] != "NEEDS_REVIEW" or incident["diagnosis"]["recommended_action"] != "manual_review":
                raise RuntimeError("HTTP 404 must require manual review")
            api("/api/lab/fault", {"mode": "none"})
            result = api("/api/incidents/" + identifier + "/verify", {})
        elif incident["status"] != "AWAITING_APPROVAL":
            raise RuntimeError("Incident is not awaiting approval: " + incident["status"])
        else:
            result = api("/api/incidents/" + identifier + "/approve", {})
        report["final_status"] = result["status"]
        report["verification"] = result["verification"]
        report["events"] = result["events"]
        report["passed"] = result["status"] == "RESOLVED" and result["verification"].get("passed") is True
        if not report["passed"]:
            raise RuntimeError("Business recovery verification did not pass")
    except Exception as exc:
        report["error"] = {"type": type(exc).__name__, "message": str(exc)[:500]}
        raise
    finally:
        if injected:
            try:
                if scenario == "nginx":
                    api("/api/lab/nginx/start", {})
                else:
                    api("/api/lab/fault", {"mode": "none"})
            except Exception as exc:
                report["cleanup_error"] = type(exc).__name__
        report["lab_autoapproval_cycle_seconds"] = round(time.monotonic() - started, 3)
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"passed": report["passed"], "mode": report.get("mode"),
                          "report": str(output), "seconds": report["lab_autoapproval_cycle_seconds"]}), flush=True)


if __name__ == "__main__":
    main()
