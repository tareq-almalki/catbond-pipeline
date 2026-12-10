"""Canonical deal / class naming.

Schedules and the N-PORT XML spell the same bond differently across years, e.g.
``Phoenician Re Ltd. 2020-1 Class A`` vs ``Phoenician Re 2020-1 Class A``,
``IBRD CAR 118-Class A`` vs ``IBRD CAR 118 Class A``,
``Bowline 2018-1 Class A`` vs ``Bowline Re 2018-1 Class A``.
``name_key`` maps all of these to one comparable string.
"""

from __future__ import annotations

import re

_LEGAL = {"LTD", "LIMITED", "DAC", "PLC", "INC", "LLC", "SPC", "PCC", "CORP", "CO", "THE", "SA"}
_DROP = {"CLASS", "RE", "REINSURANCE", "SERIES", "NOTES", "NOTE"}
_CLASS = re.compile(r"^(?P<deal>.*?)[\s-]+Class\s+(?P<cls>[A-Za-z0-9][A-Za-z0-9-]*)\s*$", re.I)

_C1 = str.maketrans(
    {
        "\x91": "'",
        "\x92": "'",
        "\x93": '"',
        "\x94": '"',
        "\x96": "-",
        "\x97": "—",
        "\xa0": " ",
        "\u200b": "",
        "–": "-",
        "’": "'",
    }
)


def clean_text(text: str) -> str:
    """Fix cp1252 characters mis-decoded as C1 controls, normalise spaces."""
    return " ".join(text.translate(_C1).split())


def split_class(name: str) -> tuple[str, str | None]:
    """``'Acorn Re 2018-1 Class A'`` -> ``('Acorn Re 2018-1', 'A')``; no ``Class`` -> ``(name, None)``."""
    name = clean_text(name).rstrip(",")
    m = _CLASS.match(name)
    if m:
        return m.group("deal").strip(" ,-"), m.group("cls").upper()
    return name, None


def name_key(name: str | None) -> str:
    """Upper-case token string with punctuation, legal suffixes and filler words removed."""
    if not name:
        return ""
    text = clean_text(name).upper().replace("&", " AND ")
    text = re.sub(r"(\d)-CLASS", r"\1 CLASS", text)
    text = re.sub(r"[^A-Z0-9\- ]+", " ", text)
    tokens = [t.strip("-") for t in text.split()]
    return " ".join(t for t in tokens if t and t not in _LEGAL and t not in _DROP)
