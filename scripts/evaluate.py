"""Repeat controlled scenarios against a running API. Auto-approval is lab-only."""
import argparse
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--runs", type=int, default=2, help="Repetitions per injected fault (1-20)")
    parser.add_argument("--output", default="reports/evaluation.json")
    args = parser.parse_args()
    if not 1 <= args.runs <= 20:
        parser.error("--runs must be between 1 and 20")
    def api(path, body=None):
        request = Request(args.url.rstrip("/") + path,
                          data=None if body is None else json.dumps(body).encode(),
                          headers={"Content-Type": "application/json",
                                   "Authorization": "Bearer " + os.getenv("OPS_TOKEN", "local-ops-token")})
        try:
            with urlopen(request, timeout=20) as response:
                return json.load(response)
        except HTTPError as exc:
            raise RuntimeError(f"API HTTP {exc.code}: {exc.read(500).decode()}") from None
    status = api("/api/status")
    rows = []
    try:
        for run in range(args.runs):
            for mode, expected in (("errors", "http_errors"), ("latency", "latency")):
                api("/api/lab/fault", {"mode": mode})
                started = time.monotonic()
                detection = api("/api/lab/detect", {})
                identifier = detection.get("incident_id")
                if not identifier:
                    raise RuntimeError("Injected fault was not detected")
                if not detection.get("created"):
                    raise RuntimeError("An active incident already exists. Verify/close it before evaluating fresh cases.")
                deadline = time.monotonic() + 180
                while True:
                    incident = api("/api/incidents/" + identifier)
                    if incident["status"] not in {"NEW", "INVESTIGATING"}:
                        break
                    if time.monotonic() > deadline:
                        raise RuntimeError("Diagnosis timed out")
                    time.sleep(0.2)
                diagnosis_seconds = time.monotonic() - started
                predicted = (incident.get("diagnosis") or {}).get("category", "unknown")
                if incident["status"] == "AWAITING_APPROVAL":
                    incident = api("/api/incidents/" + identifier + "/approve", {})
                rows.append({"run": run + 1, "fault": mode, "expected_category": expected,
                             "predicted_category": predicted, "correct": predicted == expected,
                             "diagnosis_mode": (incident.get("diagnosis") or {}).get("mode"),
                             "diagnosis_seconds": round(diagnosis_seconds, 3),
                             "lab_autoapproval_cycle_seconds": round(time.monotonic() - started, 3),
                             "final_status": incident["status"], "incident_id": identifier})
                print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
                api("/api/lab/fault", {"mode": "none"})
                if incident["status"] != "RESOLVED":
                    api("/api/incidents/" + identifier + "/verify", {})
        healthy = api("/api/lab/detect", {})
        report = {"generated_at": datetime.now(timezone.utc).isoformat(), "mode": status["mode"],
                  "scope": "2 fixed injected faults; no human baseline; lab autoapproval",
                  "real_llm_evaluated": any(x["diagnosis_mode"] == "llm" for x in rows),
                  "classification_accuracy": sum(x["correct"] for x in rows) / len(rows),
                  "recovery_success_rate": sum(x["final_status"] == "RESOLVED" for x in rows) / len(rows),
                  "healthy_probe_passed": healthy["healthy"], "cases": rows}
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Report: {output.resolve()}")
    finally:
        api("/api/lab/fault", {"mode": "none"})


if __name__ == "__main__":
    main()
