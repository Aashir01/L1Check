"""The clean example with one thing spoiled at a time. The tests use these, and so does `l1check accuracy --examples`.

They are invented, so they show that the program does what it was built to do. How accurate it is on real
documents only real refusals can show.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from . import ROOT, load

D, R, W = "discrepancy", "review", "warning"
# rule, status, where, old text, new text, other rules that are right to speak up too
FAULTS = [
    ("LC-01", R, "credit", ":40E:UCP LATEST VERSION", ":40E:ISP LATEST VERSION", ""),
    ("LC-02", R, "credit", ":32B:USD125000,00\n", "", "IN-04 IN-05 IS-04"),
    ("LC-03", W, "credit", ":42D:GULF TRADE BANK PJSC", ":42D:GULF HOME LINENS LLC", "DR-04"),
    ("LC-04", R, "credit", "+ DOCUMENTS MUST BE ISSUED IN ENGLISH.", "+ VESSEL MUST NOT BE OLDER THAN 15 YEARS.", ""),
    ("PR-01", D, "credit", ":31D:260530PAKISTAN", ":31D:260501PAKISTAN", "PR-02"),
    ("PR-02", D, "credit", ":48:15/", ":48:5/", ""),
    ("PR-03", D, "credit", ":44C:260510", ":44C:260424", ""),
    ("PR-08", D, "invoice", "GTB/LC/26/004417", "GTB/LC/26/004471", ""),
    ("PR-08", D, "packing_list", "L/C No: GTB/LC/26/004417\n", "", ""),
    ("PR-10", R, "draft", "SIGNED  A. RAUF, EXPORT MANAGER", "", ""),
    (
        "PR-10",
        R,
        "invoice",
        "For and on behalf of: INDUS TEXTILE MILLS (PVT) LTD\nSIGNED  A. RAUF, EXPORT MANAGER",
        "",
        "",
    ),
    (
        "PR-11",
        D,
        "certificate_of_origin",
        "KARACHI CHAMBER OF COMMERCE AND INDUSTRY",
        "INDUS TEXTILE MILLS (PVT) LTD",
        "",
    ),
    ("PR-12", R, "invoice", "WE HEREBY CERTIFY THAT THE GOODS ARE OF PAKISTAN ORIGIN.", "", ""),
    ("IN-01", D, "invoice", "COMMERCIAL INVOICE", "PROFORMA INVOICE", ""),
    ("IN-02", D, "invoice", "INDUS TEXTILE MILLS (PVT) LTD", "KOHINOOR FABRICS (PVT) LTD", ""),
    ("IN-03", D, "invoice", "Buyer: GULF HOME LINENS LLC", "Buyer: DESERT RETAIL TRADING LLC", ""),
    ("IN-04", D, "invoice", "Total Amount: USD", "Total Amount: EUR", ""),
    ("IN-05", W, "invoice", "Total Amount: USD 125,000.00", "Total Amount: USD 131,250.01", "DR-03 IS-04"),
    ("IN-07", D, "invoice", "200 THREAD COUNT", "180 THREAD COUNT", ""),
    ("IN-07", R, "invoice", "100 PCT COTTON PERCALE", "100 PCT POLYESTER PERCALE", ""),
    ("IN-08", D, "invoice", "Total Quantity: 5,000 SETS", "Total Quantity: 4,900 SETS", "XD-02"),
    ("IN-09", D, "invoice", "USD 25.00      USD 125,000.00", "USD 25.50      USD 125,000.00", "IN-11"),
    ("IN-10", D, "invoice", "CIF JEBEL ALI INCOTERMS 2020", "FOB KARACHI INCOTERMS 2020", "IS-09"),
    ("IN-10", D, "invoice", "CIF JEBEL ALI INCOTERMS 2020", "CIF JEBEL ALI", ""),
    ("IN-11", W, "invoice", "USD 25.00      USD 125,000.00", "USD 25.00      USD 124,000.00", ""),
    ("DR-02", D, "draft", "ONE HUNDRED TWENTY FIVE THOUSAND", "ONE HUNDRED FIFTEEN THOUSAND", ""),
    ("DR-03", D, "draft", "Amount: USD 125,000.00", "Amount: USD 120,000.00", "DR-02"),
    ("DR-04", D, "draft", "Drawn on: GULF TRADE BANK PJSC", "Drawn on: GULF HOME LINENS LLC", ""),
    ("DR-04", D, "draft", "Drawer: INDUS TEXTILE MILLS (PVT) LTD", "Drawer: KOHINOOR FABRICS (PVT) LTD", ""),
    ("DR-05", D, "draft", "AT SIGHT", "90 DAYS AFTER SIGHT", ""),
    ("TR-01", D, "bill_of_lading", "FREIGHT PREPAID", "FREIGHT PREPAID\nTO BE USED WITH CHARTER PARTIES", ""),
    ("TR-02", D, "bill_of_lading", " AS AGENT FOR THE CARRIER NORTHERN CROWN LINE A/S", "", ""),
    (
        "TR-03",
        D,
        "bill_of_lading",
        "SHIPPED ON BOARD 25 APR 2026",
        "RECEIVED FOR SHIPMENT IN APPARENT GOOD ORDER",
        "PR-02 PR-03 IS-03",
    ),
    (
        "TR-04",
        D,
        "bill_of_lading",
        "Port of Discharge: JEBEL ALI, UNITED ARAB EMIRATES",
        "Port of Discharge: SOHAR, OMAN",
        "XD-10 IS-06",
    ),
    (
        "TR-04",
        D,
        "bill_of_lading",
        "Port of Loading: KARACHI, PAKISTAN",
        "Port of Loading: NHAVA SHEVA, INDIA",
        "XD-10 IS-06",
    ),
    ("TR-06", R, "bill_of_lading", "FREIGHT PREPAID", "FREIGHT PREPAID\nClausing: 3 CARTONS TORN", ""),
    ("TR-07", D, "bill_of_lading", "FREIGHT PREPAID", "FREIGHT PREPAID\nLOADED ON DECK", ""),
    ("TR-09", D, "bill_of_lading", "TO ORDER OF GULF TRADE BANK PJSC", "GULF HOME LINENS LLC", ""),
    ("TR-10", D, "bill_of_lading", "Notify Party: GULF HOME LINENS LLC", "Notify Party: DESERT RETAIL TRADING LLC", ""),
    ("TR-11", D, "bill_of_lading", "FREIGHT PREPAID", "FREIGHT COLLECT", ""),
    ("IS-01", D, "insurance", "MARINE INSURANCE POLICY", "INSURANCE COVER NOTE", ""),
    ("IS-03", D, "insurance", "23 APR 2026", "27 APR 2026", ""),
    ("IS-04", D, "insurance", "USD 137,500.00", "USD 137,499.00", ""),
    ("IS-04", D, "insurance", "USD 137,500.00", "EUR 137,500.00", ""),
    ("IS-05", D, "insurance", "INSTITUTE STRIKES CLAUSES (CARGO)\n", "", ""),
    ("IS-05", D, "insurance", "INSTITUTE CARGO CLAUSES (A)", "INSTITUTE CARGO CLAUSES (C)", ""),
    ("IS-06", D, "insurance", "Port of Discharge: JEBEL ALI", "Port of Discharge: SALALAH", "XD-10"),
    (
        "IS-08",
        D,
        "insurance",
        "Claims Payable at: DUBAI, UNITED ARAB EMIRATES",
        "Claims Payable at: KARACHI, PAKISTAN",
        "",
    ),
    ("XD-01", D, "packing_list", "11,250 KGS", "11,520 KGS", ""),
    ("XD-02", D, "packing_list", "500 CARTONS", "480 CARTONS", ""),
    ("XD-03", D, "insurance", "NORTHERN PEARL", "SOUTHERN STAR", ""),
    ("XD-04", D, "packing_list", "MSKU3054388", "MSKU3054393", ""),
    ("XD-05", D, "packing_list", "Invoice No: ITM-2026-0381", "Invoice No: ITM-2026-0318", ""),
    ("XD-06", D, "certificate_of_origin", "COTTON BED LINEN", "LEATHER FOOTWEAR", ""),
    ("XD-08", D, "certificate_of_origin", "Country of Origin: PAKISTAN", "Country of Origin: BANGLADESH", ""),
]


def write_cases(folder: Path) -> Iterator[Path]:
    """One case folder per planted discrepancy, plus the clean presentation the bank accepts."""
    spec = load("clean")
    base = {k: spec[k] for k in ("presentation_date", "credit", "documents")}
    base["documents"] = [{k: d[k] for k in ("file", "originals", "copies")} for d in spec["documents"]]
    names = [spec["credit"], *(d["file"] for d in spec["documents"])]
    texts = {n: (ROOT / "clean" / n).read_text(encoding="utf-8") for n in names}
    cases: list[tuple[str, str, str, str, dict[str, Any]]] = [("clean", "", "", "", {"outcome": "accepted"})]
    for n, (rule, status, where, old, new, also) in enumerate(FAULTS, start=1):
        if status == D:
            reason = {"text": f"Planted fault for {rule}", "rules": [rule]}
            cases.append((f"{n:02d}-{rule}", f"{where}.txt", old, new, {"outcome": "refused", "reasons": [reason], "also_true": also.split()}))  # fmt: skip
    for name, file, old, new, bank in cases:
        target = folder / name
        target.mkdir(parents=True)
        for file_name, text in texts.items():
            (target / file_name).write_text(text.replace(old, new) if file_name == file else text, encoding="utf-8")
        case = {"title": name, "source": "invented", **base, "bank": bank}
        (target / "case.json").write_text(json.dumps(case, indent=2), encoding="utf-8")
        yield target
