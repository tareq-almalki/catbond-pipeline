"""Judge a screener precision sample: filing evidence first, then the results of a hand review.

    python scripts/judge_screener_sample.py output/market/screener_sample_all_v5.csv \
        data/reference/screener_precision_sample_all_v5.csv

Judgement, in order:
1. HAND_REVIEWED: rows the filing evidence left unsure, settled by a second review that read one public
   page per issuer by hand (cited in the reason). These settle sample rows only; they never feed the
   screener, which uses filing fields and the T-bill series alone.
2. ``not``: an operating company whose name abbreviates something else as "RE" (real estate, resources,
   resorts) or contains "PCC", or a reinsurer's own corporate debt; listed by hand in OPERATING_COMPANIES.
3. ``catbond``: the same special-purpose vehicle (name stem such as "polestar re" or "residential
   reinsurance") appears among the bonds Stone Ridge files under EVENT LINKED BONDS (v1 warehouse); or
   another fund whose name says it holds cat bonds holds the same security (``dedicated_holders``); or
   the sampled holding's own fund is such a fund. Stems keep a Roman numeral after "Re", so "Kilimanjaro
   II Re" and "Kilimanjaro III Re" stay different vehicles. Since screener v3, a row the rules flag only
   because a cat bond fund holds it (R7 without R1) is not judged by cat bond funds' holdings: that is
   the rule under test, so such a row needs a Stone Ridge stem or the hand review.
4. ``unsure``: none of the above.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import duckdb
import pandas as pd

from catbond import config
from catbond.market.screen import DEDICATED_FUND

BY_SCRIPT = "Claude, from filing fields and v1 (script)"
BY_REVIEW = "second review requested by the repo owner (one public page per issuer, read by hand)"

BY_V4 = "Claude, from Stone Ridge's filings or a web search of public sources (v4 and v5 reviews)"

# issuer pattern -> (judgement, reason with its source)
HAND_REVIEWED = {
    r"quercus ii re": (
        "catbond",
        "Quercus II Re DAC Class A: Groupama's French convective storm indemnity cat bond "
        "(https://www.artemis.bm/deal-directory/quercus-ii-re-dac/); the filing agrees: EUR floating at "
        "13.32%. Its 2031 maturity is probably the final legal maturity, as PIMCO also reports 2031 for "
        "Quercus Re DAC where Stone Ridge reports 2027",
    ),
    # v3 sample: the two issuers flagged only through R7 (held by cat bond funds)
    r"atlas capital dac": (
        "catbond",
        "Atlas Capital DAC Series 2024-1: SCOR's catastrophe bond for US named storm and US and Canada "
        "earthquake, aggregate index trigger, USD 175m, risk period 1 June 2024 to 31 May 2027, issued "
        "by an Irish vehicle created for the Series 2023-1 cat bond (SCOR press release, 30 May 2024, "
        "https://www.scor.com/en/press-release/scor-successfully-sponsors-new-catastrophe-bond-atlas-"
        "capital-dac-series-2024-1); the filing agrees: Irish issuer, floating 12.6 points over the "
        "T-bill, maturing 2027-06-08",
    ),
    r"marlon ltd": (
        "catbond",
        "Marlon Ltd. (Series 2024-1): Gallatin Point Capital LLC's Florida named storm catastrophe "
        "bond, USD 150m, May 2024, in the transaction recap of Artemis's Catastrophe Bond & ILS Market "
        "Report Q2 2024 (p. 4; its Class A notes had an expected loss of 0.65%, p. 14), "
        "https://www.applebyglobal.com/wp-content/uploads/catastrophe-bond-ils-market-report-q2-2024.pdf "
        "(the deal-directory page refused automated reading); the filing agrees: Bermuda issuer, "
        "floating about 7 points over the T-bill",
    ),
}
# v4 and v5 samples: cat bonds the filing evidence left unsure
V4_REVIEWED = {
    r"hexagon reinsurance dac": "Hexagon Reinsurance DAC 2017-1: Covea's windstorm cat bond, EUR 90m, "
    "four years from 1 January 2018 (Willis Towers Watson release, December 2017, "
    "https://investors.wtwco.com/node/16786/pdf)",
    # keyed on the two ISINs: an ordinary World Bank note must not inherit this verdict
    r"\| (xs1761694949|xs1641101172)$": "a World Bank cat bond that Stone Ridge's schedules print under "
    "EVENT LINKED BONDS (same ISIN): XS1761694949 is IBRD CAR 116 (Chile earthquake, World Bank, "
    "February 2018), "
    "XS1641101172 is IBRD CAR 111",
    r"\| xs1761706891$": "IBRD CAR 119 Class B (Mexico earthquake, World Bank, February 2018), which "
    "Stone Ridge Trust's shareholder reports print under EVENT LINKED BONDS (accession 0001193125-18-213711)",
    r"frontline re": "Frontline Re 2018-1: Stone Ridge Trust's shareholder reports print Class A of the "
    "same deal under EVENT LINKED BONDS (accession 0001133228-25-000399)",
    r"meadows ltd": "Meadows Ltd. 2025-1: One William Street's US named storm bond, USD 135m, November 2025 "
    "(Bermuda Stock Exchange listing notice, https://www.bsx.com/article/1100806188; Artemis deal directory)",
    r"vitality re x\b": "Vitality Re X 2019: Aetna's health insurance-linked notes (CVS Health announcement, "
    "https://insurancenewsnet.com/oarticle/cvs-health-announces-transaction-with-vitality-re-x); Stone Ridge "
    "files Vitality Re notes under EVENT LINKED BONDS",
}
OPERATING_COMPANIES = {
    r"anywhere re|anywhere real estate|realogy": "Anywhere Real Estate Group (real estate company bonds)",
    r"canadian nat": "Canadian Natural Resources (oil and gas company bonds)",
    r"comstock": "Comstock Resources (oil and gas company bonds)",
    r"host hotels": "Host Hotels & Resorts (REIT bonds)",
    r"rexford": "Rexford Industrial Realty (REIT bonds)",
    r"reinsurance gr": "Reinsurance Group of America (reinsurer's own corporate bonds)",
    r"pcc global": "PCC Global plc: Paragon Customer Communications' 8.25% EUR senior secured notes due "
    "2030, ISIN XS3200021502 (issuer's offering release, found in the second review); the filing "
    "agrees: fixed 8.25%, EUR, 2030-11-15, held by ten high-yield funds",
}
ROMAN = {"i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii", "xvi", "xvii"}


def stem(name: str) -> str | None:
    """Vehicle stem: words up to "re" (plus a Roman numeral), "reinsurance", or "pcc"."""
    words = re.findall(r"[a-z0-9]+", (name or "").lower())
    words = ["re" if w == "reinsurance" else w for w in words]  # "Residential Reinsurance" = "Residential Re"
    for key in ("re", "pcc"):
        if key in words:
            i = words.index(key)
            out = words[: i + 1]
            if key == "re" and i + 1 < len(words) and words[i + 1] in ROMAN:
                out.append(words[i + 1])
            return " ".join(out)
    return None


def v1_stems(v1_path: Path) -> dict[str, str]:
    con = duckdb.connect(str(v1_path), read_only=True)
    rows = con.execute(
        "SELECT DISTINCT COALESCE(deal_name, description) FROM bonds WHERE section = 'EVENT LINKED BONDS'"
    ).fetchall()
    out: dict[str, str] = {}
    for (name,) in rows:
        s = stem(name)
        if s:
            out.setdefault(s, name)
    return out


def r7_only(rules: str) -> bool:
    """Flagged because a cat bond fund holds it, not for its name (screener v3's R7 without R1)."""
    words = str(rules).split()
    return "R7" in words and "R1" not in words


def judge(row, known: dict[str, str]) -> tuple[str, str, str]:
    text = f"{row.issuer_name} | {row.issuer_title}".lower()
    for pattern, (verdict, why) in HAND_REVIEWED.items():
        if re.search(pattern, text):
            return verdict, why, BY_REVIEW
    for pattern, why in V4_REVIEWED.items():
        if re.search(pattern, f"{text} | {row.isin}".lower()):
            return "catbond", why, BY_V4
    for pattern, why in OPERATING_COMPANIES.items():
        if re.search(pattern, text):
            return "not", why, BY_SCRIPT
    for name in (row.issuer_title, row.issuer_name):
        s = stem(name)
        if s and s in known:
            return "catbond", f"same vehicle as Stone Ridge event-linked bond {known[s]!r}", BY_SCRIPT
    if r7_only(row.rules):
        why = (
            "flagged only because cat bond funds hold it (R7), which is the evidence under test; not in "
            f"Stone Ridge's list (held by: {row.dedicated_holders})"
        )
        return "unsure", why, BY_SCRIPT
    if isinstance(row.dedicated_holders, str) and row.dedicated_holders.strip():
        return "catbond", f"same security held by {row.dedicated_holders}", BY_SCRIPT
    if re.search(DEDICATED_FUND, str(row.fund_name)):
        return "catbond", f"held by {row.fund_name}, a fund whose name says it holds cat bonds", BY_SCRIPT
    why = "vehicle-style name; not in Stone Ridge's list and no fund named for cat bonds holds it"
    return "unsure", why, BY_SCRIPT


def main(src: str, dst: str) -> None:
    df = pd.read_csv(src)
    known = v1_stems(config.WAREHOUSE_PATH)
    judged = [judge(r, known) for r in df.itertuples()]
    df["judgement"] = [j for j, _, _ in judged]
    df["judged_why"] = [w for _, w, _ in judged]
    df["judged_by"] = [b for _, _, b in judged]
    df.to_csv(dst, index=False)
    print(df.judgement.value_counts().to_string())
    print(df.groupby(["confidence", "judgement"]).size().to_string())
    print(df.groupby(["judged_by", "judgement"]).size().to_string())


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
