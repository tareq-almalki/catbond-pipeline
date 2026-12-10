"""Join HTML schedule rows to N-PORT XML holdings for one period.

Match tiers, strongest first (greedy one-to-one assignment by score):

* ``exact``      value within $1.50 (HTML rounds to dollars) **and** principal/shares equal (±1)
* ``value_name`` value within 0.5% and name similarity ≥ 90
* ``bal_name``   principal/shares equal (±1) and name similarity ≥ 80 (values differ, e.g. later revaluation)
* ``fuzzy``      name similarity ≥ 95
* ``value_name`` value within 0.5% and name similarity 75-90 (weaker than a near-identical name)
* ``fuzzy``      name similarity ≥ 88

Similarity is the rapidfuzz token-set ratio on normalised names. Non-exact tiers never pair two rows
whose share classes differ (``Class 3`` vs ``Class 13``).

Rows left over on either side are returned as issues; nothing is dropped.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from rapidfuzz import fuzz, process

from catbond.normalize.names import name_key, split_class
from catbond.parse.nport_xml import NportHolding
from catbond.parse.schedule_html import ScheduleRow

VALUE_ABS_TOL = 1.5
VALUE_REL_TOL = 0.005
BAL_TOL = 1.0


@dataclass
class Match:
    html: ScheduleRow | None
    xml: NportHolding | None
    method: str  # exact | value_name | bal_name | fuzzy | html_only | xml_only
    score: float | None  # name similarity 0-100 for matched pairs


def _close(a: float | None, b: float | None, abs_tol: float, rel_tol: float = 0.0) -> bool:
    if a is None or b is None:
        return False
    return abs(a - b) <= max(abs_tol, rel_tol * max(abs(a), abs(b)))


def _xml_name(x: NportHolding) -> str:
    return name_key(x.title or x.name)


def reconcile(html_rows: list[ScheduleRow], xml_rows: list[NportHolding]) -> list[Match]:
    if not html_rows or not xml_rows:
        return [Match(h, None, "html_only", None) for h in html_rows] + [
            Match(None, x, "xml_only", None) for x in xml_rows
        ]
    h_names = [name_key(h.description) for h in html_rows]
    x_names = [_xml_name(x) for x in xml_rows]
    x_alt = [name_key(x.name) for x in xml_rows]
    sim = np.maximum(
        process.cdist(h_names, x_names, scorer=fuzz.token_set_ratio),
        process.cdist(h_names, x_alt, scorer=fuzz.token_set_ratio),
    )

    h_cls = [split_class(h.description)[1] for h in html_rows]
    x_cls = [split_class(x.title or x.name)[1] for x in xml_rows]
    candidates: list[tuple[float, int, int, str]] = []
    for i, h in enumerate(html_rows):
        for j, x in enumerate(xml_rows):
            s = float(sim[i, j])
            val_exact = _close(h.fair_value, x.value_usd, VALUE_ABS_TOL)
            bal_eq = _close(h.principal, x.balance, BAL_TOL)
            if val_exact and bal_eq:
                candidates.append((400 + s, i, j, "exact"))
                continue
            if h_cls[i] and x_cls[j] and h_cls[i] != x_cls[j]:
                continue
            val_close = _close(h.fair_value, x.value_usd, VALUE_ABS_TOL, VALUE_REL_TOL)
            if val_close and s >= 90:
                candidates.append((300 + s, i, j, "value_name"))
            elif bal_eq and s >= 80:
                candidates.append((250 + s, i, j, "bal_name"))
            elif s >= 95:
                candidates.append((200 + s, i, j, "fuzzy"))
            elif val_close and s >= 75:
                candidates.append((100 + s, i, j, "value_name"))
            elif s >= 88:
                candidates.append((s, i, j, "fuzzy"))
    candidates.sort(key=lambda c: -c[0])

    used_h: set[int] = set()
    used_x: set[int] = set()
    matches: list[Match] = []
    for _, i, j, method in candidates:
        if i in used_h or j in used_x:
            continue
        used_h.add(i)
        used_x.add(j)
        matches.append(Match(html_rows[i], xml_rows[j], method, float(sim[i, j])))
    matches += [Match(h, None, "html_only", None) for i, h in enumerate(html_rows) if i not in used_h]
    matches += [Match(None, x, "xml_only", None) for j, x in enumerate(xml_rows) if j not in used_x]
    return matches
