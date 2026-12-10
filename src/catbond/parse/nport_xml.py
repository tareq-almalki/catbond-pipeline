"""N-PORT XML (``primary_doc.xml``) -> fund-level facts and one record per holding.

Field names follow the N-PORT technical specification (``invstOrSec`` items under ``invstOrSecs``).
Elements are looked up by local name so the parser does not depend on namespace prefixes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from lxml import etree

_PLACEHOLDER_IDS = {"", "N/A", "NA", "NONE", "000000000", "0"}


@dataclass
class NportHolding:
    seq: int
    name: str
    title: str | None
    lei: str | None
    cusip: str | None
    isin: str | None
    other_id: str | None
    balance: float | None
    units: str | None  # PA (principal amount), NS (number of shares), OU (other units)
    currency: str
    exchange_rate: float | None  # foreign currency units per USD, as filed
    value_usd: float | None
    pct_val: float | None
    asset_cat: str | None
    issuer_cat: str | None
    inv_country: str | None
    fair_value_level: str | None
    is_restricted: bool | None
    maturity_date: date | None
    coupon_kind: str | None
    annualized_rate: float | None
    is_default: bool | None


@dataclass
class NportFiling:
    reg_name: str | None
    reg_cik: str | None
    series_name: str | None
    series_id: str | None
    series_lei: str | None
    period_end: date | None  # fiscal year end
    report_date: date | None  # repPdDate: the as-of date of the holdings
    total_assets: float | None
    total_liabilities: float | None
    net_assets: float | None
    holdings: list[NportHolding] = field(default_factory=list)


def _child(el, name: str):
    if el is None:
        return None
    for c in el:
        if isinstance(c.tag, str) and etree.QName(c).localname == name:
            return c
    return None


def _text(el, name: str) -> str | None:
    c = _child(el, name)
    if c is None or c.text is None:
        return None
    t = c.text.strip()
    return t or None


def _float(text: str | None) -> float | None:
    if text is None:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _date(text: str | None) -> date | None:
    try:
        return date.fromisoformat(text) if text else None
    except ValueError:
        return None


def _yn(text: str | None) -> bool | None:
    return None if text is None else text.upper() == "Y"


def _clean_id(value: str | None) -> str | None:
    if value is None:
        return None
    v = value.strip().upper()
    return None if v in _PLACEHOLDER_IDS else v


def _iter_local(root, name: str):
    for el in root.iter():
        if isinstance(el.tag, str) and etree.QName(el).localname == name:
            yield el


def parse_holding(el, seq: int) -> NportHolding:
    ids = _child(el, "identifiers")
    isin = other = None
    if ids is not None:
        for c in ids:
            if not isinstance(c.tag, str):
                continue
            tag = etree.QName(c).localname
            if tag == "isin":
                isin = _clean_id(c.get("value"))
            elif tag == "other" and other is None:
                other = _clean_id(c.get("value"))
    currency = _text(el, "curCd")
    fx = None
    cond = _child(el, "currencyConditional")
    if cond is not None:
        currency = cond.get("curCd") or currency
        fx = _float(cond.get("exchangeRt"))
    asset_cat = _text(el, "assetCat")
    if asset_cat is None:
        ac = _child(el, "assetConditional")
        asset_cat = ac.get("assetCat") if ac is not None else None
    issuer_cat = _text(el, "issuerCat")
    if issuer_cat is None:
        ic = _child(el, "issuerConditional")
        issuer_cat = ic.get("issuerCat") if ic is not None else None
    debt = _child(el, "debtSec")
    return NportHolding(
        seq=seq,
        name=_text(el, "name") or "",
        title=_text(el, "title"),
        lei=_clean_id(_text(el, "lei")),
        cusip=_clean_id(_text(el, "cusip")),
        isin=isin,
        other_id=other,
        balance=_float(_text(el, "balance")),
        units=_text(el, "units"),
        currency=currency or "USD",
        exchange_rate=fx,
        value_usd=_float(_text(el, "valUSD")),
        pct_val=_float(_text(el, "pctVal")),
        asset_cat=asset_cat,
        issuer_cat=issuer_cat,
        inv_country=_text(el, "invCountry"),
        fair_value_level=_text(el, "fairValLevel"),
        is_restricted=_yn(_text(el, "isRestrictedSec")),
        maturity_date=_date(_text(debt, "maturityDt")),
        coupon_kind=_text(debt, "couponKind"),
        annualized_rate=_float(_text(debt, "annualizedRt")),
        is_default=_yn(_text(debt, "isDefault")),
    )


def parse_nport(xml: bytes) -> NportFiling:
    root = etree.fromstring(xml, parser=etree.XMLParser(huge_tree=True, resolve_entities=False))
    gen = next(_iter_local(root, "genInfo"), None)
    fund = next(_iter_local(root, "fundInfo"), None)
    filing = NportFiling(
        reg_name=_text(gen, "regName"),
        reg_cik=_text(gen, "regCik"),
        series_name=_text(gen, "seriesName"),
        series_id=_text(gen, "seriesId"),
        series_lei=_text(gen, "seriesLei"),
        period_end=_date(_text(gen, "repPdEnd")),
        report_date=_date(_text(gen, "repPdDate")),
        total_assets=_float(_text(fund, "totAssets")),
        total_liabilities=_float(_text(fund, "totLiabs")),
        net_assets=_float(_text(fund, "netAssets")),
    )
    for i, el in enumerate(_iter_local(root, "invstOrSec"), start=1):
        filing.holdings.append(parse_holding(el, i))
    return filing
