"""Safe, dependency-free Markdown renderer for the review screen's text-document pane.

Renders headings, paragraphs, lists, blockquotes, pipe tables, horizontal rules,
fenced and inline code, bold/italic emphasis, and ``http://`` / ``https://``
links into ``markupsafe.Markup`` while escaping every source character with
``html.escape(..., quote=True)``. Raw HTML tags and disallowed link schemes
never render as active DOM elements or clickable links.
"""

from __future__ import annotations

import html
import re

from markupsafe import Markup, escape

_PILL_HTML = '<mark class="redacted-pill">[redacted]</mark>'

_FENCE_RE = re.compile(r"^\s{0,3}```")
_HR_RE = re.compile(r"^\s{0,3}(?:(?:-\s*){3,}|(?:\*\s*){3,}|(?:_\s*){3,})$")
_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})(?:\s+(.*?))?\s*$")
_BQ_RE = re.compile(r"^\s{0,3}>\s?(.*)$")
_UL_RE = re.compile(r"^\s{0,3}[-*+]\s+(.*)$")
_OL_RE = re.compile(r"^\s{0,3}\d+[.)]\s+(.*)$")
_TABLE_SEP_CELL_RE = re.compile(r"^:?-{1,}:?$")

_CODE_SPAN_RE = re.compile(r"(`+)(.+?)\1")
_LINK_RE = re.compile(r"\[((?:[^\[\]]|\[redacted\])+)\]\(([^)\r\n]+)\)")
_SAFE_URL_RE = re.compile(r"^https?://[^\s<>\"']+$", re.IGNORECASE)
_BOLD_STAR_RE = re.compile(r"\*\*(?!\s)(.+?)(?<!\s)\*\*")
_BOLD_UNDER_RE = re.compile(r"(?<!\w)__(?!\s)(.+?)(?<!\s)__(?!\w)")
_ITALIC_STAR_RE = re.compile(r"\*(?!\s)([^*]+?)(?<!\s)\*")
_ITALIC_UNDER_RE = re.compile(r"(?<!\w)_(?!\s)([^_]+?)(?<!\s)_(?!\w)")


def _split_pipe_row(line: str) -> list[str]:
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    cells: list[str] = []
    buf: list[str] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text) and text[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if ch == "|":
            cells.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
        i += 1
    cells.append("".join(buf).strip())
    return cells


def _is_table_sep(line: str) -> bool:
    if "|" not in line:
        return False
    cells = _split_pipe_row(line)
    return bool(cells) and all(_TABLE_SEP_CELL_RE.fullmatch(c) for c in cells)


def _format_emphasis(escaped: str) -> str:
    out = _BOLD_STAR_RE.sub(r"<strong>\1</strong>", escaped)
    out = _BOLD_UNDER_RE.sub(r"<strong>\1</strong>", out)
    out = _ITALIC_STAR_RE.sub(r"<em>\1</em>", out)
    out = _ITALIC_UNDER_RE.sub(r"<em>\1</em>", out)
    return out


def _highlight_escaped(escaped: str) -> str:
    return escaped.replace("[redacted]", _PILL_HTML)


def highlight_redacted_text(text: str) -> Markup:
    """Escape plain text for HTML and wrap literal ``[redacted]`` markers in a highlight pill."""
    clean = "" if text is None else str(text)
    return Markup(str(escape(clean)).replace("[redacted]", _PILL_HTML))


def _render_inline(text: str) -> str:
    clean = text.replace("\x00", "")
    code_tokens: dict[str, str] = {}
    link_tokens: dict[str, str] = {}

    def _stash_code(m: re.Match[str]) -> str:
        tok = f"\x00CODE{len(code_tokens)}\x00"
        code_tokens[tok] = f"<code>{_highlight_escaped(html.escape(m.group(2), quote=True))}</code>"
        return tok

    step1 = _CODE_SPAN_RE.sub(_stash_code, clean)

    def _stash_link(m: re.Match[str]) -> str:
        label_raw = m.group(1)
        url_raw = m.group(2)
        url_stripped = url_raw.strip()
        tok = f"\x00LINK{len(link_tokens)}\x00"
        safe_label = _highlight_escaped(_format_emphasis(html.escape(label_raw, quote=True)))
        if _SAFE_URL_RE.fullmatch(url_stripped):
            safe_url = html.escape(url_stripped, quote=True)
            link_tokens[tok] = f'<a href="{safe_url}" target="_blank" rel="noopener noreferrer">{safe_label}</a>'
        else:
            safe_url_text = _highlight_escaped(html.escape(url_raw, quote=True))
            link_tokens[tok] = f"[{safe_label}]({safe_url_text})"
        return tok

    step2 = _LINK_RE.sub(_stash_link, step1)
    out = _highlight_escaped(_format_emphasis(html.escape(step2, quote=True)))

    for tok, replacement in link_tokens.items():
        out = out.replace(tok, replacement)
    for tok, replacement in code_tokens.items():
        out = out.replace(tok, replacement)
    return out


def _starts_block(lines: list[str], idx: int) -> bool:
    line = lines[idx]
    if not line.strip():
        return True
    if _FENCE_RE.match(line) or _HR_RE.match(line) or _HEADING_RE.match(line) or _BQ_RE.match(line):
        return True
    if _UL_RE.match(line) or _OL_RE.match(line):
        return True
    if idx + 1 < len(lines) and "|" in line and _is_table_sep(lines[idx + 1]):
        return True
    return False


def _render_blocks(lines: list[str]) -> str:
    parts: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue

        # 1. Fenced code block (before all other block constructs).
        if _FENCE_RE.match(line):
            i += 1
            code_lines: list[str] = []
            while i < n and not _FENCE_RE.match(lines[i]):
                code_lines.append(lines[i])
                i += 1
            if i < n and _FENCE_RE.match(lines[i]):
                i += 1
            escaped_code = _highlight_escaped(html.escape("\n".join(code_lines), quote=True))
            parts.append(f"<pre><code>{escaped_code}</code></pre>")
            continue

        # 2. GitHub-style pipe table (checked before HR so `|---|---|` is a table, not HR).
        if i + 1 < n and "|" in line and _is_table_sep(lines[i + 1]):
            headers = _split_pipe_row(line)
            ncols = len(headers)
            i += 2
            body_rows: list[list[str]] = []
            while i < n and lines[i].strip() and "|" in lines[i] and not _FENCE_RE.match(lines[i]):
                row = _split_pipe_row(lines[i])
                if len(row) < ncols:
                    row.extend([""] * (ncols - len(row)))
                body_rows.append(row[:ncols])
                i += 1
            th_html = "".join(f"<th>{_render_inline(c)}</th>" for c in headers)
            tr_html = "".join(
                "<tr>" + "".join(f"<td>{_render_inline(c)}</td>" for c in row) + "</tr>"
                for row in body_rows
            )
            parts.append(f"<table><thead><tr>{th_html}</tr></thead><tbody>{tr_html}</tbody></table>")
            continue

        # 3. Horizontal rule.
        if _HR_RE.match(line):
            parts.append("<hr>")
            i += 1
            continue

        # 4. Heading (h1-h6).
        hm = _HEADING_RE.match(line)
        if hm:
            level = len(hm.group(1))
            content = (hm.group(2) or "").strip()
            parts.append(f"<h{level}>{_render_inline(content)}</h{level}>")
            i += 1
            continue

        # 5. Blockquote.
        if _BQ_RE.match(line):
            bq_lines: list[str] = []
            while i < n:
                bm = _BQ_RE.match(lines[i])
                if not bm:
                    break
                bq_lines.append(bm.group(1))
                i += 1
            inner = _render_blocks(bq_lines)
            parts.append(f"<blockquote>{inner}</blockquote>")
            continue

        # 6. Unordered list.
        if _UL_RE.match(line):
            items: list[str] = []
            while i < n:
                um = _UL_RE.match(lines[i])
                if not um:
                    break
                items.append(f"<li>{_render_inline(um.group(1).strip())}</li>")
                i += 1
            parts.append(f"<ul>{''.join(items)}</ul>")
            continue

        # 7. Ordered list.
        if _OL_RE.match(line):
            items = []
            while i < n:
                om = _OL_RE.match(lines[i])
                if not om:
                    break
                items.append(f"<li>{_render_inline(om.group(1).strip())}</li>")
                i += 1
            parts.append(f"<ol>{''.join(items)}</ol>")
            continue

        # 8. Paragraph.
        para_lines: list[str] = [line]
        i += 1
        while i < n and not _starts_block(lines, i):
            para_lines.append(lines[i])
            i += 1
        rendered_lines = "<br>\n".join(_render_inline(ln) for ln in para_lines)
        parts.append(f"<p>{rendered_lines}</p>")

    return "\n".join(parts)


def render_markdown(lines: list[str]) -> Markup:
    """Render Markdown lines into safe ``Markup`` HTML with zero external dependencies."""
    if not lines:
        return Markup("")
    return Markup(_render_blocks(lines))
