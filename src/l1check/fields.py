"""The catalogue of document types and of the fields read from each.

One table drives the extraction prompt, the offline label reader and the review form, so the three cannot
drift apart.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class DocType(StrEnum):
    INVOICE = "invoice"
    BILL_OF_LADING = "bill_of_lading"
    SEA_WAYBILL = "sea_waybill"
    CHARTER_PARTY_BL = "charter_party_bl"
    MULTIMODAL = "multimodal_transport"
    AIR_WAYBILL = "air_waybill"
    ROAD_WAYBILL = "road_waybill"
    RAIL_WAYBILL = "rail_waybill"
    COURIER_RECEIPT = "courier_receipt"
    INSURANCE = "insurance"
    PACKING_LIST = "packing_list"
    WEIGHT_LIST = "weight_list"
    ORIGIN = "certificate_of_origin"
    DRAFT = "draft"
    INSPECTION = "inspection_certificate"
    BENEFICIARY_CERT = "beneficiary_certificate"
    OTHER = "other"

    @property
    def label(self) -> str:
        return DOC_LABELS[self]


DOC_LABELS = {
    DocType.INVOICE: "Commercial invoice",
    DocType.BILL_OF_LADING: "Bill of lading",
    DocType.SEA_WAYBILL: "Sea waybill",
    DocType.CHARTER_PARTY_BL: "Charter party bill of lading",
    DocType.MULTIMODAL: "Multimodal transport document",
    DocType.AIR_WAYBILL: "Air waybill",
    DocType.ROAD_WAYBILL: "Road transport document",
    DocType.RAIL_WAYBILL: "Rail transport document",
    DocType.COURIER_RECEIPT: "Courier or postal receipt",
    DocType.INSURANCE: "Insurance document",
    DocType.PACKING_LIST: "Packing list",
    DocType.WEIGHT_LIST: "Weight list",
    DocType.ORIGIN: "Certificate of origin",
    DocType.DRAFT: "Draft (bill of exchange)",
    DocType.INSPECTION: "Inspection or analysis certificate",
    DocType.BENEFICIARY_CERT: "Beneficiary's certificate",
    DocType.OTHER: "Other document",
}

MARINE = frozenset({DocType.BILL_OF_LADING, DocType.SEA_WAYBILL, DocType.CHARTER_PARTY_BL})
TRANSPORT = MARINE | {
    DocType.MULTIMODAL,
    DocType.AIR_WAYBILL,
    DocType.ROAD_WAYBILL,
    DocType.RAIL_WAYBILL,
    DocType.COURIER_RECEIPT,
}
ALL = frozenset(DocType)
CARGO = frozenset(ALL - {DocType.DRAFT})


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    kind: str  # text | party | date | money | quantity | bool | int
    docs: frozenset[DocType]
    hint: str
    labels: tuple[str, ...] = ()  # how the field is captioned on real documents


def _f(name: str, label: str, kind: str, docs: frozenset[DocType], hint: str, *labels: str) -> Field:
    return Field(name, label, kind, docs, hint, labels)


_INV = frozenset({DocType.INVOICE})
_INS = frozenset({DocType.INSURANCE})
_DRA = frozenset({DocType.DRAFT})
_ORI = frozenset({DocType.ORIGIN})
_AIR = frozenset({DocType.AIR_WAYBILL})
_WEIGHTS = TRANSPORT | {DocType.INVOICE, DocType.PACKING_LIST, DocType.WEIGHT_LIST, DocType.ORIGIN, DocType.INSPECTION}

FIELDS: list[Field] = [
    _f("title", "Title", "text", ALL, "The document's own title as printed"),
    _f("number", "Document number", "text", ALL, "The document's own reference number",
       "invoice no", "invoice number", "b/l no", "bl no", "bill of lading no", "awb no", "air waybill no",
       "policy no", "certificate no", "packing list no", "draft no", "document no", "cmr no", "reference no"),
    _f("date", "Date of issue", "date", ALL, "Date of issue",
       "date", "invoice date", "date of issue", "issue date", "place and date of issue", "dated", "date of issuance"),
    _f("issuer", "Issued by", "party", ALL, "Name and address of whoever issued the document (letterhead or signature block)",
       "issued by", "issuer", "seller", "exporter", "beneficiary", "insurer", "from"),
    _f("lc_number", "Credit number quoted", "text", ALL, "The letter of credit number quoted on this document",
       "l/c no", "lc no", "l/c number", "lc number", "credit no", "credit number", "documentary credit no",
       "letter of credit no", "documentary credit number", "drawn under credit no"),
    _f("lc_date", "Credit date quoted", "date", ALL, "The letter of credit issue date quoted on this document",
       "l/c date", "lc date", "credit date"),
    _f("signed", "Signed", "bool", ALL, "yes if the document carries a signature, stamp or other authentication; no if it has none"),
    _f("signatory", "Signed by, and in what capacity", "text", ALL,
       "Name and capacity in the signature block, e.g. 'OCEANLINK AS AGENT FOR THE CARRIER MAERSK LINE'",
       "signed by", "signed for and on behalf of", "for and on behalf of", "signature", "authorised signatory",
       "authorized signatory", "authorised signature", "authorized signature"),
    _f("originals_issued", "Originals issued", "int", TRANSPORT | _INS, "Number of originals the document says were issued, as a digit",
       "no. of original b/l", "no of original b/l", "number of originals", "number of original b/ls",
       "no. of originals", "originals issued", "number of original bills of lading", "no. of original b(s)/l"),
    _f("corrections", "Unauthenticated corrections", "text", ALL,
       "Any alteration or correction that is not signed or initialled. Omit when there is none"),
    # invoice
    _f("buyer", "Made out to", "party", _INV | {DocType.PACKING_LIST, DocType.WEIGHT_LIST}, "Name and address of the buyer",
       "buyer", "sold to", "bill to", "invoice to", "applicant", "importer", "messrs", "to", "customer", "consignee"),
    _f("total_amount", "Invoice total", "money", _INV, "Grand total with its currency",
       "total amount", "grand total", "total invoice value", "invoice total", "total", "amount due", "total value"),
    _f("trade_term", "Trade term", "text", _INV, "Incoterm with its named place, e.g. 'CIF KARACHI INCOTERMS 2020'",
       "terms of delivery", "delivery terms", "trade term", "trade terms", "incoterms", "incoterm", "price term", "price terms"),
    _f("quantity", "Total quantity", "quantity", _INV | {DocType.PACKING_LIST}, "Total quantity with its unit",
       "total quantity", "quantity"),
    _f("unit_price", "Unit price", "money", _INV, "Unit price with currency when there is a single one", "unit price", "price per unit", "price"),
    # goods and cargo
    _f("goods_description", "Description of goods", "text", CARGO, "Full description of the goods",
       "description of goods", "goods description", "description", "goods", "commodity", "description of packages and goods",
       "nature and quantity of goods", "interest insured", "subject matter insured", "goods insured"),
    _f("marks", "Shipping marks", "text", CARGO, "Shipping marks and numbers", "marks and numbers", "shipping marks",
       "marks & numbers", "marks & nos", "marks and nos", "marks"),
    _f("packages", "Number of packages", "quantity", CARGO, "Number and kind of packages, e.g. '500 CARTONS'",
       "number of packages", "no. of packages", "no of packages", "total packages", "packages", "total cartons", "no. of pieces"),
    _f("gross_weight", "Gross weight", "quantity", _WEIGHTS, "Total gross weight with its unit",
       "gross weight", "total gross weight", "g.w.", "gross wt"),
    _f("net_weight", "Net weight", "quantity", _WEIGHTS, "Total net weight with its unit",
       "net weight", "total net weight", "n.w.", "net wt"),
    _f("origin", "Country of origin", "text", _ORI | _INV, "Country of origin of the goods", "country of origin", "origin", "made in"),
    _f("invoice_number", "Invoice number quoted", "text", CARGO - _INV | _DRA, "Number of the commercial invoice this document refers to",
       "invoice no", "invoice number", "invoice ref", "commercial invoice no"),
    # transport
    _f("shipper", "Shipper", "party", TRANSPORT, "Shipper or consignor", "shipper", "consignor", "shipper/exporter", "sender"),
    _f("consignee", "Consignee", "party", TRANSPORT | _ORI, "Consignee exactly as printed, including any 'TO ORDER OF'", "consignee", "consigned to"),
    _f("notify_party", "Notify party", "party", TRANSPORT, "Notify party", "notify party", "notify", "notify address"),
    _f("carrier", "Carrier", "text", TRANSPORT, "Name of the carrier", "carrier", "carrier name", "name of carrier", "issuing carrier"),
    _f("vessel", "Vessel and voyage", "text", MARINE | {DocType.MULTIMODAL, DocType.INSURANCE, DocType.PACKING_LIST, DocType.INVOICE, DocType.ORIGIN},
       "Ocean vessel and voyage number", "vessel", "ocean vessel", "vessel and voyage", "vessel/voyage",
       "vessel & voyage", "vessel name", "vessel / voyage", "ocean vessel/voyage", "conveyance", "per vessel"),
    _f("place_of_receipt", "Place of receipt", "text", TRANSPORT, "Place of receipt or taking in charge",
       "place of receipt", "place of taking in charge", "taken in charge at"),
    _f("port_of_loading", "Port of loading or departure", "text", TRANSPORT | _INS | _INV | {DocType.PACKING_LIST},
       "Port of loading, airport of departure or place of dispatch", "port of loading", "airport of departure",
       "place of dispatch", "place of loading", "from port", "voyage from", "shipped from"),
    _f("port_of_discharge", "Port of discharge or destination", "text", TRANSPORT | _INS | _INV | {DocType.PACKING_LIST},
       "Port of discharge or airport of destination", "port of discharge", "airport of destination", "port of destination",
       "voyage to", "shipped to"),
    _f("final_destination", "Final destination", "text", TRANSPORT | _INS, "Place of delivery or final destination",
       "place of delivery", "final destination", "place of final destination", "destination"),
    _f("on_board_date", "On board or dispatch date", "date", TRANSPORT,
       "Date in the on board notation, or the dated notation of dispatch, taking in charge or actual shipment",
       "shipped on board date", "on board date", "laden on board", "shipped on board", "on board", "date of shipment",
       "actual date of shipment", "date of taking in charge", "date received for shipment"),
    _f("on_board", "Shipped on board", "bool", MARINE | {DocType.MULTIMODAL},
       "yes if pre-printed wording or a notation says the goods were shipped or loaded on board; no if only received for shipment"),
    _f("freight", "Freight", "text", TRANSPORT, "Freight payment wording, e.g. 'FREIGHT PREPAID'", "freight", "freight terms", "freight payable"),
    _f("clausing", "Defect clauses", "text", TRANSPORT,
       "Any clause declaring a defective condition of goods or packaging, e.g. '3 CARTONS TORN'. Omit when there is none", "remarks"),
    _f("transhipment", "Transhipment", "text", TRANSPORT, "Any statement that transhipment will or may take place", "transhipment", "transshipment"),
    _f("containers", "Container numbers", "text", TRANSPORT | {DocType.PACKING_LIST, DocType.INSURANCE, DocType.ORIGIN},
       "Container and seal numbers", "container no", "container nos", "container number", "container numbers", "container/seal no"),
    _f("endorsement", "Endorsement", "text", TRANSPORT | _INS | _DRA, "Endorsement as it appears, e.g. 'BLANK ENDORSED BY SHIPPER'",
       "endorsement", "endorsed"),
    _f("flight", "Flight and date", "text", _AIR, "Flight number and date", "flight", "flight/date", "flight no", "requested flight/date"),
    # insurance
    _f("insured_amount", "Insured amount", "money", _INS, "Amount insured with its currency",
       "insured amount", "amount insured", "sum insured", "total sum insured", "insured value"),
    _f("assured", "Assured", "party", _INS, "Name of the assured", "assured", "insured", "name of assured", "the assured"),
    _f("risks", "Risks covered", "text", _INS, "All risks and clauses covered",
       "conditions", "risks covered", "coverage", "cover", "clauses", "conditions of cover"),
    _f("effective_date", "Cover effective from", "date", _INS, "Date cover starts, when stated separately from the issue date",
       "cover effective from", "effective date", "cover effective", "valid from"),
    _f("claims_payable", "Claims payable at", "text", _INS, "Where and in what currency claims are payable",
       "claims payable at", "claims payable", "claim payable at"),
    # draft
    _f("draft_amount", "Amount in figures", "money", _DRA, "Amount in figures with currency", "amount", "for", "amount in figures", "exchange for"),
    _f("amount_words", "Amount in words", "text", _DRA, "Amount in words", "the sum of", "amount in words", "sum of"),
    _f("tenor", "Tenor", "text", _DRA, "When it is payable, e.g. 'AT SIGHT' or '60 DAYS AFTER BL DATE'", "tenor", "at", "payable at"),
    _f("drawee", "Drawn on", "party", _DRA, "Drawee", "drawee", "drawn on", "to"),
    _f("drawer", "Drawer", "party", _DRA, "Drawer", "drawer", "drawn by"),
    # certificates
    _f("certified_text", "Statement certified", "text", ALL - _DRA, "Any certification or declaration made in the document, word for word",
       "we hereby certify", "certification", "statement", "declaration", "we certify"),
    _f("result", "Result", "text", frozenset({DocType.INSPECTION}), "Result or finding stated by the inspector", "result", "results", "findings", "conclusion"),
]  # fmt: skip

FIELD_BY_NAME = {f.name: f for f in FIELDS}


def fields_for(doc_type: DocType) -> list[Field]:
    return [f for f in FIELDS if doc_type in f.docs]
