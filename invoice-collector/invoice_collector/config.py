"""Paths and user settings.

Everything the app keeps lives in one folder on the Desktop:
    Desktop/איסוף חשבוניות/
        חשבוניות/2026-11/...      downloaded documents, one folder per month
        ייצוא/2026-11/...          exports for the accountant / Green Invoice
        .data/                     database, thumbnails, tokens, settings (hidden)
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

APP_NAME = "איסוף חשבוניות"
PORT = 8765


def desktop_dir() -> Path:
    """The real Desktop folder, including when OneDrive moved it."""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
            # CSIDL_DESKTOPDIRECTORY = 0x10
            if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf) == 0:
                return Path(buf.value)
        except Exception:
            pass
        for cand in (
            Path(os.environ.get("OneDrive", "")) / "Desktop",
            Path.home() / "OneDrive" / "Desktop",
        ):
            if cand.parent != Path(".") and cand.exists():
                return cand
    return Path.home() / "Desktop"


def root_dir() -> Path:
    override = os.environ.get("INVOICE_COLLECTOR_HOME")
    base = Path(override) if override else desktop_dir() / APP_NAME
    base.mkdir(parents=True, exist_ok=True)
    return base


def data_dir() -> Path:
    d = root_dir() / ".data"
    d.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.kernel32.SetFileAttributesW(str(d), 0x02)  # hidden
        except Exception:
            pass
    return d


def docs_dir() -> Path:
    d = root_dir() / "חשבוניות"
    d.mkdir(parents=True, exist_ok=True)
    return d


def exports_dir() -> Path:
    d = root_dir() / "ייצוא"
    d.mkdir(parents=True, exist_ok=True)
    return d


def thumbs_dir() -> Path:
    d = data_dir() / "thumbs"
    d.mkdir(parents=True, exist_ok=True)
    return d


DEFAULTS: dict = {
    # How the company name may be written on a document. Matching ignores
    # spaces, quotes and punctuation, so 'בר סנפיר בע"מ' matches 'בר-סנפיר בעמ'.
    "company_names": ['בר סנפיר בע"מ', "Bar Snapir Ltd", "Bar Snapir LTD."],
    # Company registration numbers (ח.פ.). Filled automatically from Green
    # Invoice and from the first invoices that carry the company name.
    "company_ids": [],
    "accountant_name": "אלירן",
    "accountant_email": "",
    "months_back": 2,
    "anthropic_api_key": "",
    "claude_model": "claude-opus-5-5",
    "claude_effort": "low",
    "greeninvoice_id": "",
    "greeninvoice_secret": "",
    "auto_collect_hours": 2,
}


def settings_path() -> Path:
    return data_dir() / "settings.json"


def load_settings() -> dict:
    s = dict(DEFAULTS)
    p = settings_path()
    if p.exists():
        try:
            s.update(json.loads(p.read_text(encoding="utf-8")))
        except Exception:
            pass
    # Green Invoice keys may already exist from the greeninvoice skill.
    gi_file = Path.home() / ".greeninvoice.json"
    if not s.get("greeninvoice_id") and gi_file.exists():
        try:
            c = json.loads(gi_file.read_text(encoding="utf-8"))
            s["greeninvoice_id"] = c.get("id", "")
            s["greeninvoice_secret"] = c.get("secret", "")
        except Exception:
            pass
    return s


def save_settings(s: dict) -> None:
    keep = {k: s.get(k, v) for k, v in DEFAULTS.items()}
    settings_path().write_text(json.dumps(keep, ensure_ascii=False, indent=2), encoding="utf-8")


def public_settings(s: dict) -> dict:
    """Settings for the browser, with secrets masked."""
    out = dict(s)
    for k in ("anthropic_api_key", "greeninvoice_secret"):
        out[k] = "••••••••" if s.get(k) else ""
    return out
