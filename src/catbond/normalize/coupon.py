"""Parse coupon terms such as ``3 Month Libor USD + 2.750%`` into an index code and a spread in bps.

Variants seen in the schedules (2019-2026):

* ``3 Month Libor USD + 2.750%``, ``6 Month Libor USD + 5.310%``
* ``T-Bill 3 Month + 8.300%``, ``T-Bill 3 month + 6.750%``
* ``3 Month Euribor + 4.760%``, ``3 Month EURIBOR + 6.50%``
* ``SOFR + 5.315%``
* ``CORRA + 2.90%`` (Canadian dollar bonds)
* fixed / zero coupons: ``0.000%``
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_INDEX_BASES: list[tuple[str, str]] = [
    (r"euribor", "EURIBOR"),
    (r"libor", "LIBOR"),
    (r"\btsfr", "TERM_SOFR"),
    (r"\bsofr\b|secured overnight", "SOFR"),
    (r"\bcorra\b", "CORRA"),
    (r"\bsonia\b", "SONIA"),
    (r"t-?\s?bill|treasury\s+bill", "TBILL"),
    (r"money\s+market", "MMF"),
]
_TENOR = re.compile(r"(\d+)\s*-?\s*month|tsfr(\d+)m", re.I)
_SPREAD = re.compile(r"\+\s*(-?\d+(?:\.\d+)?)\s*%?")
_FIXED = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*%\s*$")


@dataclass(frozen=True)
class Coupon:
    raw: str | None
    index: str | None  # e.g. TBILL_3M, LIBOR_3M, EURIBOR_3M, SOFR, CORRA, FIXED
    spread_bps: float | None  # margin over the index; None for fixed coupons
    fixed_rate_pct: float | None = None

    @property
    def parsed(self) -> bool:
        return self.index is not None and (self.spread_bps is not None or self.index == "FIXED")


def parse_coupon(text: str | None) -> Coupon:
    """Parse the coupon text found inside the parentheses of a schedule line."""
    if not text or not text.strip():
        return Coupon(raw=text, index=None, spread_bps=None)
    raw = " ".join(text.split())
    fixed = _FIXED.match(raw)
    if fixed:
        return Coupon(raw=raw, index="FIXED", spread_bps=None, fixed_rate_pct=float(fixed.group(1)))

    lower = raw.lower()
    base = next((code for pattern, code in _INDEX_BASES if re.search(pattern, lower)), None)
    tenor = _TENOR.search(raw)
    index = None
    if base:
        index = f"{base}_{tenor.group(1) or tenor.group(2)}M" if tenor else base
    spread = _SPREAD.search(raw)
    spread_bps = round(float(spread.group(1)) * 100, 4) if spread else None
    if spread is None and base is not None:
        # "(3 Month US Treasury Bill Rate)": the coupon is the index flat, i.e. a zero margin.
        spread_bps = 0.0
    return Coupon(raw=raw, index=index, spread_bps=spread_bps)
