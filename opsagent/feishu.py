"""Feishu custom-bot notifications with a persistent SQLite outbox."""
import base64
import hashlib
import hmac
import json
import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .common import now


class DeliveryError(RuntimeError):
    def __init__(self, code, retryable=True):
        super().__init__(code)
        self.code, self.retryable = code, retryable


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


def signature(timestamp, secret):
    key = (str(timestamp) + "\n" + secret).encode()
    return base64.b64encode(hmac.new(key, b"", hashlib.sha256).digest()).decode()


def display_time(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(
            timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S UTC+8")
    except (ValueError, AttributeError):
        return str(value or "未提供")[:100]


def card(alert, kind, site="OpsAgent Lab"):
    labels, annotations = alert.get("labels", {}), alert.get("annotations", {})
    name = str(labels.get("alertname", "连通性测试"))[:100]
    state = {"firing": "告警触发", "resolved": "监控恢复", "test": "通知测试"}[kind]
    title = f"[OpsAgent][{state}] {name}"
    lines = [f"环境：{site[:120]}", f"服务：{str(labels.get('service', 'OpsAgent'))[:120]}",
             f"级别：{str(labels.get('severity', 'info'))[:80]}"]
    if labels.get("instance"):
        lines.append("监控实例：" + str(labels["instance"])[:180])
    lines.append("开始时间：" + display_time(alert.get("startsAt")))
    if kind == "resolved":
        lines.extend(["恢复时间：" + display_time(alert.get("endsAt")),
                      "Prometheus 已结束本次告警；业务恢复以平台验证结果为准。"])
    elif kind == "test":
        lines.append("这是一条 OpsAgent 飞书连通性测试消息，不代表真实故障。")
    summary = annotations.get("summary") or annotations.get("description")
    if summary:
        lines.append("说明：" + str(summary)[:1000])
    return {"msg_type": "interactive", "card": {
        "config": {"wide_screen_mode": True},
        "header": {"title": {"tag": "plain_text", "content": title},
                   "template": {"firing": "red", "resolved": "green", "test": "blue"}[kind]},
        "elements": [{"tag": "div", "text": {"tag": "plain_text", "content": "\n".join(lines)}}]}}


class FeishuNotifier:
    RETRY_DELAYS = (5, 15, 60, 180)

    def __init__(self, store, enabled=False, webhook_url="", secret="", site="OpsAgent Lab",
                 repeat_seconds=600, transport=None, clock=time.time):
        self.store, self.enabled = store, enabled
        self.webhook_url, self.secret, self.site = webhook_url.strip(), secret, site
        self.transport, self.clock = transport, clock
        self.config_error = None
        try:
            self.repeat_seconds = max(60, int(repeat_seconds))
        except (ValueError, TypeError):
            self.repeat_seconds = 600
            self.config_error = "FEISHU_REPEAT_SECONDS 必须是秒数"
        if self.webhook_url:
            try:
                url = urlsplit(self.webhook_url)
                valid = (url.scheme == "https" and url.hostname in {"open.feishu.cn", "open.larksuite.com"}
                         and not url.username and not url.password and not url.query and not url.fragment
                         and url.port in {None, 443}
                         and re.fullmatch(r"/open-apis/bot/v2/hook/[A-Za-z0-9_-]+", url.path))
            except ValueError:
                valid = False
            if not valid:
                self.config_error = "Webhook 必须是飞书或 Lark 官方 HTTPS 自定义机器人地址"
        elif self.enabled:
            self.config_error = "请先配置 FEISHU_WEBHOOK_URL"
        self.active = self.enabled and bool(self.webhook_url) and self.config_error is None
        self.stopping = threading.Event()
        self.thread = None
        with self.store.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS feishu_lifecycles (
                    lifecycle TEXT PRIMARY KEY, phase TEXT NOT NULL, last_firing REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS feishu_deliveries (
                    id TEXT PRIMARY KEY, lifecycle TEXT NOT NULL, kind TEXT NOT NULL,
                    title TEXT NOT NULL, message TEXT NOT NULL, status TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0, next_attempt REAL NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    last_error TEXT, sent_at TEXT
                );
                CREATE INDEX IF NOT EXISTS feishu_due ON feishu_deliveries(status,next_attempt);
            """)
            db.execute("UPDATE feishu_deliveries SET status=CASE WHEN attempts>=5 THEN 'FAILED' ELSE 'RETRY' END,next_attempt=?,last_error='worker_restarted_uncertain_delivery' WHERE status='SENDING'", (self.clock(),))
            if not self.active:
                db.execute("UPDATE feishu_deliveries SET status='SUPERSEDED',updated_at=? WHERE status IN ('PENDING','RETRY')", (now(),))

    def _insert(self, db, lifecycle, kind, message):
        identifier, timestamp = uuid.uuid4().hex[:12], now()
        db.execute("""INSERT INTO feishu_deliveries
            (id,lifecycle,kind,title,message,status,next_attempt,created_at,updated_at)
            VALUES(?,?,?,?,?,'PENDING',?,?,?)""", (identifier, lifecycle, kind,
            message["card"]["header"]["title"]["content"], json.dumps(message, ensure_ascii=False),
            self.clock(), timestamp, timestamp))
        return identifier

    def enqueue(self, alerts):
        if not self.active:
            return []
        queued = []
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for alert in alerts:
                kind = alert["status"]
                if kind not in {"firing", "resolved"}:
                    raise ValueError("Invalid notification status")
                identity = json.dumps([alert["labels"], alert.get("startsAt", "")], sort_keys=True)
                lifecycle = hashlib.sha256(identity.encode()).hexdigest()
                state = db.execute("SELECT * FROM feishu_lifecycles WHERE lifecycle=?", (lifecycle,)).fetchone()
                if state and (state["phase"] == "resolved" or
                              (kind == "firing" and self.clock() - state["last_firing"] < self.repeat_seconds)):
                    continue
                last_firing = self.clock() if kind == "firing" else (state["last_firing"] if state else 0)
                db.execute("""INSERT INTO feishu_lifecycles VALUES(?,?,?) ON CONFLICT(lifecycle)
                    DO UPDATE SET phase=excluded.phase,last_firing=excluded.last_firing""", (lifecycle, kind, last_firing))
                if kind == "resolved":
                    db.execute("UPDATE feishu_deliveries SET status='SUPERSEDED',updated_at=? WHERE lifecycle=? AND kind='firing' AND status IN ('PENDING','RETRY','FAILED')", (now(), lifecycle))
                queued.append(self._insert(db, lifecycle, kind, card(alert, kind, self.site)))
        return queued

    def test(self):
        if not self.active:
            raise ValueError("飞书尚未启用或 Webhook 配置无效")
        with self.store.connect() as db:
            return self._insert(db, "test:" + uuid.uuid4().hex, "test", card({"startsAt": now()}, "test", self.site))

    def retry(self, identifier):
        if not self.active:
            raise ValueError("飞书尚未启用或 Webhook 配置无效")
        with self.store.connect() as db:
            row = db.execute("""UPDATE feishu_deliveries SET status='RETRY',attempts=0,next_attempt=?,
                updated_at=?,last_error=NULL WHERE id=? AND status='FAILED'""", (self.clock(), now(), identifier))
            if not row.rowcount:
                raise ValueError("仅可重试 FAILED 状态的通知")

    def _send(self, message):
        payload = dict(message)
        if self.secret:
            timestamp = str(int(self.clock()))
            payload.update(timestamp=timestamp, sign=signature(timestamp, self.secret))
        if self.transport:
            status, body = self.transport(payload)
        else:
            request = Request(self.webhook_url, data=json.dumps(payload, ensure_ascii=False).encode(),
                              headers={"Content-Type": "application/json"}, method="POST")
            try:
                with build_opener(NoRedirect()).open(request, timeout=5) as response:
                    status = response.status
                    raw = response.read(65537)
                    if len(raw) > 65536:
                        raise DeliveryError("response_too_large", False)
                    body = json.loads(raw)
            except HTTPError as exc:
                raise DeliveryError("http_" + str(exc.code), exc.code in {408, 429} or exc.code >= 500) from None
            except (URLError, OSError):
                raise DeliveryError("network_error") from None
            except ValueError:
                raise DeliveryError("invalid_feishu_response", False) from None
        if status != 200:
            raise DeliveryError("http_" + str(status), status in {408, 429} or status >= 500)
        if not isinstance(body, dict):
            raise DeliveryError("invalid_feishu_response", False)
        code = body.get("code", body.get("StatusCode"))
        if str(code) != "0":
            safe_code = str(code) if isinstance(code, int) else "unknown"
            raise DeliveryError("feishu_code_" + safe_code, isinstance(code, int) and code in {9499, 99991400})

    def process_one(self):
        if not self.active:
            return False
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE feishu_deliveries SET status=CASE WHEN attempts>=5 THEN 'FAILED' ELSE 'RETRY' END,last_error='delivery_lease_expired' WHERE status='SENDING' AND next_attempt<=?", (self.clock(),))
            row = db.execute("SELECT * FROM feishu_deliveries WHERE status IN ('PENDING','RETRY') AND next_attempt<=? ORDER BY created_at,id LIMIT 1", (self.clock(),)).fetchone()
            if row is None:
                return False
            item = dict(row)
            phase = db.execute("SELECT phase FROM feishu_lifecycles WHERE lifecycle=?", (item["lifecycle"],)).fetchone()
            if item["kind"] == "firing" and phase and phase["phase"] == "resolved":
                db.execute("UPDATE feishu_deliveries SET status='SUPERSEDED',updated_at=? WHERE id=?", (now(), item["id"]))
                return True
            db.execute("UPDATE feishu_deliveries SET status='SENDING',attempts=attempts+1,next_attempt=?,updated_at=? WHERE id=?", (self.clock() + 30, now(), item["id"]))
        attempts = item["attempts"] + 1
        try:
            self._send(json.loads(item["message"]))
        except Exception as exc:
            error = exc if isinstance(exc, DeliveryError) else DeliveryError("delivery_error")
            with self.store.connect() as db:
                phase = db.execute("SELECT phase FROM feishu_lifecycles WHERE lifecycle=?", (item["lifecycle"],)).fetchone()
                superseded = item["kind"] == "firing" and phase and phase["phase"] == "resolved"
                state = "SUPERSEDED" if superseded else ("RETRY" if error.retryable and attempts <= len(self.RETRY_DELAYS) else "FAILED")
                delay = self.RETRY_DELAYS[min(attempts - 1, len(self.RETRY_DELAYS) - 1)]
                db.execute("UPDATE feishu_deliveries SET status=?,last_error=?,next_attempt=?,updated_at=? WHERE id=?",
                           (state, error.code, self.clock() + delay, now(), item["id"]))
        else:
            with self.store.connect() as db:
                db.execute("UPDATE feishu_deliveries SET status='SENT',last_error=NULL,sent_at=?,updated_at=? WHERE id=?", (now(), now(), item["id"]))
        return True

    def status(self):
        with self.store.connect() as db:
            counts = {row["status"]: row["count"] for row in db.execute("SELECT status,COUNT(*) AS count FROM feishu_deliveries GROUP BY status")}
            recent = [dict(row) for row in db.execute("""SELECT id,kind,title,status,attempts,last_error,created_at,sent_at
                FROM feishu_deliveries ORDER BY created_at DESC,id DESC LIMIT 20""")]
        return {"enabled": self.enabled, "configured": bool(self.webhook_url) and self.config_error is None,
                "active": self.active, "signing_enabled": bool(self.secret), "config_error": self.config_error,
                "repeat_seconds": self.repeat_seconds, "counts": counts, "recent": recent}

    def start(self):
        if not self.active or self.thread:
            return
        def work():
            while not self.stopping.is_set():
                try:
                    processed = self.process_one()
                except Exception:
                    processed = False
                self.stopping.wait(0.7 if processed else 0.5)
        self.thread = threading.Thread(target=work, name="feishu-outbox", daemon=True)
        self.thread.start()

    def close(self):
        self.stopping.set()
        if self.thread:
            self.thread.join(timeout=6)
