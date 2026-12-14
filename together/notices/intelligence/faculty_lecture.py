"""전임교원 공개강의는 같은 채용 제목이어도 전공·일정별 별도 행사다."""
from datetime import timedelta
from pathlib import Path
import re
import sqlite3

from .text import normalize_title, occurrence_conflict


def is_faculty_lecture(title):
    value = normalize_title(title)
    return bool(re.search(r'전임\s*교원', value)
                and re.search(r'신규\s*채용', value)
                and re.search(r'공개\s*강의', value))


def body_key(body):
    return re.sub(r'\s+', '', normalize_title(body or ''))


def same_faculty_lecture(context):
    if not context or len(context.get('recent_notices', [])) != 1:
        return False
    new, old = context.get('new_notice', {}), context['recent_notices'][0]
    a, b = new.get('title', ''), old.get('title', '')
    if not is_faculty_lecture(a) or not is_faculty_lecture(b) or occurrence_conflict(a, b):
        return False
    halves = [re.findall(r'상반기|하반기', title) for title in (a, b)]
    if all(halves) and set(halves[0]).isdisjoint(halves[1]):
        return False
    first, second = body_key(new.get('body_excerpt')), body_key(old.get('body_excerpt'))
    return (len(first) >= 160 and first == second and '...' not in first
            and '초빙분야' in first and re.search(r'일시[:：]', first) is not None
            and re.search(r'장소[:：]', first) is not None
            and re.search(r'(?<!\d)\d{1,2}:\d{2}', first) is not None
            and re.search(r'20\d{2}[.년]\d{1,2}[.월]\d{1,2}', first) is not None)


def lecture_scope(body):
    """학과 전달자가 아닌 실제 주관 전공과 명시한 행사 조건만 읽는다."""
    value = body_key(body)
    if '...' in value:
        return None
    organization = re.search(r'([가-힣A-Za-z·]+(?:학과|학부|전공|교실))(?:에서는|에서)', value)
    field = re.search(r'초빙분야[:：](.*?)(?:\d[.])?일시[:：]', value)
    schedule = re.search(r'일시[:：](.*?)(?:\d[.])?장소[:：]', value)
    place = re.search(r'장소[:：](.*?)(?:\d[.])?문의[:：]', value)
    if not all((organization, field, schedule, place)):
        return None
    date = re.search(r'(20\d{2})[.년](\d{1,2})[.월](\d{1,2})', schedule[1])
    times = re.findall(r'(?<!\d)(\d{1,2}):(\d{2})', schedule[1])
    if not date or not times:
        return None
    department = re.sub(r'^.*?(?:대학원|대학)', '', organization[1])
    return (department, field[1], tuple(map(int,date.groups())),
            tuple((int(h),int(m)) for h,m in times), place[1])


def separate_lecture_conditions(old, new):
    if not is_faculty_lecture(old.title) or not is_faculty_lecture(new.title):
        return False
    context={'new_notice':{'title':new.title,'body_excerpt':new.body_text},
             'recent_notices':[{'title':old.title,'body_excerpt':old.body_text}]}
    if same_faculty_lecture(context):
        return False
    a,b=lecture_scope(old.body_text),lecture_scope(new.body_text)
    halves=[set(re.findall(r'상반기|하반기', title)) for title in (old.title,new.title)]
    return not (a and a==b and not occurrence_conflict(old.title,new.title)
                and not (all(halves) and halves[0].isdisjoint(halves[1])))


def identical_body_entries(announcement, recent_entries, base_dir):
    """기존 1,000개/14일 안에서만 당시 보관한 동일 본문 후보를 먼저 찾는다.

    후보 우선순위일 뿐이며 실제 대표 게시글 확인 없이 생략하지 않는다.
    수집 시각이 아닌 제목 기록 시각을 상한으로 사용해 미래 관측을 배제한다.
    """
    title = getattr(announcement, 'original_title', announcement.title)
    wanted = body_key(getattr(announcement, 'content_text', ''))
    path = Path(base_dir)/'.runtime/intelligence/observations.sqlite3'
    if not is_faculty_lecture(title) or len(wanted) < 160 or not path.exists():
        return []
    found, seen = [], set()
    try:
        with sqlite3.connect('file:'+str(path)+'?mode=ro', uri=True, timeout=0.2) as db:
            for stamp, candidate in recent_entries:
                if candidate in seen or not is_faculty_lecture(candidate):
                    continue
                row = db.execute(
                    'SELECT body_excerpt FROM notices WHERE title=? AND observed_at<=? ORDER BY observed_at DESC,id DESC LIMIT 1',
                    (candidate, (stamp+timedelta(seconds=5)).isoformat(timespec='seconds')),
                ).fetchone()
                if row and same_faculty_lecture({'new_notice':{'title':title,'body_excerpt':wanted},
                    'recent_notices':[{'title':candidate,'body_excerpt':row[0]}]}):
                    found.append((stamp, candidate));seen.add(candidate)
                    if len(found) == 3:
                        break
    except (OSError, sqlite3.Error):
        return []  # Unreadable history is not evidence of a duplicate.
    return found
