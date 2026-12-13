"""Markdown is content, never a source of executable HTML or arbitrary file URLs."""
import posixpath
import re
from html import escape
from urllib.parse import unquote, urlsplit

import bleach
from markdown_it import MarkdownIt


def source_details(state, start, end, silent):
    """Recognize the disclosure block used in report source indexes."""
    def line(number):
        return state.src[state.bMarks[number] + state.tShift[number]:state.eMarks[number]].strip()

    if state.sCount[start] - state.blkIndent >= 4:
        return False
    tag = line(start)
    last = start
    if tag == '</details>':
        markup = tag
    else:
        if tag == '<details>':
            last += 1
            while last < end and not line(last):
                last += 1
            if last == end or state.sCount[last] - state.blkIndent >= 4:
                return False
            tag += line(last)
        summary = re.fullmatch(r'<details>\s*<summary>([^<>]+)</summary>', tag)
        if not summary:
            return False
        markup = '<details><summary>' + escape(summary.group(1)) + '</summary>'
    if not silent:
        token = state.push('html_block', '', 0)
        token.content = markup + '\n'
        token.map = [start, last + 1]
        state.line = last + 1
    return True


_NOTE_ANCHOR = re.compile(r'''<(a|span)\s+(?:id|name)=(["'])([\w.-]+)\2\s*>\s*</\1>''')


def source_anchor(state, silent):
    match = _NOTE_ANCHOR.match(state.src, state.pos)
    if not match:
        return False
    if not silent:
        state.push('html_inline', '', 0).content = '<span id="' + escape(match[3]) + '"></span>'
    state.pos = match.end()
    return True


def visible_text(tokens):
    parts = []
    for token in tokens or []:
        if token.type in ('text', 'code_inline'):
            parts.append(token.content)
        elif token.type in ('softbreak', 'hardbreak'):
            parts.append(' ')
        elif token.children:
            parts.append(visible_text(token.children))
    return ''.join(parts)


def render_markdown(text, source, files, *, replace_title=False, company_toc=False):
    text = re.sub(r'<!--[\s\S]*?-->', '', text)
    md = MarkdownIt('commonmark', {'html': False}).enable('table')
    md.block.ruler.before('paragraph', 'source_details', source_details, {'alt': ['paragraph']})
    md.inline.ruler.before('html_inline', 'source_anchor', source_anchor)
    tokens = md.parse(text)
    headings, used = [], {}

    def link(value):
        if any(ord(c) < 32 for c in value) or value.startswith('//'):
            return '#'
        parts = urlsplit(value)
        if parts.scheme in ('http', 'https') and parts.hostname and not parts.username and not parts.password:
            return value
        if parts.scheme and parts.scheme != 'file':
            return '#'
        if not parts.path:
            return '#' + parts.fragment
        path = unquote(parts.path)
        if path.startswith('/'):
            try:
                from pathlib import Path
                rel = Path(path).relative_to(files.root).as_posix()
            except ValueError:
                return '#'
        else:
            rel = posixpath.normpath(posixpath.join(posixpath.dirname(source), path))
        try:
            result = files.url(rel)
        except ValueError:
            return '#'
        return result + ('#' + parts.fragment if parts.fragment else '')

    for index, token in enumerate(tokens):
        if token.type == 'heading_open':
            inline = tokens[index + 1]
            name = visible_text(inline.children)
            # Keep the existing fragment identity; only the navigation label changes.
            stem = re.sub(r'[^\w\u4e00-\u9fff-]+', '-', inline.content.lower()).strip('-') or 'section'
            count = used.get(stem, 0)
            used[stem] = count + 1
            anchor = stem + (f'-{count}' if count else '')
            token.attrSet('id', anchor)
            headings.append({'id': anchor, 'name': name, 'level': int(token.tag[1:])})
        for child in token.children or []:
            if child.type == 'link_open':
                child.attrSet('href', link(child.attrGet('href') or ''))
                child.attrSet('rel', 'noreferrer noopener')
            elif child.type == 'image':
                # Remote images could disclose document contents via their query strings.
                child.type, child.tag, child.nesting = 'text', '', 0
                child.content = '[图片：' + child.content + ']'
    anchor_html = ''
    if replace_title and tokens and tokens[0].type == 'heading_open' and tokens[0].tag == 'h1':
        anchor = tokens[0].attrGet('id')
        anchor_html = '<span id="' + escape(anchor, quote=True) + '"></span>'
        tokens = tokens[3:]
        headings = [heading for heading in headings if heading['id'] != anchor]
    if company_toc:
        headings = [{**heading, 'name': re.sub(r'[｜|]\s*新闻摘要\s*$', '', heading['name']).strip()} for heading in headings if heading['level'] == 2]
    html = anchor_html + md.renderer.render(tokens, md.options, {})
    tags = set(bleach.sanitizer.ALLOWED_TAGS) | {'span', 'p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'table', 'thead', 'tbody', 'tr', 'th', 'td', 'hr', 'br', 'pre', 'code', 'blockquote', 'del'}
    return bleach.clean(html, tags=tags | {'details', 'summary'}, attributes={'a': ['href', 'title', 'rel'], '*': ['id']}, protocols=['http', 'https'], strip=True), headings
