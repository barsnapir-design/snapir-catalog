"""Gmail access: sign-in, search, attachments, links, sending to the accountant.

Sign-in uses the user's own Google Cloud OAuth client (credentials.json,
see README). The token is stored in .data/gmail_token.json on this computer
only. Scopes: read mail, and send (used only when the user presses "send
to accountant" and confirms).
"""

from __future__ import annotations

import base64
import datetime as dt
import html
import re
from email.message import EmailMessage
from email.utils import getaddresses, parseaddr
from pathlib import Path

from . import config

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
]

KEYWORDS = [
    "חשבונית", "קבלה", "חשבון עסקה", "חשבונית מס", "חשבון חודשי",
    "invoice", "receipt", "billing", "tax invoice", "payment confirmation",
]

DOC_EXTENSIONS = (".pdf", ".jpg", ".jpeg", ".png", ".webp")

LINK_WORDS = re.compile(
    r"חשבונית|קבלה|להורדה|הורד|לצפייה|צפייה|צפה|invoice|receipt|download|view|pdf",
    re.I,
)


def credentials_path() -> Path:
    return config.data_dir() / "credentials.json"


def token_path() -> Path:
    return config.data_dir() / "gmail_token.json"


def is_configured() -> bool:
    return credentials_path().exists()


def is_signed_in() -> bool:
    return token_path().exists()


def get_service(interactive: bool = True):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    creds = None
    if token_path().exists():
        creds = Credentials.from_authorized_user_file(str(token_path()), SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not interactive:
                raise RuntimeError("צריך להתחבר לג'ימייל: פתח את האפליקציה ולחץ 'התחבר לג'ימייל'")
            if not credentials_path().exists():
                raise RuntimeError("חסר קובץ credentials.json (ראה הוראות התקנה)")
            flow = InstalledAppFlow.from_client_secrets_file(str(credentials_path()), SCOPES)
            creds = flow.run_local_server(port=0, open_browser=True)
        token_path().write_text(creds.to_json(), encoding="utf-8")
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def since_date(months_back: int, today: dt.date | None = None) -> dt.date:
    """First day of the month `months_back - 1` months before this one.

    months_back=2 on 2026-12-08 -> 2026-11-01 (this month and last month).
    """
    today = today or dt.date.today()
    y, m = today.year, today.month - (months_back - 1)
    while m <= 0:
        m += 12
        y -= 1
    return dt.date(y, m, 1)


def build_query(after: dt.date) -> str:
    words = " OR ".join(f'"{w}"' if " " in w else w for w in KEYWORDS)
    return (
        f"after:{after:%Y/%m/%d} "
        f"({words} OR filename:pdf) "
        "-in:chats -in:spam -in:trash -from:me"
    )


def list_message_ids(service, query: str, limit: int = 2000) -> list[str]:
    ids: list[str] = []
    page = None
    while True:
        res = service.users().messages().list(
            userId="me", q=query, maxResults=500, pageToken=page
        ).execute()
        ids += [m["id"] for m in res.get("messages", [])]
        page = res.get("nextPageToken")
        if not page or len(ids) >= limit:
            return ids[:limit]


def _header(msg: dict, name: str) -> str:
    for h in msg.get("payload", {}).get("headers", []):
        if h["name"].lower() == name.lower():
            return h["value"]
    return ""


def _walk(part: dict):
    yield part
    for p in part.get("parts", []) or []:
        yield from _walk(p)


def _b64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


class Mail:
    """One email, with what we need from it."""

    def __init__(self, service, message_id: str):
        self.service = service
        self.id = message_id
        self.msg = service.users().messages().get(userId="me", id=message_id, format="full").execute()
        self.subject = _header(self.msg, "Subject")
        self.sender = _header(self.msg, "From")
        ts = int(self.msg.get("internalDate", "0")) / 1000
        self.date = dt.datetime.fromtimestamp(ts) if ts else dt.datetime.now()
        self.snippet = html.unescape(self.msg.get("snippet", ""))

    @property
    def sender_name(self) -> str:
        name, addr = parseaddr(self.sender)
        return name or addr

    def attachments(self) -> list[tuple[str, str, bytes]]:
        """[(filename, mime, bytes)] for documents attached to the email."""
        out = []
        for p in _walk(self.msg.get("payload", {})):
            fn = p.get("filename") or ""
            body = p.get("body", {})
            if not fn or not fn.lower().endswith(DOC_EXTENSIONS):
                continue
            if body.get("attachmentId"):
                data = self.service.users().messages().attachments().get(
                    userId="me", messageId=self.id, id=body["attachmentId"]
                ).execute()["data"]
                raw = _b64(data)
            elif body.get("data"):
                raw = _b64(body["data"])
            else:
                continue
            # Skip tiny images (logos, signatures).
            if not fn.lower().endswith(".pdf") and len(raw) < 15_000:
                continue
            out.append((fn, p.get("mimeType", ""), raw))
        return out

    def html_body(self) -> str:
        for p in _walk(self.msg.get("payload", {})):
            if p.get("mimeType") == "text/html" and p.get("body", {}).get("data"):
                return _b64(p["body"]["data"]).decode("utf-8", "replace")
        for p in _walk(self.msg.get("payload", {})):
            if p.get("mimeType") == "text/plain" and p.get("body", {}).get("data"):
                text = _b64(p["body"]["data"]).decode("utf-8", "replace")
                return "<pre>" + html.escape(text) + "</pre>"
        return ""

    def text_body(self) -> str:
        h = self.html_body()
        h = re.sub(r"(?is)<(script|style).*?</\1>", " ", h)
        h = re.sub(r"(?s)<br\s*/?>|</p>|</tr>|</div>", "\n", h)
        t = html.unescape(re.sub(r"(?s)<[^>]+>", " ", h))
        return re.sub(r"[ \t\r\f\v]+", " ", re.sub(r"\n\s*\n+", "\n", t)).strip()

    def invoice_links(self) -> list[str]:
        """Links whose text or URL looks like 'download / view invoice'."""
        h = self.html_body()
        links = []
        for m in re.finditer(r'(?is)<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', h):
            url, text = html.unescape(m.group(1)), re.sub(r"<[^>]+>", " ", m.group(2))
            if not url.lower().startswith("http"):
                continue
            if re.search(r"unsubscribe|הסר|facebook|instagram|twitter|linkedin|whatsapp|privacy|mailto", url + text, re.I):
                continue
            if LINK_WORDS.search(text) or url.lower().split("?")[0].endswith(".pdf"):
                links.append(url)
        seen, out = set(), []
        for u in links:
            if u not in seen:
                seen.add(u)
                out.append(u)
        return out[:3]


def find_accountant(service, name: str) -> list[dict]:
    """Addresses the user sent mail to whose name matches (e.g. 'אלירן')."""
    res = service.users().messages().list(userId="me", q=f"in:sent {name}", maxResults=50).execute()
    counts: dict[str, dict] = {}
    names = {name.lower(), "eliran"} if name == "אלירן" else {name.lower()}
    for m in res.get("messages", []):
        msg = service.users().messages().get(
            userId="me", id=m["id"], format="metadata", metadataHeaders=["To", "Cc"]
        ).execute()
        hdrs = " , ".join(_header(msg, h) for h in ("To", "Cc"))
        for disp, addr in getaddresses([hdrs]):
            if not addr:
                continue
            hay = (disp + " " + addr).lower()
            if any(n in hay for n in names):
                e = counts.setdefault(addr.lower(), {"email": addr.lower(), "name": disp, "count": 0})
                e["count"] += 1
    return sorted(counts.values(), key=lambda e: -e["count"])


def send_with_attachment(service, to: str, subject: str, body: str, filename: str, data: bytes) -> str:
    msg = EmailMessage()
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    msg.add_attachment(data, maintype="application", subtype="zip", filename=filename)
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    res = service.users().messages().send(userId="me", body={"raw": raw}).execute()
    return res.get("id", "")
