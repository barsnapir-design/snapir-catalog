"""Green Invoice (morning) API: used to read the business's own details.

Pushing expenses into Green Invoice directly is a later phase; for now the
export writes a folder that can be dragged into Green Invoice's expenses page.
"""

from __future__ import annotations

import requests

BASE = "https://api.greeninvoice.co.il/api/v1"


def token(settings: dict) -> str:
    r = requests.post(
        f"{BASE}/account/token",
        json={"id": settings["greeninvoice_id"], "secret": settings["greeninvoice_secret"]},
        timeout=30,
    )
    r.raise_for_status()
    data = r.json()
    return data.get("token") or data.get("access_token")


def business_info(settings: dict) -> dict:
    t = token(settings)
    r = requests.get(f"{BASE}/businesses/me", headers={"Authorization": f"Bearer {t}"}, timeout=30)
    r.raise_for_status()
    return r.json()
