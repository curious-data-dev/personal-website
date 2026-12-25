"""Markdown → HTML rendering shared by digest output (Kindle EPUB)."""

import re
from dataclasses import dataclass


def _render_inline(text: str) -> str:
    """Render inline markdown: **bold**, *italic*, [text](url) and [[text]](url) links."""
    # Double-bracket links: [[text]](url) — keeps brackets visible
    text = re.sub(r'\[\[(.+?)\]\]\((.+?)\)', r'<a href="\2" target="_blank" rel="noopener">[\1]</a>', text)
    # Standard markdown links: [text](url)
    text = re.sub(r'(?<!\[)\[(.+?)\]\((.+?)\)', r'<a href="\2" target="_blank" rel="noopener">\1</a>', text)
    text = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', text)
    text = re.sub(r'__(.+?)__', r'<strong>\1</strong>', text)
    return text


def render_markdown(text: str) -> str:
    """Render standard Markdown to HTML.

    Supports: ## headings, **bold**, - or * bullet lists, regular paragraphs.
    """
    if not text:
        return ""
    parts = []
    for para in text.split('\n\n'):
        para = para.strip()
        if not para:
            continue
        lines = para.split('\n')
        first = lines[0].strip()

        # Headings — may have trailing bullet lines in same paragraph
        if first.startswith('## '):
            raw = first[3:]
            parts.append(f'<h2 id="{_make_anchor(raw)}">{_render_inline(raw)}</h2>')
            _append_trailing_content(parts, lines)
        elif first.startswith('# '):
            raw = first[2:]
            parts.append(f'<h2 id="{_make_anchor(raw)}">{_render_inline(raw)}</h2>')
            _append_trailing_content(parts, lines)
        elif first.startswith('### '):
            raw = first[4:]
            parts.append(f'<h3 id="{_make_anchor(raw)}">{_render_inline(raw)}</h3>')
            _append_trailing_content(parts, lines)

        # Bullet list — every line starts with - or *
        elif _is_bullet_list(lines):
            items = ''.join(
                f'<li>{_render_inline(_clean_bullet(l))}</li>'
                for l in lines if l.strip()
            )
            parts.append(f'<ul>{items}</ul>')

        # Regular paragraph
        else:
            # A bold-only first line is a story sub-heading — render it as its
            # own paragraph even if the source forgot the blank line, so it
            # keeps visual separation from the following body text.
            first_bold = first.startswith('**') and first.endswith('**')
            if first_bold and len(lines) > 1:
                parts.append(f'<p>{_render_inline(first)}</p>')
                rest = [l for l in lines[1:] if l.strip()]
                if rest:
                    parts.append(f'<p>{"<br>".join(_render_inline(l) for l in rest)}</p>')
            else:
                rendered = '<br>'.join(_render_inline(l) for l in lines)
                parts.append(f'<p>{rendered}</p>')
    return '\n'.join(parts)


def _append_trailing_content(parts: list, lines: list[str]) -> None:
    """If a heading paragraph has trailing bullet lines, render them as a list."""
    rest = [l.strip() for l in lines[1:] if l.strip()]
    if rest and _is_bullet_list(rest):
        items = ''.join(
            f'<li>{_render_inline(_clean_bullet(l))}</li>' for l in rest
        )
        parts.append(f'<ul>{items}</ul>')
    elif rest:
        parts.append(f'<p>{"<br>".join(_render_inline(l) for l in rest)}</p>')


def _is_bullet_list(lines: list[str]) -> bool:
    """Check if all non-empty lines start with a bullet marker.

    A line is a bullet only if it starts with `- ` or `* ` (marker + space).
    A bare `**bold**` line is NOT a bullet — it's bold text — so we must not
    match it here (otherwise `_clean_bullet` would strip the leading `*` and
    leave a dangling trailing `**`).
    """
    non_empty = [l.strip() for l in lines if l.strip()]
    if not non_empty:
        return False
    return all(l.startswith('- ') or l.startswith('* ') or l.startswith('\u2022') for l in non_empty)


def _clean_bullet(line: str) -> str:
    """Strip leading bullet marker and whitespace from a line."""
    s = line.strip()
    while s and s[0] in '-*\u2022':
        s = s[1:]
    return s.strip()


def _make_anchor(text: str) -> str:
    """Generate a URL-safe anchor ID from heading text.

    Strips inline markdown tokens (*, **) and reduces to
    lowercase alphanumeric segments joined by hyphens.
    """
    # Strip inline markdown tokens before building anchor
    clean = re.sub(r'\*\*(.+?)\*\*', r'\1', text)
    clean = re.sub(r'__(.+?)__', r'\1', clean)
    clean = re.sub(r'\*(.+?)\*', r'\1', clean)
    clean = re.sub(r'\[(.+?)\]\(.+?\)', r'\1', clean)
    return re.sub(r'[^a-z0-9]+', '-', clean.lower()).strip('-')


@dataclass
class TocEntry:
    level: int       # 2 for ##, 3 for ###
    text: str        # raw heading text (for display, rendered inline later)
    anchor: str      # URL-safe anchor matching the id attribute


@dataclass
class SourceEntry:
    number: int      # citation number from [[N]]
    url: str         # full article URL
    title: str       # resolved article title, or domain fallback, or ''


def extract_toc(text: str) -> list[TocEntry]:
    """Extract ## and ### headings from markdown text as TOC entries."""
    entries: list[TocEntry] = []
    if not text:
        return entries
    for match in re.finditer(r'^(#{2,3})\s+(.+?)$', text, re.MULTILINE):
        level = len(match.group(1))
        raw = match.group(2).strip()
        entries.append(TocEntry(level=level, text=raw, anchor=_make_anchor(raw)))
    return entries


def extract_citations(text: str) -> list[SourceEntry]:
    """Extract [[N]](url) citation links from digest text.

    Returns sorted, deduplicated list ordered by citation number.
    """
    results: list[SourceEntry] = []
    if not text:
        return results
    for match in re.finditer(r'\[\[(\d+)\]\]\(([^)]+)\)', text):
        results.append(SourceEntry(
            number=int(match.group(1)),
            url=match.group(2),
            title='',
        ))
    # Sort by number, deduplicate by number
    seen: set[int] = set()
    unique: list[SourceEntry] = []
    for s in sorted(results, key=lambda x: x.number):
        if s.number not in seen:
            seen.add(s.number)
            unique.append(s)
    return unique


def _resolve_source_titles(
    citations: list[SourceEntry],
    digest_articles: list[dict],
) -> list[SourceEntry]:
    """Resolve citation titles from the digest_articles list by URL match.

    Falls back to extracting the domain name from the URL if no match found.
    """
    url_map: dict[str, str] = {}
    for da in digest_articles:
        for k in ('url', 'article_url', 'source_url'):
            u = da.get(k)
            if u and isinstance(u, str):
                url_map[u] = da.get('title', '') or ''

    for s in citations:
        if s.url in url_map:
            s.title = url_map[s.url] or s.title
        elif not s.title:
            m = re.match(r'https?://([^/]+)', s.url)
            s.title = m.group(1) if m else s.url
    return citations
