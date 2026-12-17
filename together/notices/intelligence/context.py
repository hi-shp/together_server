"""판단 당시 보관한 원문에서 중복 검토에 필요한 본문을 읽는다."""

from datetime import timedelta
import json
from pathlib import Path
import re
import sqlite3


def department_conditions_differ(context):
    """같은 현장실습의 학과별 추가 조건을 공통 안내에 덮어 합치지 않는다."""
    notices = [context.get("new_notice", {}), *context.get("recent_notices", [])]
    scopes = []
    for notice in notices:
        body = re.sub(r"\s+", "", notice.get("body_excerpt", ""))
        department = re.sub(r"\([^)]*\)", "", notice.get("department", ""))
        department = re.sub(r"\s+", "", department)
        conditions = set()
        if len(department) >= 3 and re.search(r"학과|학부|전공|교육과", department):
            for match in re.finditer(re.escape(department) + r".{0,100}", body):
                if re.search(r"학점|제출|지원자격|참여대상|학년|이수|인정|불가", match[0]):
                    conditions.add(match[0])

        # A department can give its own cutoff without repeating its full name.
        # Preserve that local submission step even when the common timetable matches.
        for match in re.finditer(r"(?:학과|학부|전공)(?:사무실|행정실)|(?:제출처|접수처)[:：]", body):
            # 공통 안내의 '학과사무실로 문의' 뒤에 다음 절의 제출서류가
            # 이어져도 학과 자체 접수 기한으로 오인하지 않는다.
            following = body[match.end():match.end() + 100]
            clause = re.split(r'[.。!?]', following, maxsplit=1)[0]
            if (re.match(r'(?:으로|로|에)?(?:먼저|반드시)?문의', following)
                    and not re.search(r'제출|접수', clause)):
                continue
            start, end = max(0, match.start() - 100), min(len(body), match.end() + 100)
            local = body[start:end]
            if re.search(r"제출|접수", local) and re.search(r"기한|마감|까지|제출서류|제출방법", local):
                conditions.add(local)
        scopes.append(conditions)
    return len(scopes) > 1 and any(scopes[0] != other and (scopes[0] or other) for other in scopes[1:])


def excerpt(text, title=''):
    text = str(text or "")
    from .focus import shared_dispatch_recruitment
    if shared_dispatch_recruitment(title):
        from .dispatch import dispatch_excerpt
        return dispatch_excerpt(text)
    return text if len(text) <= 1800 else text[:1200] + "\n…\n" + text[-600:]


def duplicate_context(announcement, department, candidates, dates, base_dir):
    from .document_context import decision_body
    body = getattr(announcement, "content_text", "") or ""
    metadata = getattr(announcement, 'metadata', {}) or {}
    body = decision_body(announcement.title, body, announcement.url, base_dir, metadata)
    path = Path(base_dir) / ".runtime/intelligence/observations.sqlite3"
    if len(body.strip()) < 80 or not path.exists():
        return None
    previous = []
    try:
        with sqlite3.connect(
            "file:" + str(path) + "?mode=ro", uri=True, timeout=0.2
        ) as db:
            has_metadata = 'metadata_json' in {v[1] for v in db.execute('PRAGMA table_info(notices)')}
            for title in candidates:
                stamp = dates.get(title)
                if stamp is None:
                    previous.append({"title": title})
                    continue
                row = db.execute(
                    "SELECT source_url,department,body_excerpt" + (',metadata_json' if has_metadata else '') + " FROM notices WHERE title=? AND observed_at<=? ORDER BY observed_at DESC,id DESC LIMIT 1",
                    (
                        title,
                        (stamp + timedelta(seconds=5)).isoformat(timespec="seconds"),
                    ),
                ).fetchone()
                old_metadata = {}
                if row and has_metadata:
                    try:
                        old_metadata = json.loads(row[3] or '{}')
                    except (ValueError,TypeError):
                        pass
                if stamp is not None:
                    from zoneinfo import ZoneInfo
                    cutoff = stamp + timedelta(seconds=5)
                    if cutoff.tzinfo is None:
                        cutoff = cutoff.replace(tzinfo=ZoneInfo('Asia/Seoul'))
                    old_metadata['_evidence_observed_at'] = cutoff.isoformat(timespec='seconds')
                old_body = decision_body(title, row[2], row[0], base_dir, old_metadata) if row else ''
                previous.append(
                    {
                        "title": title,
                        "source_url": row[0],
                        "department": row[1],
                        "body_excerpt": excerpt(old_body, title),
                    }
                    if row
                    else {"title": title}
                )
                if row and has_metadata:
                    try:
                        metadata = json.loads(row[3] or '{}')
                    except (ValueError,TypeError):
                        metadata = {}
                    previous[-1].update(publication_time=metadata.get('publication_time'),
                                        publication_time_is_explicit=bool(metadata.get('publication_time_is_explicit')))
    except (sqlite3.Error, OSError):
        return None
    if not any(len(row.get("body_excerpt", "").strip()) >= 80 for row in previous):
        return None
    metadata = getattr(announcement,'metadata',{}) or {}
    return {
        "new_notice": {
            "title": getattr(announcement, "original_title", announcement.title),
            "department": department,
            "source_url": announcement.url,
            "body_excerpt": excerpt(body, getattr(announcement, 'original_title', announcement.title)),
            "publication_time": metadata.get('publication_time'),
            "publication_time_is_explicit": bool(metadata.get('publication_time_is_explicit')),
        },
        "recent_notices": previous,
    }
