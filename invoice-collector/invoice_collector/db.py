"""SQLite storage for documents, processed messages and vendor rules."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager

from . import config

_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id    TEXT,
    source        TEXT,      -- attachment | link | email_body
    sender        TEXT,
    subject       TEXT,
    email_date    TEXT,
    file_path     TEXT,      -- relative to root_dir
    file_hash     TEXT UNIQUE,
    mime          TEXT,
    month         TEXT,      -- YYYY-MM (document date, else email date)
    vendor        TEXT,
    vendor_tax_id TEXT,
    doc_type      TEXT,
    doc_number    TEXT,
    doc_date      TEXT,
    total         REAL,
    vat           REAL,
    currency      TEXT,
    customer_name TEXT,
    customer_tax_id TEXT,
    description   TEXT,
    auto_class    TEXT,      -- business | review | income | not_invoice
    user_class    TEXT,      -- business | private | not_invoice | NULL
    duplicate_of  INTEGER,
    warnings      TEXT,      -- JSON list
    created_at    TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS messages (
    message_id  TEXT PRIMARY KEY,
    status      TEXT,        -- done | no_document | needs_login | error
    sender      TEXT,
    subject     TEXT,
    email_date  TEXT,
    note        TEXT,
    link        TEXT,
    processed_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS vendor_rules (
    vendor_key  TEXT PRIMARY KEY,
    class       TEXT          -- business | private | not_invoice
);
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT DEFAULT CURRENT_TIMESTAMP,
    finished_at TEXT,
    found       INTEGER DEFAULT 0,
    added       INTEGER DEFAULT 0,
    errors      INTEGER DEFAULT 0,
    log         TEXT
);
"""


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.data_dir() / "invoices.db", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def conn():
    with _lock:
        c = _connect()
        try:
            yield c
            c.commit()
        finally:
            c.close()


def init() -> None:
    with conn() as c:
        c.executescript(SCHEMA)


def row_to_doc(r: sqlite3.Row) -> dict:
    d = dict(r)
    d["warnings"] = json.loads(d.get("warnings") or "[]")
    d["final_class"] = d["user_class"] or d["auto_class"]
    return d


def vendor_key(name: str | None, tax_id: str | None = None) -> str:
    if tax_id and tax_id.strip():
        return "id:" + "".join(ch for ch in tax_id if ch.isdigit())
    return "name:" + "".join(ch for ch in (name or "").lower() if ch.isalnum())


def get_rule(name: str | None, tax_id: str | None) -> str | None:
    keys = [vendor_key(name, tax_id), vendor_key(name)]
    with conn() as c:
        for k in keys:
            r = c.execute("SELECT class FROM vendor_rules WHERE vendor_key=?", (k,)).fetchone()
            if r:
                return r["class"]
    return None


def set_rule(name: str | None, tax_id: str | None, cls: str | None) -> None:
    with conn() as c:
        for k in {vendor_key(name, tax_id), vendor_key(name)}:
            if k in ("name:", "id:"):
                continue
            if cls:
                c.execute("INSERT OR REPLACE INTO vendor_rules VALUES (?,?)", (k, cls))
            else:
                c.execute("DELETE FROM vendor_rules WHERE vendor_key=?", (k,))
