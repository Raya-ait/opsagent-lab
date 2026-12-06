import json
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path

from .common import now


class Store:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS incidents (
                    id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
                    alertname TEXT NOT NULL, service TEXT NOT NULL,
                    source TEXT NOT NULL, status TEXT NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    diagnosis_at TEXT, diagnosis TEXT, evidence TEXT, verification TEXT
                );
                CREATE UNIQUE INDEX IF NOT EXISTS one_active_incident
                ON incidents(fingerprint) WHERE status != 'RESOLVED';
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id TEXT NOT NULL,
                    timestamp TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL
                );
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self, alertname, service, source):
        fingerprint = f"{service}:{alertname}"
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT id FROM incidents WHERE fingerprint=? AND status!='RESOLVED'",
                                  (fingerprint,)).fetchone()
            if existing:
                return existing["id"], False
            identifier = uuid.uuid4().hex[:12]
            timestamp = now()
            db.execute("""INSERT INTO incidents
                (id,fingerprint,alertname,service,source,status,created_at,updated_at)
                VALUES (?,?,?,?,?,'NEW',?,?)""",
                       (identifier, fingerprint, alertname, service, source, timestamp, timestamp))
            self._event(db, identifier, "alert_received", {"source": source})
        return identifier, True

    @staticmethod
    def _event(db, identifier, kind, detail):
        db.execute("INSERT INTO events(incident_id,timestamp,kind,detail) VALUES(?,?,?,?)",
                   (identifier, now(), kind, json.dumps(detail, ensure_ascii=False)))

    def event(self, identifier, kind, detail):
        with self.connect() as db:
            self._event(db, identifier, kind, detail)

    def transition(self, identifier, expected, status, **fields):
        if not set(fields) <= {"diagnosis_at", "diagnosis", "evidence", "verification"}:
            raise ValueError("Invalid update fields")
        updates = {"status": status, "updated_at": now(), **fields}
        updates = {k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v
                   for k, v in updates.items()}
        with self.connect() as db:
            sql = ("UPDATE incidents SET " + ",".join(f"{key}=?" for key in updates)
                   + " WHERE id=? AND status IN (" + ",".join("?" for _ in expected) + ")")
            cursor = db.execute(sql, [*updates.values(), identifier, *expected])
            if cursor.rowcount:
                self._event(db, identifier, "state_changed", {"to": status})
            return cursor.rowcount == 1

    def get(self, identifier):
        with self.connect() as db:
            row = db.execute("SELECT * FROM incidents WHERE id=?", (identifier,)).fetchone()
            if row is None:
                return None
            result = dict(row)
            for key in ("diagnosis", "evidence", "verification"):
                result[key] = json.loads(result[key]) if result[key] else None
            result["events"] = [{**dict(r), "detail": json.loads(r["detail"])} for r in db.execute(
                "SELECT * FROM events WHERE incident_id=? ORDER BY id", (identifier,))]
            return result

    def list(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute("""SELECT id,alertname,service,source,status,
                created_at,updated_at FROM incidents ORDER BY created_at DESC LIMIT 50""")]

    def recover_interrupted(self):
        with self.connect() as db:
            rows = db.execute("SELECT id FROM incidents WHERE status IN ('NEW','INVESTIGATING','EXECUTING','VERIFYING')").fetchall()
            for row in rows:
                db.execute("UPDATE incidents SET status='NEEDS_REVIEW',updated_at=? WHERE id=?",
                           (now(), row["id"]))
                self._event(db, row["id"], "process_restarted", {"action": "manual review required"})
