"""Check every local link in the built site: href and src targets exist, and #anchors exist on their page.

External links (http, https, mailto) are listed but not fetched: the check runs offline, and SEC links are
built from accession numbers by a fixed rule (``build.EDGAR_FILING``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []
        self.ids: set[str] = set()

    def handle_starttag(self, tag, attrs):
        for k, v in attrs:
            if k in ("href", "src") and v is not None:
                self.links.append(v)
            if k == "id" and v:
                self.ids.add(v)


@dataclass
class Report:
    pages: int = 0
    local: int = 0
    external: set[str] = field(default_factory=set)
    broken: list[tuple[str, str]] = field(default_factory=list)


def check(site: Path) -> Report:
    site = Path(site).resolve()
    parsed: dict[Path, _Links] = {}
    for page in site.rglob("*.html"):
        p = _Links()
        p.feed(page.read_text(encoding="utf-8"))
        parsed[page.resolve()] = p
    rep = Report(pages=len(parsed))
    for page, p in parsed.items():
        for link in p.links:
            u = urlsplit(link)
            if u.scheme in ("http", "https", "mailto"):
                rep.external.add(link)
                continue
            if u.scheme or link.startswith("//"):
                rep.broken.append((str(page.relative_to(site)), link))
                continue
            target = (page.parent / unquote(u.path)).resolve() if u.path else page
            rep.local += 1
            if not target.is_file() or site not in target.parents:  # missing, or outside the site
                rep.broken.append((str(page.relative_to(site)), link))
                continue
            if u.fragment and target.suffix == ".html":
                ids = parsed[target].ids if target in parsed else set()
                if u.fragment not in ids:
                    rep.broken.append((str(page.relative_to(site)), link))
    # links built in JavaScript: bonds/<key>.html and funds/<key>.html for every key in the JSON indexes
    for name, folder in (("bonds.json", "bonds"), ("search.json", None)):
        path = site / name
        if not path.is_file():
            continue
        import json

        for item in json.loads(path.read_text(encoding="utf-8")):
            sub = folder or ("bonds" if item.get("t") == "bond" else "funds")
            rep.local += 1
            if not (site / sub / f"{item['k']}.html").is_file():
                rep.broken.append((name, f"{sub}/{item['k']}.html"))
    return rep


def summary(rep: Report) -> str:
    lines = [
        f"{rep.pages} pages, {rep.local} local links checked, {len(rep.broken)} broken, "
        f"{len(rep.external)} distinct external links (not fetched)"
    ]
    lines += [f"  broken: {page} -> {link}" for page, link in rep.broken[:50]]
    hosts = sorted({re.sub(r"^https?://([^/]+).*", r"\1", u) for u in rep.external})
    lines.append(f"  external hosts: {', '.join(hosts)}")
    return "\n".join(lines)
