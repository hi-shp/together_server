"""공동 추천채용 전달문의 후보 선택과 동일 본문 확인.

기업/연장 단계는 후보 순서에만 쓴다. 생략은 모집조건 전체가 같고
기존 대표 게시글까지 확인한 경우에만 가능하다.
"""
import re

from .text import normalize_title, occurrence_conflict


def recommendation_title(title):
    value = normalize_title(title).lstrip('⭐★☆ ')
    value = re.sub(r'^\[(?:학생성공개발원|취업정보|취업|학부|학사)\]\s*', '', value)
    match = re.match(r'(?:\(\s*주\s*\)|주식회사)\s*(.+?)\s*추천\s*(?:채용|애용)', value)
    if not match:
        return None
    employer = re.sub(r'\s+', '', match[1]).casefold()
    if not employer or len(employer) > 40:
        return None
    key = re.sub(r'\s+', '', value).replace('추천애용', '추천채용')
    key = re.sub(r'안내$', '', key)
    return {'employer': employer, 'extended': '연장' in value, 'alias_key': key}


def _recommendation_core(title, body):
    info = recommendation_title(title)
    if not info:
        return None
    value = re.sub(r'\s+', '', normalize_title(body))
    start = re.search(r'1[.、]기업소개', value)
    if not start:
        return None
    prefix = value[:start.start()]
    # Only known forwarding greetings may be discarded. A department deadline,
    # eligibility restriction, or any unknown preamble remains substantive.
    employer = re.escape(info['employer'])
    prefix = re.sub(r'\(주\)' + employer + r'(?:신입사원)?추천채용을(?:아래와같이)?(?:안내드립니다|알려드립니다|알려드리니)', '', prefix, flags=re.I)
    for greeting in ('소속학생이지원할수있도록학과홈페이지등을통해적극적으로안내하여주시기바랍니다',
                     '많은학생들의관심과적극적인지원바랍니다', '자세한사항은붙임참고바람', '(연장)'):
        prefix = prefix.replace(greeting, '')
    if re.sub(r'[.*,:;·]', '', prefix):
        return None
    value = value[start.start():]
    # The forwarding attachment inventory is not the recruitment terms. Do not
    # discard an arbitrary suffix or a local instruction after that inventory.
    tail = re.search(r'붙임1[.]', value)
    if tail:
        inventory = value[tail.start():]
        if not re.fullmatch(r'붙임1[.]개인정보수집[·ㆍ]이용및제3자제공동의서1부[.]2[.]추천채용지원자명단1부[.]3[.]추천채용의뢰서1부[.]끝[.]?', inventory):
            return None
        value = value[:tail.start()]
    # Require the full shared template, including the explicit submission date,
    # working conditions, qualifications and all notices; no similarity cutoff.
    if (len(value) < 300 or not all(token in value for token in
            ('기업소개', '근무조건', '추천개요', '지원방법', '제출기한', '유의사항'))
            or not re.search(r'제출기한.{0,12}\d{1,2}[.]\d{1,2}[.]', value)):
        return None
    return value


def same_recommendation(context):
    if not context or len(context.get('recent_notices', [])) != 1:
        return False
    new, old = context.get('new_notice', {}), context['recent_notices'][0]
    first, second = recommendation_title(new.get('title', '')), recommendation_title(old.get('title', ''))
    if (not first or not second or first['employer'] != second['employer']
            or first['extended'] != second['extended']
            or occurrence_conflict(new['title'], old['title'])):
        return False
    a = _recommendation_core(new['title'], new.get('body_excerpt', ''))
    b = _recommendation_core(old['title'], old.get('body_excerpt', ''))
    return bool(a and b and a == b)
