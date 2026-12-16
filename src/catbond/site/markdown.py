"""A small Markdown-to-HTML converter for METHODOLOGY.md on the site's methodology page.

Covers what METHODOLOGY.md uses: ATX headings, paragraphs, bullet and numbered lists (one nesting level by
indentation), pipe tables, fenced code, **bold**, *italic*, `code` and [links](url). Text is HTML-escaped
first, so the file cannot inject markup.
"""

from __future__ import annotations

import re
from html import escape


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _attr(url: str) -> str:
    """A URL already escaped with ``quote=False``, made safe inside a double-quoted attribute."""
    return url.replace('"', "&quot;").replace("'", "&#x27;")


def inline(text: str) -> str:
    out, parts = [], re.split(r"(`[^`]+`)", text)
    for part in parts:
        if part.startswith("`") and part.endswith("`") and len(part) > 1:
            out.append(f"<code>{escape(part[1:-1])}</code>")
            continue
        s = escape(part, quote=False)
        s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"(?<![*\w])\*(?!\s)(.+?)(?<!\s)\*(?![*\w])", r"<em>\1</em>", s)
        s = re.sub(
            r"\[([^\]]+)\]\((https?://[^)\s]+|#[\w-]+)\)",
            lambda m: f'<a href="{_attr(m.group(2))}">{m.group(1)}</a>',
            s,
        )
        out.append(s)
    return "".join(out)


def _table(rows: list[str]) -> str:
    cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows]
    head, body = cells[0], [r for r in cells[2:]]
    th = "".join(f"<th>{inline(c)}</th>" for c in head)
    trs = "".join("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>" for r in body)
    table = f'<table class="tbl"><thead><tr>{th}</tr></thead><tbody>{trs}</tbody></table>'
    return f'<div class="scroll">{table}</div>'


def to_html(md: str) -> tuple[str, list[tuple[int, str, str]]]:
    """HTML and the table of contents: (level, anchor, title) for each ## and ### heading."""
    lines = md.splitlines()
    html, toc, para, i = [], [], [], 0

    def flush() -> None:
        if para:
            html.append(f"<p>{inline(' '.join(x.strip() for x in para))}</p>")
            para.clear()

    while i < len(lines):
        line = lines[i]
        if line.startswith("```"):
            flush()
            j = i + 1
            while j < len(lines) and not lines[j].startswith("```"):
                j += 1
            html.append(f"<pre><code>{escape(chr(10).join(lines[i + 1 : j]))}</code></pre>")
            i = j + 1
            continue
        m = re.match(r"(#{1,6})\s+(.*)", line)
        if m:
            flush()
            level, title = len(m.group(1)), m.group(2).strip()
            anchor = _slug(title)
            if level in (2, 3):
                toc.append((level, anchor, title))
            html.append(f'<h{level} id="{anchor}">{inline(title)}</h{level}>')
            i += 1
            continue
        if (
            line.strip().startswith("|")
            and i + 1 < len(lines)
            and re.match(r"\s*\|[\s:|-]+\|\s*$", lines[i + 1])
        ):
            flush()
            j = i
            while j < len(lines) and lines[j].strip().startswith("|"):
                j += 1
            html.append(_table(lines[i:j]))
            i = j
            continue
        if re.match(r"\s*([-*]|\d+\.)\s+", line):
            flush()
            ordered = bool(re.match(r"\s*\d+\.", line))
            items: list[list[str]] = []
            j = i
            while j < len(lines) and lines[j].strip():
                mm = re.match(r"(\s*)([-*]|\d+\.)\s+(.*)", lines[j])
                if mm and len(mm.group(1)) < 2:
                    items.append([mm.group(3)])
                elif mm:  # nested item: kept as a sub-line
                    items[-1].append("\n- " + mm.group(3))
                elif items:
                    items[-1].append(lines[j].strip())
                j += 1
            lis = []
            for it in items:
                head = [x for x in it if not x.startswith("\n- ")]
                subs = [x[3:] for x in it if x.startswith("\n- ")]
                sub = "<ul>" + "".join(f"<li>{inline(s)}</li>" for s in subs) + "</ul>" if subs else ""
                lis.append(f"<li>{inline(' '.join(head))}{sub}</li>")
            tag = "ol" if ordered else "ul"
            html.append(f"<{tag}>{''.join(lis)}</{tag}>")
            i = j
            continue
        if not line.strip():
            flush()
        else:
            para.append(line)
        i += 1
    flush()
    return "\n".join(html), toc
