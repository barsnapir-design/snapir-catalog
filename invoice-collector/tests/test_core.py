"""Tests that run without Gmail or Claude: a fake mailbox and a fake reader."""

import base64
import datetime as dt
import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["INVOICE_COLLECTOR_HOME"] = tempfile.mkdtemp(prefix="ic-test-")

from invoice_collector import classify, collector, config, db, exporter, gmail  # noqa: E402

SETTINGS = {"company_names": ['בר סנפיר בע"מ', "Bar Snapir Ltd"], "company_ids": ["516123456"]}


def ext(**kw):
    base = dict(
        is_financial_document=True, document_type="tax_invoice", vendor_name="פז", vendor_tax_id="520000000",
        document_number="1001", date="2026-11-03", total_amount=350.0, vat_amount=53.4, currency="ILS",
        customer_name="", customer_tax_id="", description="דלק",
    )
    base.update(kw)
    return base


# ---------------------------------------------------------------- classify

@pytest.mark.parametrize("name", ['בר סנפיר בע"מ', "בר-סנפיר בעמ", "בר סנפיר בע״מ", "BAR SNAPIR LTD.", "Bar Snapir Limited"])
def test_company_name_variants_are_business(name):
    assert classify.classify(ext(customer_name=name), "", SETTINGS, None)[0] == "business"


def test_private_name_alone_needs_review_with_warning():
    cls, warns = classify.classify(ext(customer_name="בר סנפיר"), "", SETTINGS, None)
    assert cls == "review"
    assert any("הפרטי" in w for w in warns)


def test_company_id_in_text_is_business():
    assert classify.classify(ext(), "לכבוד ח.פ. 516-123-456", SETTINGS, None)[0] == "business"


def test_vendor_rule_applies_when_no_company_name():
    assert classify.classify(ext(), "", SETTINGS, "private")[0] == "private"


def test_company_name_beats_private_rule():
    assert classify.classify(ext(customer_name='בר סנפיר בע"מ'), "", SETTINGS, "private")[0] == "business"


def test_income_document_is_marked():
    assert classify.classify(ext(vendor_name='בר סנפיר בע"מ'), "", SETTINGS, None)[0] == "income"


def test_transaction_invoice_warns():
    _, warns = classify.classify(ext(document_type="transaction_invoice", customer_name='בר סנפיר בע"מ'), "", SETTINGS, None)
    assert any("חשבון עסקה" in w for w in warns)


def test_learn_company_id():
    s = {"company_names": SETTINGS["company_names"], "company_ids": []}
    assert classify.learn_company_id(ext(customer_name='בר סנפיר בע"מ', customer_tax_id="516123456"), s) == "516123456"
    assert classify.learn_company_id(ext(customer_name="ישראל ישראלי", customer_tax_id="516123456"), s) is None


def test_since_date():
    assert gmail.since_date(2, dt.date(2026, 12, 8)) == dt.date(2026, 11, 1)
    assert gmail.since_date(3, dt.date(2026, 1, 20)) == dt.date(2025, 11, 1)


# ---------------------------------------------------------------- full run

def _pdf(text: str) -> bytes:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    return doc.tobytes()


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode()


class FakeExec:
    def __init__(self, value):
        self.value = value

    def execute(self):
        return self.value


class FakeGmail:
    """Just enough of the Gmail API for the collector."""

    def __init__(self, messages):
        self.messages_by_id = messages

    def users(self):
        return self

    def messages(self):
        return self

    def attachments(self):
        return self

    def list(self, **kw):
        return FakeExec({"messages": [{"id": i} for i in self.messages_by_id]})

    def get(self, userId, id, messageId=None, format=None, **kw):
        if messageId:  # attachment
            return FakeExec({"data": self.messages_by_id[messageId]["_att"][id]})
        return FakeExec(self.messages_by_id[id])


def _message(mid, subject, sender, pdf=None, html=None):
    parts, att = [], {}
    if html:
        parts.append({"mimeType": "text/html", "body": {"data": _b64(html.encode())}})
    if pdf:
        att["a1"] = _b64(pdf)
        parts.append({"mimeType": "application/pdf", "filename": "invoice.pdf", "body": {"attachmentId": "a1"}})
    return {
        "id": mid, "internalDate": str(int(dt.datetime(2026, 11, 5).timestamp() * 1000)), "snippet": subject,
        "payload": {"headers": [{"name": "Subject", "value": subject}, {"name": "From", "value": sender}], "parts": parts},
        "_att": att,
    }


class FakeExtractor:
    def __init__(self, *_):
        pass

    def from_file(self, data, mime, context):
        if "Netflix" in context:
            return ext(vendor_name="Netflix", vendor_tax_id="", document_number="N-1", total_amount=55.9, vat_amount=None)
        if "Promo" in context:
            return ext(is_financial_document=False)
        return ext(customer_name='בר סנפיר בע"מ', customer_tax_id="516999999")

    def from_text(self, text, context):
        return ext(is_financial_document=False)


def test_full_run(monkeypatch):
    paz = _pdf("Paz invoice")
    msgs = {
        "m1": _message("m1", "חשבונית מס מפז", "Paz <noreply@paz.co.il>", pdf=paz),
        "m2": _message("m2", "Your Netflix receipt", "Netflix <info@netflix.com>", pdf=_pdf("Netflix")),
        "m3": _message("m3", "Promo", "shop <shop@x.com>", pdf=_pdf("Sale!")),
        "m4": _message("m4", "חשבונית מס מפז (שוב)", "Paz <noreply@paz.co.il>", pdf=paz),
        # Same invoice number from the same vendor, different file: kept but flagged.
        "m5": _message("m5", "חשבונית מס מפז - העתק", "Paz <noreply@paz.co.il>", pdf=_pdf("Paz copy")),
    }
    monkeypatch.setattr(gmail, "get_service", lambda interactive=True: FakeGmail(msgs))
    monkeypatch.setattr(collector, "Extractor", FakeExtractor)
    s = config.load_settings()
    s["company_ids"] = []
    config.save_settings(s)

    res = collector.run(months_back=2, interactive=False)
    assert res["ok"], res
    assert res["added"] == 3  # m3 is not an invoice, m4 is the same file as m1

    with db.conn() as c:
        all_rows = [db.row_to_doc(r) for r in c.execute("SELECT * FROM documents ORDER BY id")]
    dups = [r for r in all_rows if r["duplicate_of"]]
    assert len(dups) == 1 and dups[0]["message_id"] == "m5"
    rows = {r["vendor"]: r for r in all_rows if not r["duplicate_of"]}
    assert rows["פז"]["final_class"] == "business"
    assert rows["Netflix"]["final_class"] == "review"
    assert (config.root_dir() / rows["פז"]["file_path"]).exists()
    assert rows["פז"]["month"] == "2026-11"
    # The company's ID was learned from the first invoice made out to it.
    assert "516999999" in config.load_settings()["company_ids"]

    # Second run: nothing new.
    assert collector.run(months_back=2, interactive=False)["added"] == 0

    # Mark Netflix private and remember; export the month.
    db.set_rule("Netflix", "", "private")
    assert db.get_rule("Netflix", "") == "private"
    summary = exporter.export_month("2026-11")
    assert summary["count"] == 1
    assert summary["total"] == 350.0
    assert Path(summary["zip"]).exists()


def test_server_guard_and_api():
    from invoice_collector.server import app

    client = app.test_client()
    assert client.post("/api/collect", json={}).status_code == 403  # no X-App header
    r = client.get("/api/state")
    assert r.status_code == 200
    assert "settings" in r.get_json()
    docs = client.get("/api/docs?month=2026-11").get_json()
    assert isinstance(docs, list)
