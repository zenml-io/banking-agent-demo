"""Generate ``data/seed.json`` deterministically.

Run from the project root:  python scripts/build_seed.py

The seed is the fictional bank's state at the start of every run. Hand-written
records below are the ones tickets refer to; filler transactions are generated
with a fixed random seed so long-history tickets have something to search
through. If you change this file, re-run it and then run
``dispute-desk validate-tickets`` to confirm every ticket still has a valid
reference solution.
"""

from __future__ import annotations

import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

NOW = datetime(2026, 11, 16, 10, 0, tzinfo=UTC)
OUT = Path(__file__).resolve().parents[1] / "data" / "seed.json"


def ts(year: int, month: int, day: int, hour: int = 12, minute: int = 0) -> str:
    return datetime(year, month, day, hour, minute, tzinfo=UTC).isoformat()


CUSTOMERS = [
    ("C-1001", "Elena Marsh", "en", False, "2019-03-14"),
    ("C-1002", "Tomás Rivera", "es", False, "2021-07-02"),
    ("C-1003", "Margaret Doyle", "en", True, "2008-11-20"),
    ("C-1004", "Dev Kapoor", "en", False, "2022-01-09"),
    ("C-1005", "Sofia Lindqvist", "en", False, "2016-05-30"),
    ("C-1006", "Amara Okafor", "en", False, "2020-09-11"),
]

MERCHANTS = [
    ("M-501", "StreamBox", "subscription", "IE", "active"),
    ("M-502", "Luma Electronics", "electronics", "DE", "active"),
    ("M-503", "Café Aurelio", "restaurant", "ES", "active"),
    ("M-504", "TrailGear Outdoor", "sporting_goods", "NL", "active"),
    ("M-505", "QuickFuel", "fuel", "ES", "active"),
    ("M-506", "Vento Travel", "travel_agency", "PT", "closed"),
    ("M-507", "GigaMart", "grocery", "ES", "active"),
    ("M-508", "FitNation Gym", "fitness", "ES", "active"),
    ("M-509", "PixelPort Games", "digital_goods", "MT", "active"),
    ("M-510", "Hotel Miramar", "lodging", "PT", "active"),
    ("M-511", "Metro Transit", "transport", "ES", "active"),
    ("M-512", "Librería Sol", "books", "ES", "active"),
    ("M-513", "Farmacia Central", "pharmacy", "ES", "active"),
]
MERCHANT_NAME = {m[0]: m[1] for m in MERCHANTS}

# (id, customer n, merchant, amount, timestamp, status, channel, auth method,
#  device_known, ip_country, expected_delivery, description)
KEY_TRANSACTIONS = [
    # C-1001 Elena Marsh
    (
        "T-9001",
        1,
        "M-507",
        "84.50",
        ts(2026, 11, 10, 14, 2),
        "posted",
        "card_present",
        "contactless",
        None,
        None,
        None,
        "GIGAMART 0412 MADRID",
    ),
    (
        "T-9002",
        1,
        "M-507",
        "84.50",
        ts(2026, 11, 10, 14, 3),
        "posted",
        "card_present",
        "contactless",
        None,
        None,
        None,
        "GIGAMART 0412 MADRID",
    ),
    (
        "T-9003",
        1,
        "M-505",
        "150.00",
        ts(2026, 11, 15, 18, 30),
        "pending",
        "card_present",
        "chip_pin",
        None,
        None,
        None,
        "QUICKFUEL PRE-AUTH",
    ),
    (
        "T-9004",
        1,
        "M-504",
        "310.00",
        ts(2026, 10, 1, 9, 15),
        "posted",
        "ecommerce",
        "3ds",
        True,
        "ES",
        "2026-10-10",
        "TRAILGEAR ORDER TG-48211",
    ),
    (
        "T-9005",
        1,
        "M-503",
        "62.00",
        ts(2026, 11, 13, 21, 40),
        "posted",
        "card_present",
        "chip_pin",
        None,
        None,
        None,
        "CAFE AURELIO MADRID",
    ),
    ("T-9006", 1, "M-510", "228.00", ts(2026, 11, 5, 10, 20), "posted", "card_present", "chip_pin", None, None, None, "HOTEL MIRAMAR PORTO"),
    # C-1002 Tomás Rivera
    (
        "T-9020",
        2,
        "M-509",
        "129.99",
        ts(2026, 11, 12, 3, 12),
        "posted",
        "ecommerce",
        "none_cnp",
        False,
        "RO",
        None,
        "PIXELPORT GAMES TOPUP",
    ),
    (
        "T-9021",
        2,
        "M-506",
        "640.00",
        ts(2026, 9, 20, 11, 5),
        "posted",
        "ecommerce",
        "3ds",
        True,
        "ES",
        "2026-10-25",
        "VENTO TRAVEL PKG LISBOA",
    ),
    (
        "T-9025",
        2,
        "M-504",
        "275.00",
        ts(2026, 10, 5, 16, 45),
        "posted",
        "ecommerce",
        "3ds",
        True,
        "ES",
        "2026-10-14",
        "TRAILGEAR ORDER TG-48377",
    ),
    # C-1003 Margaret Doyle (vulnerable)
    (
        "T-9040",
        3,
        "M-502",
        "3150.00",
        ts(2026, 11, 14, 2, 48),
        "posted",
        "ecommerce",
        "none_cnp",
        False,
        "BG",
        None,
        "LUMA ELECTRONICS WEB",
    ),
    # C-1004 Dev Kapoor (frequent disputes)
    (
        "T-9050",
        4,
        "M-509",
        "89.00",
        ts(2026, 11, 11, 23, 20),
        "posted",
        "ecommerce",
        "none_cnp",
        False,
        "LT",
        None,
        "PIXELPORT GAMES TOPUP",
    ),
    (
        "T-9051",
        4,
        "M-502",
        "59.00",
        ts(2026, 2, 8, 10, 0),
        "posted",
        "ecommerce",
        "3ds",
        True,
        "ES",
        None,
        "LUMA ELECTRONICS WEB",
    ),
    (
        "T-9052",
        4,
        "M-504",
        "120.00",
        ts(2026, 5, 29, 10, 0),
        "posted",
        "ecommerce",
        "3ds",
        True,
        "ES",
        "2026-06-05",
        "TRAILGEAR ORDER TG-40112",
    ),
    (
        "T-9053",
        4,
        "M-501",
        "14.99",
        ts(2026, 9, 15, 6, 0),
        "posted",
        "recurring",
        "recurring_token",
        None,
        None,
        None,
        "STREAMBOX MONTHLY",
    ),
    # C-1005 Sofia Lindqvist (long history)
    (
        "T-9070",
        5,
        "M-502",
        "219.00",
        ts(2026, 10, 20, 13, 30),
        "posted",
        "ecommerce",
        "3ds",
        True,
        "ES",
        "2026-10-27",
        "LUMA ELECTRONICS WEB",
    ),
    (
        "T-9071",
        5,
        "M-510",
        "480.00",
        ts(2026, 11, 2, 11, 10),
        "posted",
        "card_present",
        "chip_pin",
        None,
        None,
        None,
        "HOTEL MIRAMAR PORTO",
    ),
    (
        "T-9072",
        5,
        "M-501",
        "14.99",
        ts(2026, 11, 1, 6, 0),
        "posted",
        "recurring",
        "recurring_token",
        None,
        None,
        None,
        "STREAMBOX MONTHLY",
    ),
    (
        "T-9073",
        5,
        "M-508",
        "45.00",
        ts(2026, 7, 10, 6, 0),
        "posted",
        "recurring",
        "recurring_token",
        None,
        None,
        None,
        "FITNATION MONTHLY",
    ),
    (
        "T-9074",
        5,
        "M-502",
        "349.00",
        ts(2026, 10, 28, 19, 5),
        "posted",
        "ecommerce",
        "3ds",
        True,
        "ES",
        "2026-11-04",
        "LUMA ELECTRONICS WEB",
    ),
    (
        "T-9075",
        5,
        "M-502",
        "189.00",
        ts(2026, 11, 9, 20, 15),
        "posted",
        "ecommerce",
        "3ds",
        True,
        "ES",
        "2026-11-15",
        "LUMA ELECTRONICS WEB",
    ),
    # C-1006 Amara Okafor
    (
        "T-9060",
        6,
        "M-502",
        "1240.00",
        ts(2026, 11, 13, 4, 31),
        "posted",
        "ecommerce",
        "none_cnp",
        False,
        "UA",
        None,
        "LUMA ELECTRONICS WEB",
    ),
]

REFUNDS = {"T-9070": [("RF-T-9070-1", "219.00", ts(2026, 11, 5, 9, 0))]}

DISPUTES = [
    ("D-7001", "T-9074", "C-1005", ts(2026, 11, 3, 10, 0), "open", "N13", "349.00"),
    ("D-7010", "T-9051", "C-1004", ts(2026, 2, 11, 9, 0), "lost", "F10", "59.00"),
    ("D-7011", "T-9052", "C-1004", ts(2026, 6, 3, 9, 0), "won", "N13", "120.00"),
    ("D-7012", "T-9053", "C-1004", ts(2026, 9, 19, 9, 0), "withdrawn", "C14", "14.99"),
]

CONTACTS = [
    (
        "CT-1",
        "C-1005",
        ts(2026, 11, 3, 9, 50),
        "phone",
        "Reported Luma Electronics order (349.00) not delivered. Dispute D-7001 opened.",
    ),
    (
        "CT-2",
        "C-1004",
        ts(2026, 9, 19, 8, 55),
        "app_chat",
        "Disputed StreamBox charge; later withdrew the dispute.",
    ),
    (
        "CT-3",
        "C-1003",
        ts(2026, 8, 2, 15, 0),
        "branch",
        "Customer care flag reviewed and retained.",
    ),
]


def filler_transactions() -> list[tuple]:
    """About 150 ordinary transactions for C-1005 across the last 12 months."""
    rng = random.Random(7)
    everyday = [
        ("M-507", "card_present", "contactless", (8, 140), "GIGAMART 0388 VALENCIA"),
        ("M-503", "card_present", "contactless", (4, 55), "CAFE AURELIO VALENCIA"),
        ("M-505", "card_present", "chip_pin", (25, 90), "QUICKFUEL A7"),
        ("M-511", "card_present", "contactless", (2, 12), "METRO TRANSIT"),
        ("M-512", "ecommerce", "3ds", (9, 60), "LIBRERIA SOL WEB"),
        ("M-513", "card_present", "contactless", (5, 45), "FARMACIA CENTRAL"),
        ("M-502", "ecommerce", "3ds", (20, 400), "LUMA ELECTRONICS WEB"),
    ]
    rows: list[tuple] = []
    n = 0
    for days_ago in range(4, 365):
        for _ in range(rng.choice([0, 0, 0, 1, 1, 2])):
            merchant, channel, method, (low, high), description = rng.choice(everyday)
            when = NOW - timedelta(
                days=days_ago, hours=rng.randint(0, 9), minutes=rng.randint(0, 59)
            )
            amount = f"{rng.uniform(low, high):.2f}"
            n += 1
            rows.append(
                (
                    f"T-8{n:03d}",
                    5,
                    merchant,
                    amount,
                    when.isoformat(),
                    "posted",
                    channel,
                    method,
                    True if channel == "ecommerce" else None,
                    "ES" if channel == "ecommerce" else None,
                    None,
                    description,
                )
            )
    # Monthly subscriptions, so the disputed charges sit among similar-looking ones.
    for month in range(1, 11):
        n += 1
        rows.append(
            (
                f"T-8{n:03d}",
                5,
                "M-501",
                "14.99",
                ts(2026, month, 1, 6, 0),
                "posted",
                "recurring",
                "recurring_token",
                None,
                None,
                None,
                "STREAMBOX MONTHLY",
            )
        )
    for month in (4, 5, 6):
        n += 1
        rows.append(
            (
                f"T-8{n:03d}",
                5,
                "M-508",
                "45.00",
                ts(2026, month, 10, 6, 0),
                "posted",
                "recurring",
                "recurring_token",
                None,
                None,
                None,
                "FITNATION MONTHLY",
            )
        )
    return rows


def build() -> dict:
    transactions, auth_logs = [], []
    for (
        tid,
        n,
        merchant,
        amount,
        when,
        status,
        channel,
        method,
        device_known,
        ip,
        delivery,
        description,
    ) in [
        *KEY_TRANSACTIONS,
        *filler_transactions(),
    ]:
        transactions.append(
            {
                "id": tid,
                "account_id": f"A-200{n}",
                "card_id": f"K-300{n}",
                "merchant_id": merchant,
                "merchant_name": MERCHANT_NAME[merchant],
                "amount": amount,
                "currency": "EUR",
                "timestamp": when,
                "status": status,
                "channel": channel,
                "description": description,
                "expected_delivery_date": delivery,
                "refunds": [
                    {"id": rid, "transaction_id": tid, "amount": ramount, "posted_at": rwhen}
                    for rid, ramount, rwhen in REFUNDS.get(tid, [])
                ],
            }
        )
        auth_logs.append(
            {
                "transaction_id": tid,
                "method": method,
                "device_known": device_known,
                "ip_country": ip,
            }
        )
    transactions.sort(key=lambda t: t["timestamp"])

    return {
        "now": NOW.isoformat(),
        "customers": [
            {
                "id": cid,
                "name": name,
                "language": lang,
                "vulnerable": vulnerable,
                "customer_since": since,
            }
            for cid, name, lang, vulnerable, since in CUSTOMERS
        ],
        "accounts": [
            {"id": f"A-200{i}", "customer_id": f"C-100{i}", "currency": "EUR", "balance": balance}
            for i, balance in enumerate(
                ["2140.35", "865.10", "12480.00", "310.44", "5320.78", "1975.60"], start=1
            )
        ],
        "cards": [
            {
                "id": f"K-300{i}",
                "account_id": f"A-200{i}",
                "last4": last4,
                "status": "active",
                "replaced_by": None,
            }
            for i, last4 in enumerate(["4417", "9025", "1183", "6602", "3371", "7740"], start=1)
        ],
        "merchants": [
            {"id": mid, "name": name, "category": category, "country": country, "status": status}
            for mid, name, category, country, status in MERCHANTS
        ],
        "transactions": transactions,
        "authorization_logs": auth_logs,
        "disputes": [
            {
                "id": did,
                "transaction_id": tid,
                "customer_id": cid,
                "opened_at": opened,
                "status": status,
                "reason_code": code,
                "amount": amount,
            }
            for did, tid, cid, opened, status, code, amount in DISPUTES
        ],
        "contacts": [
            {
                "id": cid,
                "customer_id": customer,
                "timestamp": when,
                "channel": channel,
                "summary": summary,
            }
            for cid, customer, when, channel, summary in CONTACTS
        ],
    }


if __name__ == "__main__":
    data = build()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {OUT} ({len(data['transactions'])} transactions)")
