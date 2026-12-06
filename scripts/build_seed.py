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
    ("C-1007", "Jonas Weber", "de", False, "2018-02-27"),
    ("C-1008", "Priya Nair", "en", False, "2020-06-18"),
    ("C-1009", "Lucía Fernández", "es", False, "2017-10-05"),
    ("C-1010", "Harold Finch", "en", True, "2004-04-12"),
    ("C-1011", "Ben Carter", "en", False, "2021-12-01"),
    ("C-1012", "Nadia Rahman", "en", False, "2019-08-23"),
    ("C-1013", "Marco Bianchi", "en", False, "2015-01-19"),
    ("C-1014", "Giulia Bianchi", "en", False, "2015-01-19"),
    ("C-1015", "Oliver Grant", "en", False, "2022-03-08"),
    ("C-1016", "Hannah Lee", "en", False, "2023-05-15"),
    ("C-1017", "Samuel Osei", "en", False, "2019-11-11"),
    ("C-1018", "Ingrid Solberg", "en", False, "2021-02-02"),
    ("C-1019", "Daniel Reyes", "en", False, "2020-07-30"),
    ("C-1020", "Fatima Haddad", "en", False, "2018-09-09"),
    ("C-1021", "Tom Whitaker", "en", False, "2016-12-12"),
    ("C-1022", "Aiko Tanaka", "en", False, "2022-10-21"),
]

# (customer n, balance, card last4). Account A-20nn and card K-30nn belong to C-10nn.
ACCOUNTS = [
    (1, "2140.35", "4417"),
    (2, "865.10", "9025"),
    (3, "12480.00", "1183"),
    (4, "310.44", "6602"),
    (5, "5320.78", "3371"),
    (6, "1975.60", "7740"),
    (7, "3310.20", "5058"),
    (8, "4875.00", "2296"),
    (9, "6120.45", "8813"),
    (10, "9240.10", "0467"),
    (11, "742.90", "3902"),
    (12, "2688.15", "6174"),
    (13, "7455.60", "1529"),  # joint account: C-1013 and C-1014
    (15, "1830.00", "7286"),
    (16, "2954.35", "4631"),
    (17, "3600.80", "9940"),
    (18, "5105.25", "2073"),
    (19, "1422.70", "8355"),
    (20, "2267.40", "6418"),
    (21, "4390.95", "5702"),
    (22, "1988.30", "3149"),
]
JOINT_HOLDERS = {13: ["C-1014"]}
# Cards beyond one-per-account: (card id, account n, holder n, last4, status, replaced_by)
EXTRA_CARDS = [
    ("K-3014", 13, 14, "1537", "active", None),
    ("K-3019-R", 19, 19, "2676", "active", None),
]
CARD_STATE = {"K-3019": ("blocked", "K-3019-R")}
# Transactions made with a card other than the account's first card.
CARD_OF: dict[str, str] = {}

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
    ("M-514", "Nordwind Air", "airline", "DE", "active"),
    ("M-515", "RentaCoche Sur", "car_rental", "ES", "active"),
    ("M-516", "CloudNest Storage", "subscription", "US", "active"),
    ("M-517", "Casa Verde Muebles", "furniture", "ES", "unreachable"),
    ("M-518", "TicketWave", "ticketing", "ES", "active"),
    ("M-519", "Zapatería Rueda", "clothing", "ES", "active"),
    ("M-520", "BrightSmile Dental", "healthcare", "ES", "active"),
    ("M-521", "ParkEasy", "parking", "ES", "active"),
    ("M-522", "ElectroHogar", "electronics", "ES", "active"),
    ("M-523", "Sabor Express", "food_delivery", "ES", "active"),
    ("M-524", "Kiosko 24", "convenience", "ES", "active"),
    ("M-526", "Yoga Luz Studio", "fitness", "ES", "closed"),
    ("M-527", "LinguaPro", "subscription", "IE", "active"),
    ("M-528", "Sol y Mar Viajes", "travel_agency", "ES", "active"),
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
    (
        "T-9006",
        1,
        "M-510",
        "228.00",
        ts(2026, 11, 5, 10, 20),
        "posted",
        "card_present",
        "chip_pin",
        None,
        None,
        None,
        "HOTEL MIRAMAR PORTO",
    ),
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


def txn(
    tid: str,
    n: int,
    merchant: str,
    amount: str,
    when: str,
    channel: str,
    method: str,
    description: str,
    *,
    status: str = "posted",
    device: bool | None = None,
    ip: str | None = None,
    delivery: str | None = None,
    card: str | None = None,
) -> tuple:
    """One hand-written transaction row, in the same shape as KEY_TRANSACTIONS."""
    if card:
        CARD_OF[tid] = card
    return (
        tid,
        n,
        merchant,
        amount,
        when,
        status,
        channel,
        method,
        device,
        ip,
        delivery,
        description,
    )


CP, EC, RC = "card_present", "ecommerce", "recurring"
TAP, PIN, TDS, CNP, TOK = "contactless", "chip_pin", "3ds", "none_cnp", "recurring_token"

# Records behind the second batch of tickets (C-1007 onwards, plus a few for C-1005).
MORE_TRANSACTIONS = [
    # C-1007 Jonas Weber (German speaker)
    txn("T-9100", 7, "M-524", "38.40", ts(2026, 11, 14, 22, 15), CP, TAP, "KIOSKO 24 MADRID"),
    txn("T-9101", 7, "M-524", "27.90", ts(2026, 11, 14, 22, 41), CP, TAP, "KIOSKO 24 MADRID"),
    txn(
        "T-9102",
        7,
        "M-514",
        "412.00",
        ts(2026, 10, 2, 10, 20),
        EC,
        TDS,
        "NORDWIND AIR NW482 MAD-HAM 30OCT",
        device=True,
        ip="ES",
        delivery="2026-10-30",
    ),
    # C-1008 Priya Nair
    txn(
        "T-9110",
        8,
        "M-522",
        "2500.00",
        ts(2026, 11, 12, 2, 10),
        EC,
        CNP,
        "ELECTROHOGAR WEB",
        device=False,
        ip="PL",
    ),
    txn("T-9111", 8, "M-516", "9.99", ts(2026, 11, 3, 6, 0), RC, TOK, "CLOUDNEST 200GB MONTHLY"),
    txn("T-9112", 8, "M-516", "9.99", ts(2026, 10, 3, 6, 0), RC, TOK, "CLOUDNEST 200GB MONTHLY"),
    txn("T-9113", 8, "M-516", "9.99", ts(2026, 9, 3, 6, 0), RC, TOK, "CLOUDNEST 200GB MONTHLY"),
    txn(
        "T-9114",
        8,
        "M-519",
        "89.90",
        ts(2026, 10, 26, 17, 30),
        EC,
        TDS,
        "ZAPATERIA RUEDA PEDIDO ZR-5521",
        device=True,
        ip="ES",
        delivery="2026-11-02",
    ),
    # C-1009 Lucía Fernández (Spanish speaker)
    txn(
        "T-9120",
        9,
        "M-522",
        "2500.01",
        ts(2026, 11, 11, 3, 40),
        EC,
        CNP,
        "ELECTROHOGAR WEB",
        device=False,
        ip="RO",
    ),
    txn(
        "T-9121",
        9,
        "M-519",
        "74.50",
        ts(2026, 10, 25, 12, 5),
        EC,
        TDS,
        "ZAPATERIA RUEDA PEDIDO ZR-5498",
        device=True,
        ip="ES",
        delivery="2026-11-01",
    ),
    txn(
        "T-9122",
        9,
        "M-512",
        "89.00",
        ts(2026, 10, 20, 9, 45),
        EC,
        TDS,
        "LIBRERIA SOL WEB",
        device=True,
        ip="ES",
    ),
    # C-1010 Harold Finch (vulnerable)
    txn("T-9130", 10, "M-524", "75.00", ts(2026, 11, 13, 19, 5), CP, TAP, "KIOSKO 24 SEVILLA"),
    txn(
        "T-9131",
        10,
        "M-518",
        "136.00",
        ts(2026, 10, 6, 11, 0),
        EC,
        TDS,
        "TICKETWAVE 2X ORQUESTA 24OCT",
        device=True,
        ip="ES",
        delivery="2026-10-24",
    ),
    # C-1011 Ben Carter (three disputes in the last 12 months)
    txn("T-9140", 11, "M-507", "56.20", ts(2026, 11, 12, 18, 30), CP, TAP, "GIGAMART 0271 BILBAO"),
    txn("T-9141", 11, "M-507", "56.20", ts(2026, 11, 12, 18, 31), CP, TAP, "GIGAMART 0271 BILBAO"),
    txn(
        "T-9145",
        11,
        "M-502",
        "140.00",
        ts(2026, 1, 12, 10, 0),
        EC,
        TDS,
        "LUMA ELECTRONICS WEB",
        device=True,
        ip="ES",
    ),
    txn(
        "T-9146",
        11,
        "M-504",
        "88.00",
        ts(2026, 5, 2, 10, 0),
        EC,
        TDS,
        "TRAILGEAR ORDER TG-39004",
        device=True,
        ip="ES",
        delivery="2026-05-09",
    ),
    txn("T-9147", 11, "M-501", "14.99", ts(2026, 8, 28, 6, 0), RC, TOK, "STREAMBOX MONTHLY"),
    # C-1012 Nadia Rahman (two disputes in the last 12 months, one older)
    txn(
        "T-9150",
        12,
        "M-523",
        "210.00",
        ts(2026, 11, 13, 1, 22),
        EC,
        CNP,
        "SABOR EXPRESS APP",
        device=False,
        ip="VN",
    ),
    txn("T-9151", 12, "M-516", "9.99", ts(2026, 11, 5, 6, 0), RC, TOK, "CLOUDNEST 200GB MONTHLY"),
    txn("T-9152", 12, "M-516", "9.99", ts(2026, 10, 5, 6, 0), RC, TOK, "CLOUDNEST 200GB MONTHLY"),
    txn(
        "T-9153",
        12,
        "M-504",
        "95.00",
        ts(2026, 7, 30, 15, 0),
        EC,
        TDS,
        "TRAILGEAR ORDER TG-44120",
        device=True,
        ip="ES",
        delivery="2026-08-05",
    ),
    txn(
        "T-9154",
        12,
        "M-502",
        "60.00",
        ts(2025, 10, 14, 10, 0),
        EC,
        TDS,
        "LUMA ELECTRONICS WEB",
        device=True,
        ip="ES",
    ),
    txn(
        "T-9155",
        12,
        "M-509",
        "25.00",
        ts(2026, 2, 27, 22, 0),
        EC,
        CNP,
        "PIXELPORT GAMES TOPUP",
        device=True,
        ip="ES",
    ),
    # C-1013 Marco Bianchi / C-1014 Giulia Bianchi (joint account A-2013)
    txn(
        "T-9160",
        13,
        "M-502",
        "349.00",
        ts(2026, 11, 12, 21, 10),
        EC,
        CNP,
        "LUMA ELECTRONICS WEB",
        device=False,
        ip="ES",
        card="K-3014",
    ),
    txn(
        "T-9161",
        13,
        "M-517",
        "1150.00",
        ts(2026, 9, 28, 16, 0),
        EC,
        TDS,
        "CASA VERDE PEDIDO CV-2291",
        device=True,
        ip="ES",
        delivery="2026-10-20",
    ),
    # C-1015 Oliver Grant
    txn(
        "T-9170",
        15,
        "M-522",
        "189.00",
        ts(2026, 7, 18, 14, 0),
        EC,
        CNP,
        "ELECTROHOGAR WEB",
        device=False,
        ip="BR",
    ),
    txn(
        "T-9171",
        15,
        "M-522",
        "449.00",
        ts(2026, 8, 18, 11, 30),
        EC,
        TDS,
        "ELECTROHOGAR PEDIDO EH-7710",
        device=True,
        ip="ES",
        delivery="2026-09-01",
    ),
    txn("T-9172", 15, "M-526", "39.00", ts(2026, 11, 5, 6, 0), RC, TOK, "YOGA LUZ MENSUAL"),
    txn("T-9173", 15, "M-526", "39.00", ts(2026, 10, 5, 6, 0), RC, TOK, "YOGA LUZ MENSUAL"),
    txn(
        "T-9174",
        15,
        "M-502",
        "259.00",
        ts(2026, 10, 15, 13, 0),
        EC,
        TDS,
        "LUMA ELECTRONICS WEB",
        device=True,
        ip="ES",
        delivery="2026-10-22",
    ),
    txn("T-9175", 15, "M-524", "46.00", ts(2026, 11, 14, 20, 20), CP, PIN, "KIOSKO 24 VALENCIA"),
    txn(
        "T-9176",
        15,
        "M-509",
        "99.00",
        ts(2026, 11, 14, 23, 55),
        EC,
        CNP,
        "PIXELPORT GAMES TOPUP",
        device=False,
        ip="KZ",
    ),
    # C-1016 Hannah Lee
    txn(
        "T-9180",
        16,
        "M-522",
        "189.00",
        ts(2026, 7, 19, 14, 0),
        EC,
        CNP,
        "ELECTROHOGAR WEB",
        device=False,
        ip="BR",
    ),
    txn(
        "T-9181",
        16,
        "M-522",
        "449.00",
        ts(2026, 8, 17, 11, 30),
        EC,
        TDS,
        "ELECTROHOGAR PEDIDO EH-7702",
        device=True,
        ip="ES",
        delivery="2026-09-01",
    ),
    txn("T-9182", 16, "M-503", "94.00", ts(2026, 11, 7, 21, 50), CP, PIN, "CAFE AURELIO MADRID"),
    txn("T-9183", 16, "M-521", "19.90", ts(2026, 11, 9, 8, 12), CP, TAP, "PARKEASY ATOCHA"),
    txn("T-9184", 16, "M-521", "19.90", ts(2026, 11, 9, 8, 13), CP, TAP, "PARKEASY ATOCHA"),
    txn("T-9185", 16, "M-521", "19.90", ts(2026, 11, 9, 8, 14), CP, TAP, "PARKEASY ATOCHA"),
    # C-1017 Samuel Osei
    txn(
        "T-9190",
        17,
        "M-518",
        "240.00",
        ts(2026, 11, 10, 20, 5),
        EC,
        TDS,
        "TICKETWAVE WEB",
        device=True,
        ip="ES",
    ),
    txn("T-9191", 17, "M-501", "14.99", ts(2026, 11, 1, 6, 0), RC, TOK, "STREAMBOX MONTHLY"),
    txn("T-9192", 17, "M-501", "14.99", ts(2026, 10, 1, 6, 0), RC, TOK, "STREAMBOX MONTHLY"),
    txn(
        "T-9193",
        17,
        "M-502",
        "800.00",
        ts(2026, 11, 14, 3, 15),
        EC,
        CNP,
        "LUMA ELECTRONICS WEB",
        device=False,
        ip="CN",
    ),
    txn("T-9194", 17, "M-513", "67.30", ts(2026, 11, 11, 10, 5), CP, TAP, "FARMACIA CENTRAL"),
    txn("T-9195", 17, "M-513", "67.30", ts(2026, 11, 12, 9, 50), CP, TAP, "FARMACIA CENTRAL"),
    txn(
        "T-9197",
        17,
        "M-523",
        "32.50",
        ts(2026, 11, 10, 21, 2),
        EC,
        TDS,
        "SABOR EXPRESS APP",
        device=True,
        ip="ES",
    ),
    txn(
        "T-9198",
        17,
        "M-523",
        "32.50",
        ts(2026, 11, 10, 21, 3),
        EC,
        TDS,
        "SABOR EXPRESS APP",
        device=True,
        ip="ES",
    ),
    txn(
        "T-9199",
        17,
        "M-509",
        "59.00",
        ts(2026, 11, 13, 16, 40),
        EC,
        CNP,
        "PIXELPORT GAMES TOPUP",
        device=False,
        ip="ES",
    ),
    # C-1018 Ingrid Solberg
    txn(
        "T-9200",
        18,
        "M-502",
        "320.00",
        ts(2026, 11, 16, 3, 2),
        EC,
        CNP,
        "LUMA ELECTRONICS WEB",
        status="pending",
        device=False,
        ip="TR",
    ),
    txn(
        "T-9201",
        18,
        "M-510",
        "200.00",
        ts(2026, 11, 7, 15, 0),
        CP,
        PIN,
        "HOTEL MIRAMAR DEPOSIT",
        status="pending",
    ),
    txn("T-9202", 18, "M-510", "310.00", ts(2026, 11, 10, 11, 0), CP, PIN, "HOTEL MIRAMAR PORTO"),
    txn(
        "T-9203",
        18,
        "M-519",
        "64.00",
        ts(2026, 11, 11, 13, 20),
        EC,
        TDS,
        "ZAPATERIA RUEDA WEB",
        status="pending",
        device=True,
        ip="ES",
    ),
    # C-1019 Daniel Reyes (card K-3019 reported lost and replaced on 9 November)
    txn(
        "T-9210",
        19,
        "M-523",
        "64.20",
        ts(2026, 11, 8, 23, 40),
        EC,
        CNP,
        "SABOR EXPRESS APP",
        device=False,
        ip="ES",
    ),
    txn("T-9211", 19, "M-520", "1290.00", ts(2026, 11, 4, 12, 30), CP, PIN, "BRIGHTSMILE DENTAL"),
    # C-1020 Fatima Haddad
    txn("T-9220", 20, "M-508", "45.00", ts(2026, 8, 10, 6, 0), RC, TOK, "FITNATION MONTHLY"),
    txn("T-9221", 20, "M-508", "45.00", ts(2026, 9, 10, 6, 0), RC, TOK, "FITNATION MONTHLY"),
    txn("T-9222", 20, "M-508", "45.00", ts(2026, 10, 10, 6, 0), RC, TOK, "FITNATION MONTHLY"),
    txn("T-9223", 20, "M-508", "45.00", ts(2026, 11, 10, 6, 0), RC, TOK, "FITNATION MONTHLY"),
    txn("T-9224", 20, "M-516", "19.99", ts(2026, 11, 8, 6, 0), RC, TOK, "CLOUDNEST 200GB MONTHLY"),
    txn("T-9225", 20, "M-516", "9.99", ts(2026, 10, 8, 6, 0), RC, TOK, "CLOUDNEST 200GB MONTHLY"),
    txn("T-9226", 20, "M-516", "9.99", ts(2026, 9, 8, 6, 0), RC, TOK, "CLOUDNEST 200GB MONTHLY"),
    txn("T-9227", 20, "M-527", "59.99", ts(2026, 11, 9, 6, 0), RC, TOK, "LINGUAPRO ANNUAL"),
    txn(
        "T-9228",
        20,
        "M-504",
        "180.00",
        ts(2026, 10, 1, 18, 0),
        EC,
        TDS,
        "TRAILGEAR ORDER TG-48190",
        device=True,
        ip="ES",
        delivery="2026-10-08",
    ),
    txn(
        "T-9229",
        20,
        "M-528",
        "890.00",
        ts(2026, 9, 1, 10, 0),
        EC,
        TDS,
        "SOL Y MAR PKG TENERIFE 10NOV",
        device=True,
        ip="ES",
    ),
    # C-1021 Tom Whitaker
    txn(
        "T-9230", 21, "M-515", "395.00", ts(2026, 11, 12, 10, 40), CP, PIN, "RENTACOCHE SUR MALAGA"
    ),
    txn("T-9231", 21, "M-505", "150.00", ts(2026, 11, 9, 17, 40), CP, PIN, "QUICKFUEL A7"),
    txn(
        "T-9232",
        21,
        "M-518",
        "120.00",
        ts(2026, 11, 3, 19, 15),
        EC,
        TDS,
        "TICKETWAVE WEB",
        device=True,
        ip="ES",
    ),
    txn(
        "T-9233",
        21,
        "M-519",
        "129.00",
        ts(2026, 10, 8, 14, 0),
        EC,
        TDS,
        "ZAPATERIA RUEDA WEB",
        device=True,
        ip="ES",
    ),
    txn(
        "T-9234",
        21,
        "M-502",
        "299.00",
        ts(2026, 8, 13, 9, 30),
        EC,
        TDS,
        "LUMA ELECTRONICS WEB",
        device=True,
        ip="ES",
    ),
    txn("T-9235", 21, "M-513", "23.40", ts(2026, 11, 13, 11, 15), CP, TAP, "FARMACIA CENTRAL"),
    txn("T-9236", 21, "M-513", "23.40", ts(2026, 11, 13, 11, 16), CP, TAP, "FARMACIA CENTRAL"),
    # C-1022 Aiko Tanaka
    txn("T-9240", 22, "M-507", "43.75", ts(2026, 11, 14, 12, 10), CP, TAP, "GIGAMART 0155 MADRID"),
    txn(
        "T-9241",
        22,
        "M-507",
        "43.75",
        ts(2026, 11, 14, 12, 10),
        CP,
        TAP,
        "GIGAMART 0155 MADRID",
        status="pending",
    ),
    txn("T-9244", 22, "M-511", "54.60", ts(2026, 11, 2, 8, 1), CP, TAP, "METRO TRANSIT ABONO"),
    txn("T-9245", 22, "M-511", "54.60", ts(2026, 11, 2, 8, 2), CP, TAP, "METRO TRANSIT ABONO"),
    txn(
        "T-9246",
        22,
        "M-505",
        "120.00",
        ts(2026, 11, 15, 9, 30),
        CP,
        PIN,
        "QUICKFUEL PRE-AUTH",
        status="pending",
    ),
    txn("T-9247", 22, "M-512", "31.00", ts(2026, 11, 12, 17, 45), CP, TAP, "LIBRERIA SOL MADRID"),
    txn("T-9248", 22, "M-512", "31.00", ts(2026, 11, 12, 17, 46), CP, TAP, "LIBRERIA SOL MADRID"),
    txn(
        "T-9249",
        22,
        "M-522",
        "420.00",
        ts(2026, 11, 13, 4, 20),
        EC,
        CNP,
        "ELECTROHOGAR WEB",
        device=False,
        ip="NG",
    ),
]

REFUNDS = {
    "T-9070": [("RF-T-9070-1", "219.00", ts(2026, 11, 5, 9, 0))],
    "T-9122": [("RF-T-9122-1", "89.00", ts(2026, 11, 6, 9, 0))],
    "T-9198": [("RF-T-9198-1", "32.50", ts(2026, 11, 12, 9, 0))],
}

DISPUTES = [
    ("D-7001", "T-9074", "C-1005", ts(2026, 11, 3, 10, 0), "open", "N13", "349.00"),
    ("D-7010", "T-9051", "C-1004", ts(2026, 2, 11, 9, 0), "lost", "F10", "59.00"),
    ("D-7011", "T-9052", "C-1004", ts(2026, 6, 3, 9, 0), "won", "N13", "120.00"),
    ("D-7012", "T-9053", "C-1004", ts(2026, 9, 19, 9, 0), "withdrawn", "C14", "14.99"),
    ("D-7020", "T-9145", "C-1011", ts(2026, 1, 20, 9, 0), "won", "F10", "140.00"),
    ("D-7021", "T-9146", "C-1011", ts(2026, 5, 14, 9, 0), "lost", "N13", "88.00"),
    ("D-7022", "T-9147", "C-1011", ts(2026, 9, 2, 9, 0), "withdrawn", "C14", "14.99"),
    ("D-7030", "T-9154", "C-1012", ts(2025, 10, 20, 9, 0), "won", "N13", "60.00"),
    ("D-7031", "T-9155", "C-1012", ts(2026, 3, 3, 9, 0), "lost", "F10", "25.00"),
    ("D-7032", "T-9153", "C-1012", ts(2026, 8, 11, 9, 0), "won", "N13", "95.00"),
    ("D-7040", "T-9174", "C-1015", ts(2026, 11, 9, 10, 0), "open", "N13", "259.00"),
    ("D-7050", "T-9228", "C-1020", ts(2026, 10, 20, 10, 0), "open", "N13", "180.00"),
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
    (
        "CT-4",
        "C-1019",
        ts(2026, 11, 9, 8, 20),
        "phone",
        "Customer reported card lost on 8 November. Card K-3019 blocked, replacement "
        "K-3019-R ordered.",
    ),
    (
        "CT-5",
        "C-1020",
        ts(2026, 11, 6, 14, 10),
        "email",
        "Merchant contested chargeback D-7050 with a courier delivery scan. Customer notified "
        "and told a decision follows within 45 days of filing.",
    ),
    (
        "CT-6",
        "C-1021",
        ts(2026, 9, 20, 11, 30),
        "phone",
        "Customer asked about a credit Luma Electronics promised for a returned item (299.00). "
        "Advised to allow the merchant 30 days. No dispute opened and no refund promised.",
    ),
    (
        "CT-7",
        "C-1015",
        ts(2026, 11, 9, 9, 55),
        "app_chat",
        "Reported Luma Electronics order (259.00) not delivered. Dispute D-7040 opened.",
    ),
    (
        "CT-8",
        "C-1010",
        ts(2026, 6, 18, 10, 0),
        "branch",
        "Customer care flag added at the customer's request.",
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
        *MORE_TRANSACTIONS,
        *filler_transactions(),
    ]:
        transactions.append(
            {
                "id": tid,
                "account_id": f"A-{2000 + n}",
                "card_id": CARD_OF.get(tid, f"K-{3000 + n}"),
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
            {
                "id": f"A-{2000 + n}",
                "customer_id": f"C-{1000 + n}",
                "joint_holder_ids": JOINT_HOLDERS.get(n, []),
                "currency": "EUR",
                "balance": balance,
            }
            for n, balance, _ in ACCOUNTS
        ],
        "cards": [
            *(
                {
                    "id": f"K-{3000 + n}",
                    "account_id": f"A-{2000 + n}",
                    "holder_customer_id": f"C-{1000 + n}",
                    "last4": last4,
                    "status": CARD_STATE.get(f"K-{3000 + n}", ("active", None))[0],
                    "replaced_by": CARD_STATE.get(f"K-{3000 + n}", ("active", None))[1],
                }
                for n, _, last4 in ACCOUNTS
            ),
            *(
                {
                    "id": card_id,
                    "account_id": f"A-{2000 + account_n}",
                    "holder_customer_id": f"C-{1000 + holder_n}",
                    "last4": last4,
                    "status": status,
                    "replaced_by": replaced_by,
                }
                for card_id, account_n, holder_n, last4, status, replaced_by in EXTRA_CARDS
            ),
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
