"""Recover missing shared-course evidence from documents, without changing posts."""
import hashlib
import io
import json
from functools import lru_cache
from pathlib import Path
import re
import struct
import tempfile
from urllib.parse import unquote, urlsplit
import zipfile
import xml.etree.ElementTree as ET

from together.storage.attachment_material import _unpack, MAX_MATERIAL_BYTES, MAX_EXPANDED_BYTES


def document_text(data):
    """Read actual paragraphs, not a truncated preview; unknown/encrypted stays unknown."""
    if not data or len(data) > MAX_MATERIAL_BYTES:
        return ''
    try:
        if data.startswith(b'%PDF-'):
            from pypdf import PdfReader
            document = PdfReader(io.BytesIO(data), strict=True)
            if document.is_encrypted or len(document.pages) > 20:
                return ''
            return '\n'.join(page.extract_text() or '' for page in document.pages)[:20000]
        if data[:8] == bytes.fromhex('d0cf11e0a1b11ae1'):
            import olefile
            with olefile.OleFileIO(io.BytesIO(data)) as doc:
                header = doc.openstream('FileHeader').read()
                if len(header) != 256 or not header.startswith(b'HWP Document File') or header[35] != 5:
                    return ''
                flags = struct.unpack_from('<I', header, 36)[0]
                if flags & 6:
                    return ''
                paragraphs, total = [], 0
                for path in sorted(doc.listdir()):
                    if len(path) != 2 or path[0] != 'BodyText' or not path[1].startswith('Section'):
                        continue
                    if doc.get_size(path) > 4 * 1024 * 1024:
                        return ''
                    raw = _unpack(doc.openstream(path).read(), flags & 1)
                    if len(raw) > 4 * 1024 * 1024:
                        return ''
                    total += len(raw)
                    if total > MAX_EXPANDED_BYTES:
                        return ''
                    pos = 0
                    while pos < len(raw):
                        h = struct.unpack_from('<I', raw, pos)[0]; pos += 4
                        tag, size = h & 1023, h >> 20
                        if size == 4095:
                            size = struct.unpack_from('<I', raw, pos)[0]; pos += 4
                        if pos + size > len(raw):
                            return ''
                        chunk = raw[pos:pos + size]; pos += size
                        if tag != 67:
                            continue
                        if len(chunk) > 256 * 1024:
                            return ''
                        units = struct.unpack('<' + 'H' * (len(chunk) // 2), chunk)
                        out, index = [], 0
                        while index < len(units):
                            char = units[index]
                            if char in {1,2,3,4,5,6,7,8,9,11,12,14,15,16,17,18,19,20,21,22,23}:
                                if index + 8 > len(units):
                                    return ''
                                out.append(32); index += 8
                            else:
                                out.append(char if char >= 32 else 10 if char in (10,13) else 32)
                                index += 1
                        paragraphs.append(struct.pack('<' + 'H' * len(out), *out).decode('utf-16le', 'replace'))
                return '\n'.join(paragraphs)[:20000]
        if data.startswith(b'PK'):
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                sections = [i for i in archive.infolist() if re.fullmatch(r'Contents/section\d+\.xml', i.filename)]
                if not sections or sum(i.file_size for i in sections) > MAX_EXPANDED_BYTES:
                    return ''
                parts = []
                for item in sorted(sections, key=lambda i: int(re.search(r'\d+', i.filename)[0])):
                    root = ET.fromstring(archive.read(item))
                    parts.extend(''.join(n.itertext()) for n in root.iter() if n.tag.rsplit('}',1)[-1] == 't')
                return '\n'.join(parts)[:20000]
    except Exception:
        pass
    return ''


def _supported(name):
    return bool(re.search(r'\.(?:hwpx?|pdf)(?:\b|$)', unquote(str(name)), re.I))


def _record(base_dir, source):
    path = Path(base_dir) / '.runtime/intelligence/published-posts.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return next((r for r in data['posts'] if not any(r.get(k) for k in ('disabled','moved_to','duplicate_of'))
                     and source in [r['notice'].get('source_url'), *r.get('sources', [])]), None)
    except (OSError, ValueError, KeyError):
        return None


@lru_cache(maxsize=32)
def _documents(base_dir, source, article, hashes, links, selected_names=()):
    objects = Path(base_dir) / '.runtime/attachments/objects'
    found = []
    for name, sha in hashes:
        if not _supported(name) or not re.fullmatch(r'[a-f0-9]{64}', sha):
            continue
        path = objects / sha
        if path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_MATERIAL_BYTES:
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() == sha:
                text = document_text(data)
                if text: found.append((name, sha, text))
    expected = [(n, s) for n, s in hashes if _supported(n)]
    if found and len(found) == len(expected):
        return tuple(found)
    # Published candidates use frozen school attachments, not a mutable old source.
    client = None
    try:
        if article:
            from bs4 import BeautifulSoup
            from together.plato.http_client import PlatoHttpClient
            from .post_editor import validate_article_url
            pid = validate_article_url(article)['post_id']
            client = PlatoHttpClient.login(base_dir)
            with client.get(article, timeout=(5, 20)) as response:
                soup = BeautifulSoup(response.text, 'html.parser')
            links = tuple((a['href'], unquote(urlsplit(a['href']).path).split('/')[-1])
                          for a in soup.select('a[href]')
                          if urlsplit(a['href']).hostname == 'dev-plato.pusan.ac.kr'
                          and '/mod_ubboard/attachment/' + pid + '/' in urlsplit(a['href']).path)
        from together.crawler.files import download_attachment
        from together.storage.attachments import AttachmentCache
        eligible = [(u,n) for u,n in dict.fromkeys(links) if _supported(n)
                    and (not selected_names or n in selected_names)
                    and (urlsplit(u).hostname or '').endswith('.pusan.ac.kr')]
        if len(eligible) > 3:
            return ()
        recovered = []
        for url, name in eligible:
            # Temporary documents never enter the browser file picker or image list.
            with tempfile.TemporaryDirectory(prefix='notice-evidence-') as folder:
                item = download_attachment(url, name, referer=article or source, directory=folder,
                                           max_bytes=MAX_MATERIAL_BYTES,
                                           http_client=client.session if client else None)
                if item:
                    text = document_text(Path(item['path']).read_bytes())
                    if text:
                        AttachmentCache(base_dir).add(item['path'], source)
                        recovered.append((name, item['sha256'], text))
        if len(recovered) != len(eligible):
            return ()
        found = recovered
    except Exception:
        return ()  # Missing evidence stays missing; it is never a duplicate verdict.
    finally:
        if client: client.close()
    return tuple(found)


def decision_body(title, body, source, base_dir, metadata=None):
    from .focus import shared_language_course, shared_dispatch_recruitment
    from .poster_context import poster_body
    body = str(body or '')
    body = poster_body(body, source, base_dir, metadata=metadata)
    if shared_dispatch_recruitment(title):
        return _dispatch_body(body, source, base_dir, metadata)
    if len(body.strip()) >= 80:
        return body
    if not shared_language_course(title):
        return _short_plan_body(body, source, base_dir, metadata)
    record = _record(base_dir, source)
    hashes = tuple(sorted((record or {}).get('file_hashes', {}).items()))
    links = tuple((x['url'], x.get('name', '')) for x in (metadata or {}).get('attachment_links', [])
                  if x.get('url') and not x.get('image_excluded_from_download'))
    # An unread addendum can change eligibility or the department's deadline.
    # Do not present one readable common file as a complete document bundle.
    names = [name for name, _ in hashes] if record else [name for _, name in links]
    if any(not _supported(name) for name in names) or (not record and (metadata or {}).get('attachment_scan_complete') is False):
        return body
    if not record and not links:
        return body
    documents = _documents(str(base_dir), source, (record or {}).get('article_url', ''), hashes, links)
    if documents:
        from together.operations.events import event
        event('중복', '이미지형 공지의 문서 본문 대조', console=False, source_url=source,
              evidence_documents=[{'name':n,'sha256':s,'characters':len(t)} for n,s,t in documents])
    return body + ''.join('\n첨부 문서 내용 (' + name + '):\n' + text for name, _, text in documents)


def _short_plan_body(body, source, base_dir, metadata):
    """Supply readable operating plans while explicitly retaining unread evidence."""
    record = _record(base_dir, source)
    all_hashes = (record or {}).get('file_hashes', {})
    all_links = (metadata or {}).get('attachment_links', [])

    def is_plan(name):
        return _supported(name) and re.search(r'운영\s*계획', unquote(name))

    hashes = tuple(sorted((name, sha) for name, sha in all_hashes.items() if is_plan(name)))
    links = tuple((item['url'], item.get('name', '')) for item in all_links
                  if item.get('url') and is_plan(item.get('name', ''))
                  and not item.get('image_excluded_from_download'))
    names = tuple(name for name, _ in hashes) if record else tuple(name for _, name in links)
    if not names or len(names) > 2:
        return body
    documents = _documents(str(base_dir), source, (record or {}).get('article_url', ''),
                           hashes, links, names)
    if not documents:
        return body
    # This supplies positive evidence only. A poster/ZIP or a department addendum
    # may still contain additional conditions, so never claim complete coverage.
    note = '\n확인한 첨부 운영계획의 내용입니다. 다른 첨부·이미지는 이 문서 판독에 포함되지 않으며 추가 조건이 없다고 단정하지 마세요.\n'
    return body + note + '\n'.join(name + ':\n' + text for name, _, text in documents)


def _dispatch_body(body, source, base_dir, metadata):
    from .dispatch import PLAN_MARKER, plan_name, plan_excerpt
    if PLAN_MARKER in body:
        return body
    record = _record(base_dir, source)
    hashes = tuple(sorted((name, sha) for name, sha in (record or {}).get('file_hashes', {}).items()
                          if plan_name(name)))
    links = tuple((item['url'], item.get('name', ''))
                  for item in (metadata or {}).get('attachment_links', [])
                  if item.get('url') and plan_name(item.get('name', ''))
                  and not item.get('image_excluded_from_download'))
    names = tuple(name for name, _ in hashes) if record else tuple(name for _, name in links)
    if not names or len(names) > 2:
        return body
    documents = _documents(str(base_dir), source, (record or {}).get('article_url', ''),
                           hashes, links, names)
    if not documents:
        return body
    # A matching shared plan never proves that a different local cutoff is absent.
    return body + PLAN_MARKER + '\n'.join(
        name + ' (SHA-256 ' + sha + '):\n' + plan_excerpt(text)
        for name, sha, text in documents)
