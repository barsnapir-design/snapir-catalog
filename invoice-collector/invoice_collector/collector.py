"""One collection run: search Gmail, get every document, read it, file it."""

from __future__ import annotations

import datetime as dt
import json
import threading
import traceback
from pathlib import Path

from . import classify, config, db, files, gmail
from .extract import Extractor

# Progress of the current run, read by the web UI.
STATUS: dict = {"running": False, "stage": "", "done": 0, "total": 0, "added": 0, "errors": 0, "log": []}
_run_lock = threading.Lock()


def _log(msg: str) -> None:
    STATUS["log"] = (STATUS["log"] + [f"{dt.datetime.now():%H:%M:%S} {msg}"])[-200:]


def _month_of(date_str: str, fallback: dt.datetime) -> str:
    try:
        d = dt.date.fromisoformat((date_str or "")[:10])
        if 2000 < d.year < 2100:
            return f"{d:%Y-%m}"
    except ValueError:
        pass
    return f"{fallback:%Y-%m}"


def seed_company_id_from_greeninvoice(settings: dict) -> None:
    """Green Invoice knows the business's own ח.פ.: use it to recognise invoices."""
    if not (settings.get("greeninvoice_id") and settings.get("greeninvoice_secret")):
        return
    from . import greeninvoice

    try:
        info = greeninvoice.business_info(settings)
    except Exception as e:  # not fatal: name matching still works
        _log(f"חשבונית ירוקה: לא הצלחתי להתחבר ({e})")
        return
    tax_id = classify.digits(info.get("taxId"))
    if tax_id and tax_id not in settings["company_ids"]:
        settings["company_ids"].append(tax_id)
        _log(f"ח.פ. החברה מחשבונית ירוקה: {tax_id}")
    name = info.get("name")
    if name and classify.norm(name) not in {classify.norm(n) for n in settings["company_names"]}:
        settings["company_names"].append(name)
    config.save_settings(settings)


def _store(mail: gmail.Mail, source: str, data: bytes, mime: str, filename: str,
           extractor: Extractor, settings: dict) -> bool:
    """Read one document and add it to the database. Returns True if added."""
    h = files.sha256(data)
    with db.conn() as c:
        if c.execute("SELECT 1 FROM documents WHERE file_hash=?", (h,)).fetchone():
            return False

    context = f"From: {mail.sender} | Subject: {mail.subject} | Date: {mail.date:%Y-%m-%d}"
    ext = extractor.from_file(data, mime, context)
    full_text = files.pdf_text(data) if mime == "application/pdf" else ""

    learned = classify.learn_company_id(ext, settings)
    if learned:
        settings["company_ids"].append(learned)
        config.save_settings(settings)
        _log(f"זיהיתי את ח.פ. החברה: {learned}")

    rule = db.get_rule(ext.get("vendor_name"), ext.get("vendor_tax_id"))
    auto_class, warnings = classify.classify(ext, full_text, settings, rule)
    if auto_class == "not_invoice":
        return False

    month = _month_of(ext.get("date"), mail.date)
    suffix = Path(filename).suffix.lower() or (".pdf" if mime == "application/pdf" else ".jpg")
    rel = files.save_document(
        data, month, ext.get("vendor_name") or mail.sender_name,
        (ext.get("date") or "")[:10], ext.get("document_number") or "", suffix,
    )

    with db.conn() as c:
        dup = None
        if ext.get("document_number") and ext.get("vendor_name"):
            r = c.execute(
                "SELECT id FROM documents WHERE doc_number=? AND (vendor_tax_id=? OR vendor=?) LIMIT 1",
                (ext["document_number"], ext.get("vendor_tax_id") or "-", ext["vendor_name"]),
            ).fetchone()
            if r:
                dup = r["id"]
                warnings.append("כנראה כפילות של מסמך שכבר קיים")
        cur = c.execute(
            """INSERT INTO documents (message_id, source, sender, subject, email_date, file_path,
               file_hash, mime, month, vendor, vendor_tax_id, doc_type, doc_number, doc_date,
               total, vat, currency, customer_name, customer_tax_id, description, auto_class,
               duplicate_of, warnings)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                mail.id, source, mail.sender, mail.subject, mail.date.isoformat(), str(rel), h, mime,
                month, ext.get("vendor_name") or mail.sender_name, ext.get("vendor_tax_id"),
                ext.get("document_type"), ext.get("document_number"), (ext.get("date") or "")[:10],
                ext.get("total_amount"), ext.get("vat_amount"), ext.get("currency") or "ILS",
                ext.get("customer_name"), ext.get("customer_tax_id"), ext.get("description"),
                auto_class, dup, json.dumps(warnings, ensure_ascii=False),
            ),
        )
        doc_id = cur.lastrowid
    files.make_thumbnail(doc_id, data, mime)
    _log(f"נוסף: {ext.get('vendor_name') or mail.sender_name} ({auto_class})")
    return True


def _process_message(mail: gmail.Mail, extractor: Extractor, settings: dict) -> tuple[str, str, str]:
    """Returns (status, note, link)."""
    added = 0
    atts = mail.attachments()
    for fn, mime, data in atts:
        mime = files.guess_mime(fn, mime)
        if _store(mail, "attachment", data, mime, fn, extractor, settings):
            added += 1
    if atts:
        return "done", f"{added} מסמכים", ""

    links = mail.invoice_links()
    for url in links:
        got = files.download_link(url)
        if got:
            data, mime, fn = got
            _store(mail, "link", data, mime, fn, extractor, settings)
            return "done", "הורד מקישור", url

    # No attachment and no downloadable link: maybe the receipt is the email itself.
    text = mail.text_body()
    if not text:
        return "no_document", "", ""
    ext = extractor.from_text(text, f"From: {mail.sender} | Subject: {mail.subject}")
    if ext.get("is_financial_document") and ext.get("total_amount") is not None:
        pdf = files.html_to_pdf(mail.html_body())
        if pdf:
            _store(mail, "email_body", pdf, "application/pdf", "receipt.pdf", extractor, settings)
            return "done", "קבלה בגוף המייל", ""
        return "error", "קבלה בגוף המייל, אבל לא הצלחתי לשמור אותה כ-PDF", ""
    if links:
        login = any(files.needs_login(u) for u in links[:1])
        return ("needs_login" if login else "no_document"), "קישור לחשבונית שדורש התחברות" if login else "", links[0]
    return "no_document", "", ""


def run(months_back: int | None = None, interactive: bool = True) -> dict:
    if not _run_lock.acquire(blocking=False):
        return {"ok": False, "error": "איסוף כבר רץ"}
    STATUS.update(running=True, stage="מתחבר לג'ימייל", done=0, total=0, added=0, errors=0, log=[])
    run_id = None
    try:
        db.init()
        settings = config.load_settings()
        months_back = months_back or int(settings.get("months_back", 2))
        with db.conn() as c:
            run_id = c.execute("INSERT INTO runs DEFAULT VALUES").lastrowid
        seed_company_id_from_greeninvoice(settings)
        service = gmail.get_service(interactive=interactive)
        extractor = Extractor(settings)

        after = gmail.since_date(months_back)
        STATUS["stage"] = f"מחפש מיילים מאז {after:%d/%m/%Y}"
        ids = gmail.list_message_ids(service, gmail.build_query(after))
        with db.conn() as c:
            done = {r["message_id"] for r in c.execute(
                "SELECT message_id FROM messages WHERE status IN ('done','no_document')")}
        todo = [i for i in ids if i not in done]
        STATUS.update(total=len(todo), stage=f"נמצאו {len(ids)} מיילים, {len(todo)} חדשים")
        _log(STATUS["stage"])

        before = _count_docs()
        for mid in todo:
            try:
                mail = gmail.Mail(service, mid)
                STATUS["stage"] = f"קורא: {mail.subject[:60]}"
                status, note, link = _process_message(mail, extractor, settings)
                with db.conn() as c:
                    c.execute(
                        "INSERT OR REPLACE INTO messages (message_id,status,sender,subject,email_date,note,link) VALUES (?,?,?,?,?,?,?)",
                        (mid, status, mail.sender, mail.subject, mail.date.isoformat(), note, link),
                    )
            except Exception as e:
                STATUS["errors"] += 1
                _log(f"שגיאה במייל {mid}: {e}")
                traceback.print_exc()
            STATUS["done"] += 1
            STATUS["added"] = _count_docs() - before

        STATUS["stage"] = f"הסתיים: נוספו {STATUS['added']} מסמכים"
        _log(STATUS["stage"])
        return {"ok": True, "added": STATUS["added"], "errors": STATUS["errors"]}
    except Exception as e:
        STATUS["stage"] = f"שגיאה: {e}"
        _log(STATUS["stage"])
        traceback.print_exc()
        return {"ok": False, "error": str(e)}
    finally:
        if run_id:
            with db.conn() as c:
                c.execute(
                    "UPDATE runs SET finished_at=CURRENT_TIMESTAMP, found=?, added=?, errors=?, log=? WHERE id=?",
                    (STATUS["total"], STATUS["added"], STATUS["errors"], "\n".join(STATUS["log"]), run_id),
                )
        STATUS["running"] = False
        _run_lock.release()


def _count_docs() -> int:
    with db.conn() as c:
        return c.execute("SELECT COUNT(*) FROM documents").fetchone()[0]


def run_in_background(months_back: int | None = None) -> bool:
    if STATUS["running"]:
        return False
    threading.Thread(target=run, kwargs={"months_back": months_back}, daemon=True).start()
    return True
