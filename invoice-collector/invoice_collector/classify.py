"""Deciding whether a document belongs to the company.

Rules, in order:
1. A document *issued by* the company (an income invoice) is not an expense.
2. Company name (בר סנפיר בע"מ / Bar Snapir Ltd) or company ID on the
   document  ->  business (green).
3. A rule the user saved for this vendor  ->  that class.
4. Otherwise  ->  review (yellow): the user decides.

"בר סנפיר" alone (without בע"מ / Ltd) is the owner's private name, so it
does NOT count as business on its own.
"""

from __future__ import annotations

import re

_STRIP = re.compile(r"[\s\"'`׳״\-–—_.,()\[\]/\\]+")


def norm(s: str | None) -> str:
    return _STRIP.sub("", (s or "")).lower()


def digits(s: str | None) -> str:
    return "".join(ch for ch in (s or "") if ch.isdigit())


def company_name_keys(settings: dict) -> list[str]:
    keys = {norm(n) for n in settings.get("company_names", []) if norm(n)}
    # "Ltd" is also written "Limited".
    extra = {k[:-3] + "limited" for k in keys if k.endswith("ltd")}
    return sorted(keys | extra)


def mentions_company(text: str | None, settings: dict) -> bool:
    t = norm(text)
    if not t:
        return False
    if any(k in t for k in company_name_keys(settings)):
        return True
    ids = [digits(i) for i in settings.get("company_ids", []) if len(digits(i)) >= 8]
    raw_digits = re.findall(r"\d[\d\s\-]{7,12}\d", text or "")
    found = {digits(x) for x in raw_digits}
    return any(i in found for i in ids)


def is_company_id(tax_id: str | None, settings: dict) -> bool:
    d = digits(tax_id)
    return bool(d) and d in {digits(i) for i in settings.get("company_ids", [])}


def classify(ext: dict, full_text: str, settings: dict, vendor_rule: str | None) -> tuple[str, list[str]]:
    """Return (auto_class, warnings) for one extracted document."""
    warnings: list[str] = []

    if not ext.get("is_financial_document"):
        return "not_invoice", warnings

    vendor = ext.get("vendor_name") or ""
    if is_company_id(ext.get("vendor_tax_id"), settings) or (
        any(k == norm(vendor) or k in norm(vendor) for k in company_name_keys(settings))
    ):
        return "income", ["מסמך שהחברה הוציאה (הכנסה), לא הוצאה"]

    doc_type = ext.get("document_type")
    if doc_type == "transaction_invoice":
        warnings.append("חשבון עסקה: זו לא חשבונית מס, אי אפשר לקזז עליה מע\"מ")
    elif doc_type in ("quote", "order"):
        warnings.append("הצעת מחיר / הזמנה: לא מסמך הוצאה")
    elif doc_type == "credit_note":
        warnings.append("חשבונית זיכוי")

    customer_text = " ".join(
        filter(None, [ext.get("customer_name"), ext.get("customer_tax_id")])
    )
    business = (
        mentions_company(customer_text, settings)
        or is_company_id(ext.get("customer_tax_id"), settings)
        or mentions_company(full_text, settings)
    )
    if business:
        return "business", warnings

    if vendor_rule:
        return vendor_rule, warnings

    if norm("בר סנפיר") in norm(customer_text) or "barsnapir" in norm(customer_text):
        warnings.append("רשום על שמך הפרטי ולא על החברה")
    return "review", warnings


def learn_company_id(ext: dict, settings: dict) -> str | None:
    """If the customer is the company and an ID is printed, return it to save."""
    cid = digits(ext.get("customer_tax_id"))
    if len(cid) != 9:
        return None
    if not any(k in norm(ext.get("customer_name")) for k in company_name_keys(settings)):
        return None
    if cid in {digits(i) for i in settings.get("company_ids", [])}:
        return None
    return cid
