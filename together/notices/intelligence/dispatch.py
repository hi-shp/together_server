"""단기파견 공통 계획과 전달 학과의 신청 조건을 함께 보존한다."""
import re

PLAN_MARKER = '\n[단기파견 첨부 운영계획 근거; 전체 첨부 판독을 뜻하지 않음]\n'
_DATE = re.compile(r'(?<!\d)(1[0-2]|0?[1-9])[./월](3[01]|[12]\d|0?[1-9])'
                   r'(?:[.일])?(?:\([월화수목금토일]\))?(?:((?:2[0-3]|[01]?\d):[0-5]\d))?')


def student_cutoffs(text):
    """학생의 지원 마감만 읽는다. 행정 부서의 공문 전달 기한은 제외한다."""
    value = re.sub(r'\s+', '', str(text or '')).casefold()
    cutoffs = set()
    dates = list(_DATE.finditer(value))
    for index, match in enumerate(dates):
        end = dates[index+1].start() if index+1 < len(dates) else len(value)
        after = value[match.end():min(end, match.end()+95)]
        if re.search(r'공문|인편|단과대학추천|단과대학→국제처', after):
            continue
        if (re.match(r'(?:까지)?(?:지원을완료|지원하시|지원해|신청하시|신청해|제출하시)', after)
                or re.search(r'on[-–]?line지원|온라인(?:지원|접수)', after)):
            cutoffs.add((int(match[1]), int(match[2]), match[3] or ''))
    return cutoffs


def cutoff_conflict(context):
    compatible = lambda a, b: a[:2] == b[:2] and (not a[2] or not b[2] or a[2] == b[2])
    notices = [context.get('new_notice', {}), *context.get('recent_notices', [])]
    source_cutoffs = []
    for notice in notices:
        original, marker, plan = notice.get('body_excerpt', '').partition(PLAN_MARKER)
        own = student_cutoffs(original)
        common = student_cutoffs(plan) if marker else set()
        # Preserve an explicit earlier department deadline even if the shared
        # timetable appears again in the same body and the attachment is identical.
        if common and any(not any(compatible(v, other) for other in common) for v in own):
            return True
        source_cutoffs.append(own)
    if not source_cutoffs or not source_cutoffs[0]:
        return False
    current = source_cutoffs[0]
    return any(previous and (
        any(not any(compatible(v, other) for other in previous) for v in current)
        or any(not any(compatible(v, other) for other in current) for v in previous))
        for previous in source_cutoffs[1:])


def plan_name(name):
    # 대학별 홍보자료·지침·지원서·이미지·ZIP은 운영계획과 구분한다.
    value = re.sub(r'\s+', '', str(name))
    return bool(re.search(r'운영계획|선발요강|모집요강', value)
                and re.search(r'\.(?:hwpx?|pdf)(?:\b|$)', value, re.I))


def plan_excerpt(text):
    """문서 첫머리 외에도 표 중간의 지원자격·학생/행정 일정을 남긴다."""
    value = ' '.join(str(text or '').split())
    spans = [(0, min(950, len(value)))]
    for match in re.finditer(r'선발\s*대상|지원\s*자격|진행\s*일정|추진\s*일정|'
                             r'On\s*[-–]?\s*line|서류\s*제출|단과대학\s*추천|'
                             r'단과대학\s*[→⇒]|학과\s*(?:사무실|행정실)', value, re.I):
        spans.append((max(0, match.start()-180), min(len(value), match.end()+600)))
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return '\n…\n'.join(value[start:end] for start, end in merged)[:4200]


def dispatch_excerpt(text):
    original, marker, plans = str(text or '').partition(PLAN_MARKER)
    # 학교 원문 오기까지 지우지 않는다. 문서 근거와 별도로 제시한다.
    if len(original) > 2400:
        original = original[:1600] + '\n…\n' + original[-800:]
    return original + (marker + plans if marker else '')
