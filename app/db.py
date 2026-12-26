from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Database:
    def __init__(self, path: Path):
        self.path = path

    def connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def initialize(self) -> None:
        with closing(self.connect()) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS claims (
                    claim_id TEXT PRIMARY KEY,
                    policy_number TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    fields_json TEXT NOT NULL DEFAULT '{}',
                    lines_json TEXT NOT NULL DEFAULT '[]',
                    fraud_json TEXT NOT NULL DEFAULT '[]',
                    decision TEXT,
                    payable_amount REAL,
                    billed_amount REAL,
                    reason TEXT,
                    policy_json TEXT NOT NULL DEFAULT '{}',
                    metrics_json TEXT NOT NULL DEFAULT '{}',
                    source TEXT NOT NULL DEFAULT 'workbench',
                    network_status TEXT NOT NULL DEFAULT 'unknown',
                    soap_status TEXT
                );
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    claim_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    progress INTEGER NOT NULL DEFAULT 0,
                    stage TEXT NOT NULL DEFAULT 'queued',
                    files_json TEXT NOT NULL DEFAULT '[]',
                    network_status TEXT NOT NULL DEFAULT 'unknown',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    error TEXT,
                    FOREIGN KEY(claim_id) REFERENCES claims(claim_id)
                );
                CREATE TABLE IF NOT EXISTS documents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    claim_id TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    path TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    page_count INTEGER NOT NULL DEFAULT 0,
                    content_fingerprint TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(claim_id) REFERENCES claims(claim_id)
                );
                CREATE INDEX IF NOT EXISTS idx_documents_sha256 ON documents(sha256);
                CREATE TABLE IF NOT EXISTS audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    claim_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    details_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(claim_id) REFERENCES claims(claim_id)
                );
                """
            )
            job_columns = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
            if "progress" not in job_columns:
                conn.execute("ALTER TABLE jobs ADD COLUMN progress INTEGER NOT NULL DEFAULT 0")
            if "stage" not in job_columns:
                conn.execute("ALTER TABLE jobs ADD COLUMN stage TEXT NOT NULL DEFAULT 'queued'")
            if "network_status" not in job_columns:
                conn.execute("ALTER TABLE jobs ADD COLUMN network_status TEXT NOT NULL DEFAULT 'unknown'")
            claim_columns = {row[1] for row in conn.execute("PRAGMA table_info(claims)")}
            if "network_status" not in claim_columns:
                conn.execute("ALTER TABLE claims ADD COLUMN network_status TEXT NOT NULL DEFAULT 'unknown'")
            document_columns = {row[1] for row in conn.execute("PRAGMA table_info(documents)")}
            if "content_fingerprint" not in document_columns:
                conn.execute("ALTER TABLE documents ADD COLUMN content_fingerprint TEXT")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_content_fingerprint ON documents(content_fingerprint)")

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        with closing(self.connect()) as conn:
            with conn:
                conn.execute(sql, params)

    def one(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Row | None:
        with closing(self.connect()) as conn:
            return conn.execute(sql, params).fetchone()

    def all(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with closing(self.connect()) as conn:
            return conn.execute(sql, params).fetchall()

    def audit(self, claim_id: str, event_type: str, actor: str, details: dict[str, Any]) -> None:
        self.execute(
            "INSERT INTO audit_events(claim_id,event_type,actor,details_json,created_at) VALUES(?,?,?,?,?)",
            (claim_id, event_type, actor, json.dumps(details, ensure_ascii=False), utc_now()),
        )


