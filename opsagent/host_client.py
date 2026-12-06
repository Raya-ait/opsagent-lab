"""HTTP over a dedicated local Unix socket; no Docker socket in the app."""
import http.client
import json
import socket


class HostError(RuntimeError):
    pass


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout=12):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


class HostClient:
    READ_PATHS = {"/v1/host", "/v1/containers", "/v1/nginx", "/v1/nginx/logs"}
    WRITE_PATHS = {"/v1/nginx/start", "/v1/nginx/stop"}

    def __init__(self, path, token):
        self.path = path
        self.token = token

    def request(self, path, method="GET"):
        if not ((method == "GET" and path in self.READ_PATHS) or
                (method == "POST" and path in self.WRITE_PATHS)):
            raise ValueError("Host endpoint is outside the allowlist")
        connection = UnixConnection(self.path)
        try:
            connection.request(method, path, body=b"{}" if method == "POST" else None,
                               headers={"Authorization": "Bearer " + self.token,
                                        "Content-Type": "application/json"})
            response = connection.getresponse()
            raw = response.read(1_000_001)
            if response.status != 200 or len(raw) > 1_000_000:
                raise HostError(f"Host collector HTTP {response.status}")
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise HostError("Invalid host collector response")
            return value
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise HostError("Host collector is unavailable or returned invalid data") from exc
        finally:
            connection.close()

