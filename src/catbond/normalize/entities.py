"""Stable ``bond_id`` across filings.

``bond_id`` = CUSIP when the XML carries a valid one (check digit verified), else ISIN (check digit
verified), else ``H`` + 12 hex characters of SHA-1 over ``name_key|maturity``. Rows without
identifiers (schedule-only rows, the 2019-07-31 period) are mapped through ``bond_alias``: the
normalised name + maturity seen in reconciled periods points to the identifier-based ``bond_id``.
"""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from datetime import date

from catbond.normalize.names import name_key


def _char_value(ch: str) -> int:
    if ch.isdigit():
        return int(ch)
    if ch.isalpha():
        return ord(ch.upper()) - ord("A") + 10
    return {"*": 36, "@": 37, "#": 38}[ch]


def valid_cusip(cusip: str | None) -> bool:
    if not cusip or len(cusip) != 9 or not cusip[8].isdigit():
        return False
    try:
        total = 0
        for i, ch in enumerate(cusip[:8]):
            v = _char_value(ch) * (2 if i % 2 else 1)
            total += v // 10 + v % 10
    except KeyError:
        return False
    return (10 - total % 10) % 10 == int(cusip[8]) and cusip != "000000000"


def valid_isin(isin: str | None) -> bool:
    if not isin or len(isin) != 12 or not isin[:2].isalpha() or not isin[-1].isdigit():
        return False
    try:
        digits = "".join(str(_char_value(ch)) for ch in isin)
    except KeyError:
        return False
    total = 0
    for i, d in enumerate(reversed(digits)):
        n = int(d) * (2 if i % 2 else 1)
        total += n // 10 + n % 10
    return total % 10 == 0


def alias_key(description: str, maturity: date | None) -> str:
    return f"{name_key(description)}|{maturity.isoformat() if maturity else ''}"


def hash_id(description: str, maturity: date | None) -> str:
    return "H" + hashlib.sha1(alias_key(description, maturity).encode("utf-8")).hexdigest()[:12]


def bond_id_for(cusip: str | None, isin: str | None, description: str, maturity: date | None) -> str:
    if valid_cusip(cusip):
        return cusip  # type: ignore[return-value]
    if valid_isin(isin):
        return isin  # type: ignore[return-value]
    return hash_id(description, maturity)


class AliasResolver:
    """Maps names seen in reconciled periods to their identifier-based ``bond_id``."""

    def __init__(self) -> None:
        self._by_alias: dict[str, Counter] = defaultdict(Counter)
        self._by_name: dict[str, set[str]] = defaultdict(set)

    def add(self, description: str, maturity: date | None, bond_id: str) -> None:
        self._by_alias[alias_key(description, maturity)][bond_id] += 1
        self._by_name[name_key(description)].add(bond_id)

    def resolve(self, description: str, maturity: date | None) -> tuple[str | None, str]:
        """(bond_id, how): how is ``alias`` (name + maturity), ``name`` (unique name) or ``none``."""
        hits = self._by_alias.get(alias_key(description, maturity))
        if hits:
            return hits.most_common(1)[0][0], "alias"
        ids = self._by_name.get(name_key(description), set())
        if len(ids) == 1:
            return next(iter(ids)), "name"
        return None, "none"

    def aliases(self) -> list[tuple[str, str, int]]:
        return [(k, bid, n) for k, c in self._by_alias.items() for bid, n in c.items()]
