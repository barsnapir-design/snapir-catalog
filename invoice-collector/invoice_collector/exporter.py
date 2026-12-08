"""Export a month's business documents: a folder, an Excel summary and a ZIP."""

from __future__ import annotations

import io
import shutil
import zipfile
from pathlib import Path

from . import config, db

TYPE_HE = {
    "tax_invoice": "חשבונית מס",
    "tax_invoice_receipt": "חשבונית מס קבלה",
    "receipt": "קבלה",
    "transaction_invoice": "חשבון עסקה",
    "credit_note": "חשבונית זיכוי",
    "quote": "הצעת מחיר",
    "order": "הזמנה",
    "other": "אחר",
}


def business_docs(month: str) -> list[dict]:
    with db.conn() as c:
        rows = c.execute(
            """SELECT * FROM documents WHERE month=? AND duplicate_of IS NULL
               AND COALESCE(user_class, auto_class)='business' ORDER BY doc_date, vendor""",
            (month,),
        ).fetchall()
    return [db.row_to_doc(r) for r in rows]


def _excel(docs: list[dict]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = "הוצאות"
    ws.sheet_view.rightToLeft = True
    headers = ["תאריך", "ספק", "ע.מ. ספק", "סוג מסמך", "מספר", "תיאור", "סכום כולל", "מע\"מ", "מטבע", "קובץ"]
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for d in docs:
        ws.append([
            d["doc_date"], d["vendor"], d["vendor_tax_id"], TYPE_HE.get(d["doc_type"], d["doc_type"]),
            d["doc_number"], d["description"], d["total"], d["vat"], d["currency"], Path(d["file_path"]).name,
        ])
    n = len(docs) + 1
    ws.append([])
    ws.append(["", "", "", "", "", "סה\"כ ש\"ח", f"=SUMIFS(G2:G{n},I2:I{n},\"ILS\")", f"=SUMIFS(H2:H{n},I2:I{n},\"ILS\")"])
    for col, w in zip("ABCDEFGHIJ", (12, 28, 12, 16, 14, 34, 12, 10, 8, 50)):
        ws.column_dimensions[col].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_month(month: str) -> dict:
    """Write ייצוא/YYYY-MM/ (documents + summary) and a ZIP next to it."""
    docs = business_docs(month)
    out = config.exports_dir() / month
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    root = config.root_dir()
    for d in docs:
        src = root / d["file_path"]
        if src.exists():
            shutil.copy2(src, out / src.name)
    xlsx_name = f"סיכום הוצאות {month}.xlsx"
    (out / xlsx_name).write_bytes(_excel(docs))

    zip_path = config.exports_dir() / f"חשבוניות {month}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(out.iterdir()):
            z.write(f, f.name)

    ils = [d for d in docs if (d["currency"] or "ILS") == "ILS"]
    return {
        "month": month,
        "count": len(docs),
        "total": round(sum(d["total"] or 0 for d in ils), 2),
        "vat": round(sum(d["vat"] or 0 for d in ils), 2),
        "folder": str(out),
        "zip": str(zip_path),
        "zip_size_mb": round(zip_path.stat().st_size / 1_048_576, 1),
    }


def accountant_mail(month: str, summary: dict) -> dict:
    y, m = month.split("-")
    return {
        "subject": f"חשבוניות הוצאה - בר סנפיר בע\"מ - {m}/{y}",
        "body": (
            "היי,\n\n"
            f"מצורפות חשבוניות ההוצאה של בר סנפיר בע\"מ לחודש {m}/{y}.\n"
            f"{summary['count']} מסמכים, סה\"כ {summary['total']:,.2f} ש\"ח "
            f"(מע\"מ {summary['vat']:,.2f} ש\"ח).\n"
            "בקובץ ה-ZIP יש גם קובץ אקסל מסכם.\n\n"
            "תודה,\nבר"
        ),
    }
