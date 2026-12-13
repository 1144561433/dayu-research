"""Retain adopted evidence; release reproducible discovery files after delivery.

The caller holds the task lock. This changes locations only, never review bytes,
watermarks, event IDs, notification receipts or audio retention.
"""
import hashlib
import json
import os
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt

AUDIO = {'.wav', '.mp3', '.m4a', '.aac', '.flac', '.ogg', '.opus', '.aiff'}


def _hash(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def release_cache(run, review, cache):
    if not isinstance(review, dict) or not isinstance(review.get('audit_path'), str):
        raise ValueError('Finalized review and audit reference are required')
    run, cache = Path(run).resolve(), Path(cache).resolve()
    audit = (run/review['audit_path']).resolve()
    if not audit.is_relative_to(run) or not audit.is_file() or not audit.stat().st_size:
        raise ValueError('Original audit evidence is required before releasing cache')
    retained = {run/'originals/watchlist.json', run/'originals/watchlist_input.json', audit}

    def references(value):
        if isinstance(value, dict):
            for item in value.values():
                references(item)
        elif isinstance(value, list):
            for item in value:
                references(item)
        elif isinstance(value, str) and value.startswith(('originals/', 'workpapers/')):
            path = (run/value).resolve()
            if not path.is_relative_to(run):
                raise ValueError('Retained evidence escapes run')
            retained.add(path)

    references(review)
    # Markdown audit links are evidence too; follow only actual local file links,
    # not discovery indexes or arbitrary paths mentioned in captured prose.
    queue = list(retained)
    seen = set()
    markdown = MarkdownIt('commonmark', {'html': False}).enable('table')
    while queue:
        path = queue.pop()
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        if path.relative_to(run).match('workpapers/review_packet/*/CAP-*.json'):
            # A cited capture owns its original and numbered text, not the whole packet.
            detail = json.loads(path.read_bytes())
            if detail['capture_id'] != path.stem:
                raise ValueError('Cited capture identity differs')
            references(detail)
            continue
        if path.suffix.lower() != '.md':
            continue
        # A reference definition may immediately follow a folded source heading.
        # Keep that heading out of the paragraph containing Markdown definitions.
        text = re.sub(r'(?im)^\s*(?:<details>\s*)?<summary>[^<>]+</summary>\s*$', '', path.read_text())
        for block in markdown.parse(text):
            for token in block.children or ():
                if token.type not in ('link_open', 'image'):
                    continue
                link = urlsplit(token.attrGet('href' if token.type == 'link_open' else 'src'))
                if link.scheme or link.netloc or not link.path:
                    continue
                target = (path.parent / unquote(link.path)).resolve()
                if target.is_relative_to(run) and target.is_file() and target not in retained:
                    retained.add(target)
                    queue.append(target)
    candidates = list((run/'originals').rglob('*'))
    for name in ('raw_news.jsonl', 'workpapers/stages.jsonl', 'workpapers/leads.json', 'workpapers/rss_access.jsonl',
                 'workpapers/article_candidates.json'):
        candidates.append(run/name)
    for folder in ('workpapers/extracted', 'workpapers/review_packet', 'workpapers/review_drafts',
                   'workpapers/review_assemblies'):
        candidates.extend((run/folder).rglob('*'))
    for path in candidates:
        if not path.is_file() or path.resolve() in retained or path.suffix.lower() in AUDIO:
            continue
        destination = cache/path.relative_to(run)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            if _hash(destination) != _hash(path):
                raise ValueError('Existing cache has different bytes: '+str(destination))
            path.unlink()
        else:
            os.replace(path, destination)
