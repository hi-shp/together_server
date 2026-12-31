"""Reuse exact bytes fetched earlier in the same audit, not yesterday's data."""
import gzip
import hashlib
import json
import time
import requests


def article_subject(node):
    """Search highlighting splits text nodes without adding title spaces."""
    return ' '.join(node.get_text('', strip=False).lstrip('⭐').split())


def representative_publication_subject(representative, receipts):
    """A fuller body can change its source while retaining the published title."""
    from together.notices.intelligence.post_editor import validate_article_url

    target = validate_article_url(representative['article_url'])
    subjects = set()
    for receipt in receipts.values():
        if (receipt.get('state') != 'verified' or receipt.get('duplicate_of')
                or receipt.get('source_url') not in representative['sources']
                or not receipt.get('article_url')):
            continue
        if validate_article_url(receipt['article_url']) == target:
            subject = ' '.join(receipt.get('subject', '').lstrip('⭐').split())
            if subject:
                subjects.add(subject)
    if len(subjects) != 1:
        raise ValueError('Representative publication title requires reconciliation')
    return subjects.pop()


def cached_response(directory, url, *, now=None):
    key=hashlib.sha256(url.encode()).hexdigest()
    try:
        meta=json.loads((directory/(key+'.json')).read_text())
        raw=directory/(key+'.gz')
        age=(time.time() if now is None else now)-raw.stat().st_mtime
        if not 0 <= age <= 6*3600 or meta.get('status')!=200 or meta.get('routing_unresolved') or meta.get('url')!=url:
            return None
        with gzip.open(raw,'rb') as stream:
            content=stream.read(20*1024**2+1)
        if len(content)>20*1024**2:return None
        response=requests.Response()
        response.status_code=meta['status'];response.url=meta.get('final_url',url)
        response.headers['Content-Type']=meta.get('content_type','')
        response.encoding=requests.utils.get_encoding_from_headers(response.headers)
        response._content=content
        response.audit_snapshot_reused=True
        return response
    except (OSError,ValueError,EOFError):
        return None
