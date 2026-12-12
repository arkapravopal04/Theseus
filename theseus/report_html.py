"""The report as a web page, for comparing files on your own machine (`theseus compare`,
`theseus diff`, `theseus app`).

It is built from the same Sections as the PR comment (theseus.compare.file_section), so the
browser view and the comment always say the same thing.
"""

from __future__ import annotations

import html
import re

import theseus
from theseus import style
from theseus.compare import DEFAULT_THRESHOLDS, Section, Thresholds, file_section, table_headline
from theseus.fmt import fmt_len

_ORDER = ["changed", "mirrored", "moved", "new", "deleted", "micro", "unchanged", "identical"]
STATUS_LABEL = {"changed": "changed", "mirrored": "mirrored", "moved": "moved", "new": "new", "deleted": "deleted",
          "micro": "micro-change", "unchanged": "no significant change", "identical": "identical"}
PLAIN_STATUS_LABEL = {"changed": "changed", "mirrored": "mirrored", "moved": "moved", "new": "new file", "deleted": "deleted",
                      "micro": "tiny change", "unchanged": "no significant change", "identical": "identical"}


def _inline(text: str) -> str:
    """The little markdown the report lines use (`code`, **bold**, *italic*), as HTML."""
    text = html.escape(text, quote=False)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)
    return re.sub(r"\*([^*]+)\*", r"<em>\1</em>", text)


def _bullets(lines: list[str]) -> str:
    """Two-level markdown lists ("- a", "  - b", "  1. c") as nested <ul>/<ol>s."""
    out, open_sub = ["<ul>"], None
    for line in lines:
        numbered = re.match(r"  \d+\. (.*)", line)
        if line.startswith("  - ") or numbered:
            tag = "ol" if numbered else "ul"
            if open_sub != tag:
                if open_sub:
                    out.append(f"</{open_sub}>")
                out.append(f"<{tag}>")
                open_sub = tag
            out.append(f"<li>{_inline(numbered.group(1) if numbered else line[4:])}</li>")
        elif line.startswith("- "):
            if open_sub:
                out.append(f"</{open_sub}>")
                open_sub = None
            out.append(f"<li>{_inline(line[2:])}")
    if open_sub:
        out.append(f"</{open_sub}>")
    out.append("</ul>")
    return "\n".join(out)


def _images(images: dict[str, str], technical: bool = False) -> str:
    diff = "Difference" if technical else "What changed"
    cells = [f'<figure><a href="{html.escape(images[k])}"><img src="{html.escape(images[k])}" alt="{label}"></a>'
             f"<figcaption>{label}</figcaption></figure>"
             for k, label in (("before", "Before"), ("after", "After"), ("diff", diff)) if k in images]
    buttons = (("viewer", "Open interactive 3D view"), ("views", "Standard views")) if technical else \
        (("viewer", "Rotate it in 3D"), ("views", "More views"))
    links = [f'<a class="btn{"" if k == "viewer" else " ghost"}" href="{html.escape(images[k])}">{label}</a>'
             for k, label in buttons if k in images]
    return (f'<div class="images">{"".join(cells)}</div>' if cells else "") + \
        (f'<p class="links">{" ".join(links)}</p>' if links else "")


def _section(s: Section, images: dict[str, str], technical: bool = False) -> str:
    labels = STATUS_LABEL if technical else PLAIN_STATUS_LABEL
    detail = s.suffix.strip(" —")
    if detail.startswith("(") and detail.endswith(")"):
        detail = detail[1:-1]
    detail = "" if detail in (s.status, labels[s.status], "new file") else f'<p class="detail">{_inline(detail)}</p>'
    if not technical and s.headline:
        detail = f'<p class="detail">{_inline(s.headline)}</p>'
    renamed = (f' <span class="detail">renamed from <code>{html.escape(s.old_path)}</code></span>'
               if s.old_path and s.old_path != s.path else "")
    return (f'<section class="file card {s.status}" id="{html.escape(s.path)}">'
            f'<h2><code>{html.escape(s.path)}</code> <span class="chip {s.status}">{labels[s.status]}</span>{renamed}</h2>'
            f"{detail}{_images(images, technical)}{_bullets(s.lines)}</section>")


def render_html(
    results: dict[str, tuple],
    thresholds: Thresholds = DEFAULT_THRESHOLDS,
    renamed_from: dict[str, str] | None = None,
    images: dict[str, dict[str, str]] | None = None,
    errors: list[str] = (),
    title: str = "theseus report",
    subtitle: str = "",
    technical: bool = False,
) -> str:
    """results: path -> (old_metrics, new_metrics[, precise]), as for compare.build_report.
    images: path -> {"before"/"after"/"diff"/"views"/"viewer": link relative to the page}."""
    renamed_from, images = renamed_from or {}, images or {}
    sections = [file_section(p, v[0], v[1], thresholds, renamed_from.get(p), v[2] if len(v) > 2 else None, technical,
                             v[3] if len(v) > 3 else None)
                for p, v in results.items()]
    sections = sorted((s for s in sections if s), key=lambda s: _ORDER.index(s.status))

    if technical:
        rows = "".join(
            f'<tr><td><a href="#{html.escape(s.path)}"><code>{html.escape(s.path)}</code></a></td>'
            f'<td><span class="chip {s.status}">{STATUS_LABEL[s.status]}</span></td>'
            f"<td>{fmt_len(s.largest_mm) if s.largest_mm else '—'}</td><td>{_inline(s.headline)}</td></tr>"
            for s in sections)
        head = "<th>File</th><th>Result</th><th>Largest difference</th><th>What changed</th>"
    else:
        rows = "".join(
            f'<tr><td><a href="#{html.escape(s.path)}"><code>{html.escape(s.path)}</code></a></td>'
            f'<td><span class="chip {s.status}">{PLAIN_STATUS_LABEL[s.status]}</span></td>'
            f"<td>{_inline(table_headline(s))}</td></tr>"
            for s in sections)
        head = "<th>File</th><th>Result</th><th>What changed</th>"
    empty = "No CAD file changes to report." if technical else "No CAD files changed."
    table_class = ' class="technical"' if technical else ""
    # The overview table is an index for several files; with one file it would only repeat the card.
    overview = (f'<div class="card overview"><table{table_class}><thead><tr>{head}</tr></thead>'
                f"<tbody>{rows}</tbody></table></div>") if len(sections) > 1 else ""
    body = (overview + "".join(_section(s, images.get(s.path, {}), technical) for s in sections)
            if sections else f'<p class="card empty">{empty}</p>')
    if errors:
        heading = "Skipped" if technical else "Couldn't compare"
        body += f"<section class='file card'><h2>{heading}</h2>" + _bullets([f"- {e}" for e in errors]) + "</section>"
    subtitle_html = f'<p class="subtitle">{html.escape(subtitle)}</p>' if subtitle else ""

    heading = title.removeprefix("theseus: ").removeprefix("theseus ")
    return _PAGE.format(title=html.escape(title), heading=html.escape(heading),
                        subtitle=subtitle_html, body=body, version=html.escape(theseus.__version__),
                        base=style.BASE_CSS, favicon=style.FAVICON, theme_script=style.THEME_SCRIPT,
                        header=style.header("v" + html.escape(theseus.__version__)))


_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
{favicon}
{theme_script}
<style>{base}
main {{ max-width:1100px; margin:0 auto; padding:16px 20px 48px; }}
h1 {{ margin:0; font-size:24px; font-weight:650; letter-spacing:-0.3px; word-break:break-word; }}
.subtitle {{ color:var(--muted); margin:4px 0 0; word-break:break-all; font-family:var(--mono); font-size:13px; }}
.overview {{ overflow:hidden; margin:20px 0; }}
table {{ width:100%; border-collapse:collapse; }}
th, td {{ text-align:left; padding:10px 14px; border-bottom:1px solid var(--line); vertical-align:top; }}
tr:last-child td {{ border-bottom:0; }}
th {{ font:600 11px var(--mono); letter-spacing:1px; text-transform:uppercase; color:var(--muted); background:var(--sheet2); }}
.file {{ padding:18px 22px; margin:20px 0; }}
.file h2 {{ font-size:17px; margin:0 0 6px; word-break:break-all; display:flex; flex-wrap:wrap; gap:8px; align-items:center; }}
.file h2 code {{ font-size:16px; }}
.detail {{ color:var(--muted); margin:0 0 14px; }}
.images {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(240px, 1fr)); gap:12px; margin:10px 0; }}
figure {{ margin:0; }}
figure img {{ width:100%; display:block; border:1px solid var(--line); border-radius:8px; background:#fff; }}
figcaption {{ font:600 11px var(--mono); letter-spacing:1px; text-transform:uppercase; color:var(--muted); text-align:center; margin-top:6px; }}
.links {{ display:flex; gap:8px; flex-wrap:wrap; margin:14px 0; }}
.file ul {{ padding-left:20px; }} .file li {{ margin:3px 0; }} ul ul, ul ol {{ margin:4px 0; }}
.empty {{ padding:18px 22px; margin:20px 0; }}
footer {{ margin-top:28px; border-top:1px solid var(--line); padding-top:14px; }}
@media (max-width:640px) {{ table.technical th:nth-child(3), table.technical td:nth-child(3) {{ display:none; }} .file {{ padding:14px; }} }}
</style></head>
<body><main>
{header}
<h1>{heading}</h1>{subtitle}
{body}
<footer>theseus {version} · nothing left your computer: no files were uploaded anywhere.</footer>
</main></body></html>
"""
