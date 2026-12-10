"""HTML Consolidated Schedule of Investments -> one row per holding with section / region / peril.

The schedule is a sequence of table rows. A state machine walks them in document order:

* **category headers** ``<label> - <pct>%`` set the section (``EVENT LINKED BONDS``, ``QUOTA SHARES ...``),
  subsection (``PREFERENCE SHARES``, ``Money Market Funds``), region (``United States``)
  or peril (``Windstorm``);
* **column headers** (``PRINCIPAL AMOUNT | VALUE`` or ``SHARES | VALUE``) set the units of the first number;
* **holding rows** carry text (name, coupon, maturity, footnotes, cost, acquisition date) and numbers
  (principal or shares, value). Text and numbers may be split over consecutive rows, so text is buffered
  until the numbers arrive;
* **subtotal rows** (numbers only) are skipped; **TOTAL** rows give section totals for validation;
  ``TOTAL NET ASSETS`` ends the schedule.

Two text layouts exist:

* 2019 - Jan 2024: ``Acorn Re 2018-1 Class A (3 Month Libor USD + 2.750%), 11/10/2021 (a)(b)
  (Cost: $6,413,000; Original Acquisition Date: 07/03/2018)``
* Apr 2024 on: ``IBRD CAR 131, 10.11% (SOFR + 4.79%), 03/31/2026 (Acquired 03/17/2023 - 02/29/2024;
  Cost $2,958,131) (b)(c)(d)``
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime

from bs4 import BeautifulSoup

from catbond.normalize.coupon import Coupon, parse_coupon
from catbond.normalize.names import clean_text, split_class

SECTIONS = {
    "EVENT LINKED BONDS",
    "QUOTA SHARES AND OTHER REINSURANCE-RELATED SECURITIES",
    "LIMITED LIABILITY PARTNERSHIP",
    "LIMITED LIABILITY PARTNERSHIPS",
    "SHORT-TERM INVESTMENTS",
}
SUBSECTIONS = {
    "PARTICIPATION NOTES",
    "PREFERENCE SHARES",
    "PRIVATE FUND UNITS",
    "U.S. TREASURY BILLS",
    "MONEY MARKET FUND",
    "MONEY MARKET FUNDS",
    "OPERATING COMPANIES",
}
PERILS = {
    "BRUSHFIRE",
    "CYBER",
    "EARTHQUAKE",
    "FIRE",
    "FLOOD",
    "MARINE/ENERGY",
    "MORTALITY/LONGEVITY",
    "MORTALITY/LONGEVITY/DISEASE",
    "MULTIPERIL",
    "OTHER",
    "PANDEMIC",
    "SEVERE CONVECTIVE STORM",
    "TERRORISM",
    "VOLCANO",
    "WILDFIRE",
    "WINDSTORM",
    "WINTER STORM",
}
REGIONS = {
    "AUSTRALIA",
    "CANADA",
    "CHILE",
    "COLOMBIA",
    "EUROPE",
    "GLOBAL",
    "GREAT BRITAIN",
    "ISRAEL",
    "JAMAICA",
    "JAPAN",
    "MEXICO",
    "NEW ZEALAND",
    "PERU",
    "PHILIPPINES",
    "PUERTO RICO",
    "TAJIKISTAN",
    "TURKEY",
    "UNITED STATES",
}
ELB = "EVENT LINKED BONDS"
_TOTALLABLES = SECTIONS | SUBSECTIONS

_DATE = r"\d{1,2}/\d{1,2}/\d{4}"
_HEADER = re.compile(
    r"^(?P<label>[^%]+?)\s*[-–—]\s*\(?-?[\d.]+\s*%\)?\s*(?P<tail>(?:\([a-z0-9]{1,2}\)\s*)*)"
    r"(?P<cont>\(continued\))?\s*(?:\([a-z0-9]{1,2}\)\s*)*$",
    re.I,
)
_COLUMN_HEADER = re.compile(r"^(PRINCIPAL\s+AMOUNT|SHARES|UNITS|(FAIR\s+)?VALUE|PAR(\s+VALUE)?)$", re.I)
_NUM_CELL = re.compile(r"^(?:(?P<cur>[A-Z]{3})\s*)?\$?\s*(?P<num>\(?[\d,]+(?:\.\d+)?\)?|—|–|-)$")
_CUR_ONLY = re.compile(r"^(?:\$|[A-Z]{3})$")
_COST_A = re.compile(
    rf"\(\s*Cost:?\s*\$?\s*(?P<cost>[\d,]+|—|-)\s*;\s*Original\s+Acquisition\s+Date:?\s*(?P<acq>{_DATE})\s*\)",
    re.I,
)
_COST_B = re.compile(
    rf"\(\s*Acquired\s+(?P<acq>{_DATE})(?:\s*-\s*(?P<acq2>{_DATE}))?\s*[;,]\s*Cost\s*\$?\s*(?P<cost>[\d,]+|—|-)\s*\)",
    re.I,
)
_FOOTNOTE = re.compile(r"\(([a-z]{1,2})\)")
_FLOAT_COUPON = re.compile(
    r"\((?P<coupon>[^()]*?\+\s*-?[\d.]+\s*%?[^()]*|[^()]*?(?:Bill|LIBOR|SOFR|TSFR|EURIBOR|CORRA|SONIA)[^()+]*)\)",
    re.I,
)
_CUR_RATE = re.compile(r",\s*(?P<rate>-?\d+(?:\.\d+)?)%\s*(?=\()")
_FIXED = re.compile(rf"(?P<rate>-?\d+\.\d+)%\s*,?\s*(?={_DATE})")
_ANY_DATE = re.compile(_DATE)
_BROKEN_YEAR = re.compile(r"(\b\d{1,2}/\d{1,2}/)(\d(?: ?\d){3})\b")
# Page furniture repeated at every page break of the shareholder reports.
_BOILERPLATE = re.compile(
    r"^(The accompanying Notes|Stone\s+Ridge\s+Funds\b|(Consolidated\s+)?Schedule of Investments|"
    r"STONE RIDGE REINSURANCE|\(Continued\)|\(Unaudited\)|(Semi-)?Annual Report\b)",
    re.I,
)
# Text that continues the previous holding (terms printed on the row after its name and numbers).
_CONTINUATION = re.compile(
    rf"^(\(|,|-?\d+(?:\.\d+)?%|{_DATE}|Class\b|Cost\b|Acquired\b|Original Acquisition)", re.I
)
_AS_OF = re.compile(
    r"Schedule of Investments\W{0,20}(?:\(Unaudited\)\W{0,5})?(?:as of|at)?\s*"
    r"(?P<date>(January|February|March|April|May|June|July|August|September|October|November|December)"
    r"\s+\d{1,2},\s+\d{4})",
    re.I,
)


@dataclass
class ScheduleRow:
    row_no: int
    section: str | None
    subsection: str | None
    region: str | None
    peril: str | None
    raw_text: str
    description: str
    deal_name: str
    class_: str | None
    coupon: Coupon
    current_rate_pct: float | None
    maturity_date: date | None
    currency: str
    units: str  # PRINCIPAL | SHARES
    principal: float | None
    fair_value: float | None
    cost: float | None
    acquisition_date: date | None
    acquisition_date_last: date | None
    footnotes: str

    @property
    def is_event_linked(self) -> bool:
        return self.section == ELB


@dataclass
class ScheduleResult:
    as_of: date | None
    rows: list[ScheduleRow] = field(default_factory=list)
    section_totals: dict[str, float] = field(default_factory=dict)
    section_pct_nav: dict[str, float] = field(default_factory=dict)
    total_investments: float | None = None
    net_assets: float | None = None
    issues: list[tuple[str, str]] = field(default_factory=list)  # (raw_text, issue)
    unknown_labels: list[str] = field(default_factory=list)

    def event_linked(self) -> list[ScheduleRow]:
        return [r for r in self.rows if r.is_event_linked]


# ---- table rows ------------------------------------------------------------------------------------
def _soup(html: bytes | str | BeautifulSoup) -> BeautifulSoup:
    return html if isinstance(html, BeautifulSoup) else BeautifulSoup(html, "lxml")


def extract_rows(html: bytes | str | BeautifulSoup) -> list[list[str]]:
    soup = _soup(html)
    rows: list[list[str]] = []
    for tr in soup.find_all("tr"):
        cells = [clean_text(td.get_text(" ", strip=True)) for td in tr.find_all(["td", "th"])]
        cells = [c for c in cells if c]
        if cells:
            rows.append(cells)
    return rows


def find_as_of(html: bytes | str | BeautifulSoup) -> date | None:
    text = _soup(html).get_text(" ", strip=True)
    m = _AS_OF.search(clean_text(text))
    return datetime.strptime(m.group("date"), "%B %d, %Y").date() if m else None


def _parse_number(token: str) -> float | None:
    if token in ("—", "–", "-"):
        return 0.0
    neg = token.startswith("(")
    value = float(token.strip("()").replace(",", ""))
    return -value if neg else value


def split_cells(cells: list[str]) -> tuple[list[str], list[float], str | None]:
    """Separate text cells from number cells.

    Returns (texts, numbers, currency marker of the first number): ``"USD"`` for ``$``, an ISO code such
    as ``"EUR"``, or ``None`` when the first number has no marker (the schedule prints the currency only
    where it changes, so ``None`` means "same as the row above").
    """
    texts: list[str] = []
    numbers: list[float] = []
    currency: str | None = None
    for cell in cells:
        if _CUR_ONLY.match(cell):
            if not numbers and currency is None:
                currency = "USD" if cell == "$" else cell
            continue
        m = _NUM_CELL.match(cell)
        if m and (texts or numbers or m.group("num") not in ("-",)):
            if not numbers and currency is None and (m.group("cur") or cell.startswith("$")):
                currency = m.group("cur") or "USD"
            numbers.append(_parse_number(m.group("num")))
        else:
            texts.append(cell)
    return texts, numbers, currency


def _parse_date(text: str | None) -> date | None:
    return datetime.strptime(text, "%m/%d/%Y").date() if text else None


def _money(text: str | None) -> float | None:
    if text is None:
        return None
    return 0.0 if text in ("—", "-") else float(text.replace(",", ""))


# ---- holding text ----------------------------------------------------------------------------------
def parse_holding_text(text: str) -> dict:
    """Split a holding description into name, coupon, maturity, footnotes, cost and acquisition dates."""
    work = _BROKEN_YEAR.sub(lambda m: m.group(1) + m.group(2).replace(" ", ""), text)
    out: dict = {"cost": None, "acquisition_date": None, "acquisition_date_last": None}
    for pattern in (_COST_A, _COST_B):
        m = pattern.search(work)
        if m:
            out["cost"] = _money(m.group("cost"))
            out["acquisition_date"] = _parse_date(m.group("acq"))
            out["acquisition_date_last"] = _parse_date(m.groupdict().get("acq2"))
            work = work[: m.start()] + " " + work[m.end() :]
            break
    out["footnotes"] = "".join(f"({f})" for f in _FOOTNOTE.findall(work))
    work = clean_text(_FOOTNOTE.sub(" ", work))

    cut = len(work)
    coupon_text = None
    current_rate = None
    maturity = None
    after = 0
    fc = _FLOAT_COUPON.search(work)
    if fc:
        coupon_text = fc.group("coupon")
        cut = fc.start()
        after = fc.end()
        cr = _CUR_RATE.search(work[: fc.start() + 1])
        if cr:
            current_rate = float(cr.group("rate"))
            cut = min(cut, cr.start())
    else:
        fx = _FIXED.search(work)
        if fx:
            coupon_text = f"{fx.group('rate')}%"
            cut = fx.start()
            after = fx.end()
    md = _ANY_DATE.search(work, after)
    if md:
        maturity = _parse_date(md.group(0))
        cut = min(cut, md.start())
    name = work[:cut].strip(" ,;")
    deal, cls = split_class(name)
    out.update(
        description=name,
        deal_name=deal,
        class_=cls,
        coupon=parse_coupon(coupon_text),
        current_rate_pct=current_rate,
        maturity_date=maturity,
    )
    return out


# ---- state machine ---------------------------------------------------------------------------------
def _start_index(rows: list[list[str]]) -> int | None:
    for i, cells in enumerate(rows):
        m = _HEADER.match(cells[0])
        if len(cells) == 1 and m and m.group("label").strip().upper().replace("-", " ") == ELB:
            return i
    return None


def _total_label(text: str) -> str:
    label = re.sub(r"\(\s*\$?\s*Cost.*$|\(\s*\$[\d,]+\s*\)|\s*[-–—]\s*[\d.]+%.*$", "", text, flags=re.I)
    return clean_text(label).upper().removeprefix("TOTAL ").strip()


def classify_label(label: str) -> str:
    """Return ``section`` / ``subsection`` / ``region`` / ``peril`` / ``unknown`` for a header label."""
    key = re.sub(r"\s*\([a-z0-9]{1,2}\)\s*", " ", label).strip().upper()
    if key in SECTIONS:
        return "section"
    if key in SUBSECTIONS:
        return "subsection"
    if key in PERILS:
        return "peril"
    if key in REGIONS:
        return "region"
    return "unknown"


def parse_schedule(html: bytes | str) -> ScheduleResult:
    soup = _soup(html)
    rows = extract_rows(soup)
    result = ScheduleResult(as_of=find_as_of(soup))
    start = _start_index(rows)
    if start is None:
        result.issues.append(("", "no EVENT LINKED BONDS section found"))
        return result

    state = {
        "section": None,
        "subsection": None,
        "region": None,
        "peril": None,
        "units": "PRINCIPAL",
        "currency": "USD",  # carried forward: the schedule prints a currency only where it changes
    }
    pending_text: list[str] = []
    pending_nums: list[float] = []
    pending_cur: list[str | None] = [None]
    pending_total: list[str | None] = [None]
    after_total_investments = False

    def flush() -> None:
        if pending_text and pending_nums:
            if pending_cur[0]:
                state["currency"] = pending_cur[0]
            _emit(result, state, " ".join(pending_text), pending_nums, state["currency"])
        elif pending_text:
            result.issues.append((" ".join(pending_text), "holding text without numbers"))
        pending_text.clear()
        pending_nums.clear()
        pending_cur[0] = None

    for cells in rows[start:]:
        first = cells[0]
        texts, nums, cur = split_cells(cells)

        if pending_total[0] is not None and not texts and nums:  # TOTAL label and value on separate rows
            _record_total(result, pending_total[0], nums[-1])
            pending_total[0] = None
            continue

        if any(_BOILERPLATE.match(c) for c in cells):
            continue

        if all(_COLUMN_HEADER.match(c) for c in cells):
            flush()
            state["units"] = "SHARES" if cells[0].upper() in ("SHARES", "UNITS") else "PRINCIPAL"
            state["currency"] = "USD"
            continue

        if after_total_investments and not first.upper().startswith("TOTAL NET ASSETS"):
            continue  # "Other assets in excess of liabilities" and similar lines: not holdings

        missing_total_word = (
            texts and nums and "COST" in first.upper() and _total_label(first) in _TOTALLABLES
        )
        if first.upper().startswith("TOTAL") or missing_total_word:
            flush()
            if first.upper().startswith("TOTAL NET ASSETS"):
                result.net_assets = nums[-1] if nums else None
                break
            label = _total_label(first)
            after_total_investments = label.startswith("INVESTMENTS")
            _close(state, label)
            if nums:
                _record_total(result, label, nums[-1])
            else:
                pending_total[0] = label
            continue

        header = _HEADER.match(first) if len(cells) == 1 else None
        if header and len(header.group("label")) <= 60:
            label = clean_text(header.group("label"))
            kind = classify_label(label)
            if kind == "unknown" and (label.isupper() or "," in label or len(label) > 40):
                kind = "section" if label.isupper() else "text"
            if kind != "text":
                flush()
                _apply_header(result, state, label, kind, first)
                continue

        if not texts and nums:
            if pending_text and not pending_nums:
                pending_nums.extend(nums)
                pending_cur[0] = pending_cur[0] or cur
            else:
                flush()  # subtotal row
            continue

        if texts and pending_nums and not nums and _CONTINUATION.match(texts[0]):
            pending_text.extend(texts)  # terms row after a name row that already carried the numbers
            continue
        if texts and pending_nums:
            flush()
        pending_text.extend(texts)
        pending_nums.extend(nums)
        pending_cur[0] = pending_cur[0] or cur
    flush()
    return result


def _close(state: dict, label: str) -> None:
    """A TOTAL row ends its section or subsection, so later headers cannot inherit it."""
    if state["subsection"] and label.rstrip("S") == state["subsection"].rstrip("S"):
        state.update(subsection=None, region=None, peril=None)
        if state["section"] == state.get("_promoted"):
            state.update(section=None, _promoted=None)
    elif state["section"] and label.rstrip("S") == state["section"].rstrip("S"):
        state.update(section=None, subsection=None, region=None, peril=None, _promoted=None)


def _record_total(result: ScheduleResult, label: str, value: float) -> None:
    if label.startswith("INVESTMENTS"):
        result.total_investments = value
    else:
        result.section_totals[label] = value


def _apply_header(result: ScheduleResult, state: dict, label: str, kind: str, raw: str) -> None:
    upper = re.sub(r"\s*\([a-z0-9]{1,2}\)\s*", " ", label).strip().upper()
    if kind == "section":
        state.update(section=upper, subsection=None, region=None, peril=None, _promoted=None)
        pct = re.search(r"([\d.]+)%", raw)
        if pct and "(continued)" not in raw.lower():
            result.section_pct_nav.setdefault(upper, float(pct.group(1)))
    elif kind == "subsection":
        if state["section"] is None:  # e.g. PARTICIPATION NOTES as a top-level block (2019-2021)
            state.update(section=upper, _promoted=upper)
        state.update(subsection=upper, region=None, peril=None)
    elif kind == "region":
        state.update(region=upper.title() if upper != "UNITED STATES" else "United States", peril=None)
    elif kind == "peril":
        state["peril"] = label.split(" (")[0].strip().title() if "/" not in label else label.strip()
    else:
        # Unknown title-case label: treat as a region when no region is set yet in this block, else a peril.
        result.unknown_labels.append(label)
        if state["region"] is None or state["peril"] is not None:
            state.update(region=label, peril=None)
        else:
            state["peril"] = label


def _emit(result: ScheduleResult, state: dict, text: str, nums: list[float], currency: str) -> None:
    parsed = parse_holding_text(text)
    if len(nums) >= 2:
        principal, value = nums[-2], nums[-1]
        if len(nums) > 2:
            result.issues.append((text, f"more than two numbers {nums}; used the last two"))
    else:
        principal, value = None, nums[0]
    result.rows.append(
        ScheduleRow(
            row_no=len(result.rows) + 1,
            section=state["section"],
            subsection=state["subsection"],
            region=state["region"],
            peril=state["peril"],
            raw_text=text,
            currency=currency,
            units=state["units"],
            principal=principal,
            fair_value=value,
            **parsed,
        )
    )
