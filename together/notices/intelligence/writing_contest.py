"""Compare explicit schedules of on-site writing contests during provider outages."""
import re

from .context import department_conditions_differ
from .text import clean_display_title, identity, occurrence_conflict


def _facts(notice):
    title = clean_display_title(notice.get('title', ''))
    title = re.sub(r'^(?:\[[^]]+\]\s*)+', '', title)
    title = re.sub(r'개최|안내|알림|홍보|참가', '', title)
    core = ''.join(c for c in title if c.isalnum())
    body = re.sub(r'\s+', '', notice.get('body_excerpt', ''))
    dates = set(re.findall(r'(20\d{2})[.년](\d{1,2})[.월](\d{1,2})'
                           r'[.일]?(?:\([월화수목금토일]\))?\d{1,2}:\d{2}[~∼～–-]', body))
    dates = {(int(y), int(m), int(d)) for y, m, d in dates}
    times = set(re.findall(r'(?<!\d)(\d{1,2}:\d{2})[~∼～–-](\d{1,2}:\d{2})', body))
    rooms = set(re.findall(r'[가-힣]{2,12}관\d{2,4}호', body))
    return core, body, dates, times, rooms


def same_writing_contest(context):
    previous = context.get('recent_notices', [])
    if len(previous) != 1:
        return False
    new, old = context.get('new_notice', {}), previous[0]
    titles = [v.get('title', '') for v in (new, old)]
    if not all(re.search(r'글\s*쓰기\s*대회', title) for title in titles):
        return False
    if occurrence_conflict(*titles) or department_conditions_differ(context):
        return False
    rounds = [identity(title)['rounds'] for title in titles]
    if not rounds[0] or rounds[0] != rounds[1]:
        return False
    left, right = _facts(new), _facts(old)
    if left[0] != right[0] or len(left[0]) < 8:
        return False
    # Both sources must explicitly identify the same attendance group and event.
    if not all('부산대학교학부재학생' in value[1] for value in (left, right)):
        return False
    if any(re.search(r'변경|취소|연기|학과사무실|별도접수', value[1]) for value in (left, right)):
        return False
    return bool(left[2] and left[2] == right[2] and left[3] and left[3] == right[3]
                and left[4] and left[4] == right[4])
