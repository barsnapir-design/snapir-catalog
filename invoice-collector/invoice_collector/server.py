"""Local web server for the interface. Listens on 127.0.0.1 only."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file

from . import collector, config, db, exporter, gmail

STATIC = Path(__file__).parent / "static"
app = Flask(__name__, static_folder=None)


@app.before_request
def _guard():
    # Only this computer, and only our own page: a custom header cannot be sent
    # cross-site without a CORS preflight, which this server never approves.
    if request.remote_addr not in ("127.0.0.1", "::1"):
        abort(403)
    if request.method != "GET" and request.headers.get("X-App") != "1":
        abort(403)


@app.get("/")
def index():
    return send_file(STATIC / "index.html")


@app.get("/static/<path:name>")
def static_file(name):
    p = (STATIC / name).resolve()
    if STATIC.resolve() not in p.parents or not p.exists():
        abort(404)
    return send_file(p)


def _months_with_docs() -> list[str]:
    with db.conn() as c:
        rows = c.execute(
            "SELECT DISTINCT month FROM documents WHERE COALESCE(user_class, auto_class) IN ('business','review','private') ORDER BY month DESC"
        ).fetchall()
    return [r["month"] for r in rows]


def _months() -> list[str]:
    months = _months_with_docs()
    s = config.load_settings()
    after = gmail.since_date(int(s.get("months_back", 2)))
    import datetime as dt

    cur = dt.date.today().replace(day=1)
    while cur >= after:
        m = f"{cur:%Y-%m}"
        if m not in months:
            months.append(m)
        cur = (cur - dt.timedelta(days=1)).replace(day=1)
    return sorted(set(months), reverse=True)


@app.get("/api/state")
def state():
    s = config.load_settings()
    with db.conn() as c:
        last = c.execute("SELECT * FROM runs WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
    return jsonify(
        settings=config.public_settings(s),
        gmail={"configured": gmail.is_configured(), "signed_in": gmail.is_signed_in()},
        claude_ready=bool(s.get("anthropic_api_key") or os.environ.get("ANTHROPIC_API_KEY")),
        status=collector.STATUS,
        months=_months(),
        months_with_docs=_months_with_docs(),
        last_run=dict(last) if last else None,
        root=str(config.root_dir()),
    )


@app.get("/api/status")
def status():
    return jsonify(collector.STATUS)


@app.get("/api/docs")
def docs():
    month = request.args.get("month", "")
    with db.conn() as c:
        rows = c.execute(
            "SELECT * FROM documents WHERE month=? ORDER BY doc_date DESC, id DESC", (month,)
        ).fetchall()
    return jsonify([db.row_to_doc(r) for r in rows])


@app.get("/api/missing")
def missing():
    """Vendors that sent a business document in the previous 2 months but not
    this month, and emails whose invoice sits behind a login."""
    month = request.args.get("month", "")
    y, m = map(int, month.split("-"))
    prev = []
    for _ in range(2):
        m -= 1
        if m == 0:
            y, m = y - 1, 12
        prev.append(f"{y:04d}-{m:02d}")
    with db.conn() as c:
        have = {r["vendor"] for r in c.execute(
            "SELECT DISTINCT vendor FROM documents WHERE month=?", (month,))}
        recurring = c.execute(
            f"""SELECT vendor, MAX(doc_date) AS last_date, MAX(total) AS last_total
                FROM documents WHERE month IN ({",".join("?" * len(prev))})
                AND COALESCE(user_class, auto_class)='business' GROUP BY vendor""",
            prev,
        ).fetchall()
        blocked = c.execute(
            "SELECT * FROM messages WHERE status IN ('needs_login','error') ORDER BY email_date DESC"
        ).fetchall()
    return jsonify(
        recurring=[dict(r) for r in recurring if r["vendor"] not in have],
        blocked=[dict(r) for r in blocked if (r["email_date"] or "")[:7] == month],
    )


@app.post("/api/collect")
def collect():
    data = request.get_json(silent=True) or {}
    started = collector.run_in_background(data.get("months_back"))
    return jsonify(ok=started)


@app.post("/api/docs/<int:doc_id>/class")
def set_class(doc_id: int):
    data = request.get_json() or {}
    cls = data.get("class")
    if cls not in ("business", "private", "not_invoice", None):
        abort(400)
    with db.conn() as c:
        r = c.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
        if not r:
            abort(404)
        c.execute("UPDATE documents SET user_class=? WHERE id=?", (cls, doc_id))
    if data.get("remember"):
        db.set_rule(r["vendor"], r["vendor_tax_id"], cls)
        # Apply to other undecided documents from the same vendor.
        if cls:
            with db.conn() as c:
                c.execute(
                    """UPDATE documents SET user_class=? WHERE user_class IS NULL
                       AND auto_class='review' AND (vendor=? OR (vendor_tax_id<>'' AND vendor_tax_id=?))""",
                    (cls, r["vendor"], r["vendor_tax_id"] or "-"),
                )
    return jsonify(ok=True)


@app.post("/api/docs/<int:doc_id>/edit")
def edit_doc(doc_id: int):
    data = request.get_json() or {}
    fields = {k: data[k] for k in ("vendor", "doc_date", "total", "vat", "doc_number") if k in data}
    if not fields:
        return jsonify(ok=True)
    with db.conn() as c:
        if "doc_date" in fields and len(str(fields["doc_date"])) >= 7:
            fields["month"] = str(fields["doc_date"])[:7]
            r = c.execute("SELECT file_path FROM documents WHERE id=?", (doc_id,)).fetchone()
            if r:
                from . import files

                fields["file_path"] = files.move_document(r["file_path"], fields["month"])
        sets = ", ".join(f"{k}=?" for k in fields)
        c.execute(f"UPDATE documents SET {sets} WHERE id=?", (*fields.values(), doc_id))
    return jsonify(ok=True)


@app.get("/file/<int:doc_id>")
def file(doc_id: int):
    p, mime = _doc_path(doc_id)
    return send_file(p, mimetype=mime)


def _doc_path(doc_id: int):
    with db.conn() as c:
        r = c.execute("SELECT file_path, mime FROM documents WHERE id=?", (doc_id,)).fetchone()
    if not r:
        abort(404)
    p = config.root_dir() / r["file_path"]
    if not p.exists():
        abort(404)
    return p, r["mime"]


@app.get("/api/docs/<int:doc_id>/pages")
def page_count(doc_id: int):
    import pymupdf

    p, _ = _doc_path(doc_id)
    try:
        with pymupdf.open(p) as d:
            return jsonify(pages=min(len(d), 10))
    except Exception:
        return jsonify(pages=0)


@app.get("/page/<int:doc_id>/<int:n>")
def page_image(doc_id: int, n: int):
    """A page rendered as an image, so the viewer works in every browser."""
    import io

    import pymupdf

    p, _ = _doc_path(doc_id)
    with pymupdf.open(p) as d:
        if n >= len(d):
            abort(404)
        page = d[n]
        scale = 1600 / max(page.rect.width, 1)
        png = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale)).tobytes("png")
    return send_file(io.BytesIO(png), mimetype="image/png", max_age=3600)


@app.get("/thumb/<int:doc_id>")
def thumb(doc_id: int):
    p = config.thumbs_dir() / f"{doc_id}.png"
    if not p.exists():
        abort(404)
    return send_file(p, mimetype="image/png", max_age=3600)


@app.post("/api/settings")
def save_settings():
    data = request.get_json() or {}
    s = config.load_settings()
    for k in config.DEFAULTS:
        if k not in data:
            continue
        v = data[k]
        if k in ("anthropic_api_key", "greeninvoice_secret") and (not v or "•" in v):
            continue  # unchanged
        if k in ("company_names", "company_ids") and isinstance(v, str):
            v = [x.strip() for x in v.replace("\n", ",").split(",") if x.strip()]
        if k in ("months_back", "auto_collect_hours"):
            v = int(v)
        s[k] = v
    config.save_settings(s)
    return jsonify(ok=True, settings=config.public_settings(s))


_connect_state = {"running": False, "error": ""}


@app.post("/api/gmail/connect")
def gmail_connect():
    if _connect_state["running"]:
        return jsonify(ok=True)

    def go():
        _connect_state.update(running=True, error="")
        try:
            gmail.get_service(interactive=True)
        except Exception as e:
            _connect_state["error"] = str(e)
        finally:
            _connect_state["running"] = False

    threading.Thread(target=go, daemon=True).start()
    return jsonify(ok=True)


@app.get("/api/gmail/connect")
def gmail_connect_status():
    return jsonify(_connect_state | {"signed_in": gmail.is_signed_in()})


@app.post("/api/gmail/credentials")
def gmail_credentials():
    f = request.files.get("file")
    if not f:
        abort(400)
    gmail.credentials_path().write_bytes(f.read())
    return jsonify(ok=True)


@app.get("/api/accountant/suggest")
def accountant_suggest():
    s = config.load_settings()
    try:
        svc = gmail.get_service(interactive=False)
        return jsonify(ok=True, items=gmail.find_accountant(svc, s.get("accountant_name") or "אלירן"))
    except Exception as e:
        return jsonify(ok=False, error=str(e), items=[])


@app.post("/api/export")
def export():
    month = (request.get_json() or {}).get("month", "")
    summary = exporter.export_month(month)
    s = config.load_settings()
    return jsonify(summary=summary, mail=exporter.accountant_mail(month, summary) | {"to": s.get("accountant_email", "")})


@app.post("/api/send")
def send():
    data = request.get_json() or {}
    if not data.get("confirmed"):
        abort(400)
    month, to = data.get("month", ""), (data.get("to") or "").strip()
    if "@" not in to:
        return jsonify(ok=False, error="כתובת מייל לא תקינה")
    zip_path = config.exports_dir() / f"חשבוניות {month}.zip"
    if not zip_path.exists():
        exporter.export_month(month)
    payload = zip_path.read_bytes()
    if len(payload) > 24 * 1_048_576:
        return jsonify(ok=False, error="הקובץ גדול מ-24MB, ג'ימייל לא ישלח אותו. שלח את התיקייה דרך דרייב.")
    try:
        svc = gmail.get_service(interactive=False)
        gmail.send_with_attachment(svc, to, data.get("subject", ""), data.get("body", ""), zip_path.name, payload)
    except Exception as e:
        return jsonify(ok=False, error=str(e))
    s = config.load_settings()
    if not s.get("accountant_email"):
        s["accountant_email"] = to
        config.save_settings(s)
    return jsonify(ok=True)


@app.post("/api/open")
def open_folder():
    which = (request.get_json() or {}).get("which", "root")
    month = (request.get_json() or {}).get("month", "")
    target = {
        "root": config.root_dir(),
        "docs": config.docs_dir() / month if month else config.docs_dir(),
        "export": config.exports_dir() / month if month else config.exports_dir(),
    }.get(which, config.root_dir())
    target.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(str(target))  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(target)])
    else:
        subprocess.Popen(["xdg-open", str(target)])
    return jsonify(ok=True)


@app.post("/api/greeninvoice/test")
def gi_test():
    from . import greeninvoice

    try:
        info = greeninvoice.business_info(config.load_settings())
        return jsonify(ok=True, name=info.get("name"), taxId=info.get("taxId"))
    except Exception as e:
        return jsonify(ok=False, error=str(e))


def serve(port: int = config.PORT) -> None:
    db.init()
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
