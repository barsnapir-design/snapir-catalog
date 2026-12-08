"""Files: saving documents, thumbnails, downloading invoice links, rendering
email bodies to PDF."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from . import config

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)

MIME_BY_EXT = {
    ".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".png": "image/png", ".webp": "image/webp", ".heic": "image/heic",
}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def safe_name(s: str, limit: int = 60) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", s or "").strip(" .")
    return re.sub(r"\s+", " ", s)[:limit] or "מסמך"


def guess_mime(filename: str, given: str = "") -> str:
    ext = Path(filename).suffix.lower()
    return MIME_BY_EXT.get(ext) or given or "application/octet-stream"


def save_document(data: bytes, month: str, vendor: str, date: str, number: str, ext: str) -> Path:
    """Write the file under חשבוניות/YYYY-MM/ and return its path relative to root."""
    folder = config.docs_dir() / month
    folder.mkdir(parents=True, exist_ok=True)
    parts = [date or month, safe_name(vendor, 40)]
    if number:
        parts.append(safe_name(number, 20))
    base = " - ".join(parts)
    p = folder / f"{base}{ext}"
    i = 2
    while p.exists():
        p = folder / f"{base} ({i}){ext}"
        i += 1
    p.write_bytes(data)
    return p.relative_to(config.root_dir())


def move_document(rel: str, month: str) -> str:
    src = config.root_dir() / rel
    if not src.exists() or src.parent.name == month:
        return rel
    dst_dir = config.docs_dir() / month
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / src.name
    i = 2
    while dst.exists():
        dst = dst_dir / f"{src.stem} ({i}){src.suffix}"
        i += 1
    src.rename(dst)
    return str(dst.relative_to(config.root_dir()))


def pdf_text(data: bytes, max_pages: int = 4) -> str:
    try:
        import pymupdf

        with pymupdf.open(stream=data, filetype="pdf") as doc:
            return "\n".join(doc[i].get_text() for i in range(min(len(doc), max_pages)))
    except Exception:
        return ""


def make_thumbnail(doc_id: int, data: bytes, mime: str) -> None:
    out = config.thumbs_dir() / f"{doc_id}.png"
    try:
        import pymupdf

        if mime == "application/pdf":
            with pymupdf.open(stream=data, filetype="pdf") as doc:
                pix = doc[0].get_pixmap(matrix=pymupdf.Matrix(0.8, 0.8))
                pix.save(str(out))
        else:
            with pymupdf.open(stream=data) as doc:
                page = doc[0]
                scale = 360 / max(page.rect.width, 1)
                pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale))
                pix.save(str(out))
    except Exception:
        pass


def _playwright():
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401

        return sync_playwright
    except Exception:
        return None


def html_to_pdf(html: str) -> bytes | None:
    """Render an email body (a receipt written in the mail itself) to PDF."""
    sp = _playwright()
    if not sp:
        return None
    try:
        with sp() as p:
            browser = p.chromium.launch()
            page = browser.new_page()
            page.set_content(
                '<meta charset="utf-8"><div dir="auto" style="font-family:Arial">' + html + "</div>",
                wait_until="networkidle",
                timeout=30000,
            )
            pdf = page.pdf(format="A4", print_background=True)
            browser.close()
            return pdf
    except Exception:
        return None


def download_link(url: str) -> tuple[bytes, str, str] | None:
    """Try to get a document behind an 'invoice' link.

    Returns (data, mime, filename) or None. First a plain request (works for
    direct PDF links), then a real browser that waits for a download or
    prints the page if it shows the invoice itself.
    """
    import requests

    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=30, allow_redirects=True)
        ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
        if r.ok and (ctype == "application/pdf" or r.content[:5] == b"%PDF-"):
            return r.content, "application/pdf", _filename_from(r, "invoice.pdf")
        if r.ok and ctype.startswith("image/") and len(r.content) > 15_000:
            return r.content, ctype, _filename_from(r, "invoice" + (".png" if "png" in ctype else ".jpg"))
    except Exception:
        pass

    sp = _playwright()
    if not sp:
        return None
    try:
        with sp() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(accept_downloads=True, user_agent=UA, locale="he-IL")
            page = ctx.new_page()
            result = None
            try:
                with page.expect_download(timeout=15000) as dl:
                    try:
                        page.goto(url, timeout=30000)
                    except Exception:
                        pass
                    _click_download(page)
                d = dl.value
                path = d.path()
                data = Path(path).read_bytes() if path else b""
                if data:
                    name = d.suggested_filename or "invoice.pdf"
                    result = (data, guess_mime(name, "application/pdf"), name)
            except Exception:
                pass
            if result is None and _looks_like_invoice_page(page):
                result = (page.pdf(format="A4", print_background=True), "application/pdf", "invoice.pdf")
            browser.close()
            return result
    except Exception:
        return None


def _filename_from(r, default: str) -> str:
    cd = r.headers.get("content-disposition", "")
    m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", cd)
    return m.group(1) if m else default


def _click_download(page) -> None:
    page.wait_for_load_state("networkidle", timeout=15000)
    for label in ("הורדה", "הורד", "להורדה", "PDF", "Download", "הורדת חשבונית", "Download invoice", "Download receipt"):
        loc = page.get_by_text(label, exact=False)
        if loc.count():
            loc.first.click(timeout=5000)
            return


def _looks_like_invoice_page(page) -> bool:
    try:
        text = page.inner_text("body", timeout=5000)
    except Exception:
        return False
    if re.search(r"סיסמ|password|התחבר|login|sign in|קוד אימות", text, re.I):
        return False
    return bool(re.search(r"חשבונית|קבלה|invoice|receipt", text, re.I)) and bool(re.search(r"\d", text))


def needs_login(url: str) -> bool:
    """Best guess whether a link leads to a login page (used for the 'missing' list)."""
    sp = _playwright()
    if not sp:
        return False
    try:
        with sp() as p:
            browser = p.chromium.launch()
            page = browser.new_page(user_agent=UA)
            page.goto(url, timeout=30000)
            page.wait_for_load_state("networkidle", timeout=15000)
            text = page.inner_text("body", timeout=5000)
            browser.close()
            return bool(re.search(r"סיסמ|password|התחבר|login|sign in|קוד אימות", text, re.I))
    except Exception:
        return False
