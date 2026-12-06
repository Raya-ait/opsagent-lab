import json
import time
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def now():
    return datetime.now(timezone.utc).isoformat()


def request_json(url, *, method="GET", body=None, headers=None, timeout=5):
    payload = None if body is None else json.dumps(body).encode()
    req = Request(url, data=payload, method=method,
                  headers={"Content-Type": "application/json", **(headers or {})})
    try:
        response = urlopen(req, timeout=timeout)
    except HTTPError as exc:
        response = exc
    with response:
        data = response.read(1_000_001)
        if len(data) > 1_000_000:
            raise ValueError("HTTP response exceeds 1 MB")
        return response.status, json.loads(data)


def send_json(handler, status, payload):
    data = json.dumps(payload, ensure_ascii=False).encode()
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(data)


def read_json(handler):
    length = int(handler.headers.get("Content-Length", "0"))
    if not 0 < length <= 65536:
        raise ValueError("Request must contain at most 64 KB of JSON")
    data = json.loads(handler.rfile.read(length))
    if not isinstance(data, dict):
        raise ValueError("JSON object required")
    return data


def probe_http(url, timeout=3):
    start = time.monotonic()
    try:
        try:
            response = urlopen(url, timeout=timeout)
        except HTTPError as exc:
            response = exc
        with response:
            response.read(512)
            status = response.status
        return {"up": 200 <= status < 300, "status": status,
                "duration_seconds": round(time.monotonic() - start, 4), "checked_at": now()}
    except OSError as exc:
        return {"up": False, "status": 0, "error_type": type(exc).__name__,
                "duration_seconds": round(time.monotonic() - start, 4), "checked_at": now()}

