"""Predict, then execute a one-line threshold change in an isolated module copy."""
import argparse
import difflib
import hashlib
import json
import sys
import tempfile
import threading
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from opsagent.common import now, request_json
from opsagent.demo import make_server
from opsagent.service import IncidentService


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--predict", required=True, choices=("still_alerts", "missed_by_manual_detection"))
    parser.add_argument("--output", default="reports/threshold-experiment.json")
    args = parser.parse_args()
    source_path = ROOT / "opsagent" / "service.py"
    original = source_path.read_bytes()
    source = original.decode("utf-8")
    before = 'if sum(x["status"] >= 500 for x in samples) / len(samples) >= 0.2:'
    after = before.replace(">= 0.2", ">= 0.8")
    if source.count(before) != 1:
        parser.error("The expected source line changed; review the experiment against the current code")
    changed = source.replace(before, after)
    report = {"started_at": now(), "prediction_before_execution": args.predict,
              "change": {"before": before, "after": after},
              "scope": "isolated Python module plus real local HTTP samples; no Prometheus or VM changes"}
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("Prediction saved BEFORE execution: " + args.predict, flush=True)
    print("".join(difflib.unified_diff(source.splitlines(True), changed.splitlines(True),
                                      fromfile="original/service.py", tofile="experiment/service.py")), flush=True)
    server = make_server(port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        samples = []
        for mode in ("errors", "errors", "none", "none", "none"):
            server.state.set_fault(mode)
            status, payload = request_json(f"http://127.0.0.1:{server.server_port}/work")
            samples.append({"status": status, "duration_seconds": payload["duration_seconds"]})
        with tempfile.TemporaryDirectory(prefix="opsagent-threshold-") as directory:
            path = Path(directory) / "service.py"
            path.write_text(changed, encoding="utf-8")
            module = types.ModuleType("opsagent._threshold_experiment")
            module.__package__ = "opsagent"
            exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), module.__dict__)
            fixture = types.SimpleNamespace(latency_threshold=0.6)
            baseline = IncidentService.classify(fixture, samples)
            modified = module.IncidentService.classify(fixture, samples)
        observed = "missed_by_manual_detection" if baseline and modified is None else "still_alerts"
        report.update({"finished_at": now(), "actual_http_samples": samples, "error_fraction": 0.4,
                       "original_classification": baseline, "modified_classification": modified,
                       "observed": observed, "prediction_matched": observed == args.predict,
                       "original_file_unchanged": source_path.read_bytes() == original,
                       "original_sha256": hashlib.sha256(original).hexdigest(),
                       "prometheus_threshold_unchanged": True})
        assert baseline == "DemoHighErrorRate" and modified is None, report
        assert report["original_file_unchanged"]
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


if __name__ == "__main__":
    main()
