import json
import os
import re
import time
from together.operations.events import duplicate_review, duplicate_review_reason

from openai import OpenAI

from together.config import BASE_DIR
from together.notices.intelligence.prompts import category_request, duplicate_request
from together.notices.intelligence.text import (
    occurrence_conflict,
    requires_department_evidence,
    normalize_title,
)
from together.storage.api_usage import ApiAccounting
from together.storage.decision_provider import DecisionProvider, CreditUnavailable, credit_exhausted
from together.storage.decision_samples import observe_decision
from together.storage.fallback_reviews import FallbackReviews
from together.operations.events import notice_context, event
from together.notices.intelligence.context import department_conditions_differ
from together.notices.intelligence.quality import remember_review

from together.notices.intelligence.policy import CATEGORIES


client = OpenAI(api_key=os.getenv("GPT_API_KEY"), timeout=30, max_retries=1)
CATEGORY_MODEL = os.getenv("GPT_CATEGORY_MODEL") or "gpt-5.4-mini-2026-03-17"
DUPLICATE_MODEL = os.getenv("GPT_DUPLICATE_MODEL") or "gpt-5.4-mini-2026-03-17"
_retry_api_at = 0


def _validate(result, request):
    if not isinstance(result, dict):
        raise ValueError("Invalid classification response")
    task = request['response_format']['json_schema']['name']
    if task == 'notice_category':
        if result.get('category') not in (*CATEGORIES, '판단보류') or result.get('notice_type') not in ('notice', 'uncertain', 'personal_or_ad'):
            raise ValueError('Unknown category response')
    elif task == 'duplicate_decision':
        relation = result.get('relation')
        payload = json.loads(request['messages'][-1]['content'])
        index = result.get('matched_index')
        if relation not in ('same_event', 'different_event', 'related_update', 'needs_context') or type(index) is not int:
            raise ValueError('Unknown duplicate response')
        if relation == 'same_event' and not 0 <= index < len(payload['candidate_titles']):
            raise ValueError('Invalid duplicate match index')
    return result


def _decision(model, request, *, require_remote=False):
    global _retry_api_at
    accounting = ApiAccounting(BASE_DIR)
    provider = DecisionProvider(BASE_DIR)
    campaign = None
    observation = None
    reservation = None
    credit_reservation = None
    api_attempted = False
    api_error = None
    try:
        from together.learning.campaign import Campaign
        campaign = Campaign(BASE_DIR)
        observation = campaign.begin(request, notice_context()) if campaign.active else None
    except Exception as exc:
        event('검증', '로컬 비교 자료 준비 실패', console=False, error=type(exc).__name__)
    def compared(result, origin):
        if observation:
            try:
                campaign.finish(observation, result, origin)
            except Exception as exc:
                event('검증', '로컬 비교 결과 보존 실패', console=False, error=type(exc).__name__)
        return result
    cached = accounting.cached(model, request)
    if cached and (cached.get('_local_fallback') or cached.get('_local_primary')):
        cached = None
    if cached is not None:
        observe_decision(BASE_DIR,model,request,cached,'cache',notice_context())
        return compared(cached, 'cache')
    def work_decision():
        from together.integrations.work_client import WorkClient
        result = _validate(WorkClient(BASE_DIR, provider.config).decide(request), request)
        origin = 'work_cache' if result.get('_work_cached') else 'work'
        observe_decision(BASE_DIR, 'work:' + result['_work_model'], request, result, origin, notice_context())
        return compared(result, origin)
    wants_remote = True
    if observation:
        if provider.enabled:
            if provider.exhausted:
                wants_remote = campaign.needs_review(observation, provider.config.get('work_review_below'))
        else:
            wants_remote = campaign.wants_teacher(observation)
    if observation and not require_remote and not wants_remote:
        result = campaign.local_result(observation)
        observe_decision(BASE_DIR, model, request, result, 'local_primary', notice_context())
        return compared(result, 'local_primary')
    response = None
    deferred = False
    try:
        if provider.enabled and provider.exhausted:
            return work_decision()
        if (not require_remote or provider.enabled) and time.monotonic() < _retry_api_at:
            deferred = True
            raise ConnectionError('API recovery probe deferred; crawler continues locally')
        if provider.enabled:
            credit_reservation = provider.reserve(model, request)
        if campaign and campaign.active and not provider.enabled:
            reservation = campaign.reserve(request, model)
            if reservation is None:
                if require_remote:
                    raise RuntimeError('Campaign credit reserve reached; review remains pending')
                from together.notices.intelligence.offline import local_decision
                result = campaign.local_result(observation) if observation else local_decision(request, BASE_DIR)
                observe_decision(BASE_DIR, model, request, result, 'credit_reserve_local', notice_context())
                return compared(result, 'credit_reserve_local')
        api_attempted = True
        api_client = client.with_options(max_retries=0) if provider.enabled else client
        response = api_client.chat.completions.create(
            model=model, max_completion_tokens=500, reasoning_effort="none", **request
        )
        content = response.choices[0].message.content
        if not content or response.choices[0].finish_reason != 'stop':
            raise ValueError('Incomplete classification response')
        result = _validate(json.loads(content), request)
        accounting.record(model, request, response=response)
        observe_decision(BASE_DIR,model,request,result,'api',notice_context(),response)
        _retry_api_at = 0
        return compared(result, 'api')
    except Exception as exc:
        api_error = exc
        if not deferred and (not provider.enabled or api_attempted):
            accounting.record(model, request, response=response, error=exc)
        if provider.enabled:
            if api_attempted and not credit_exhausted(exc):
                _retry_api_at = time.monotonic() + 120
            if credit_exhausted(exc):
                provider.mark_exhausted('provider_confirmed_credit_exhausted')
                event('API', 'API 크레딧 소진 · 이후 불확실 판단은 Work로 전환', console=False)
            if provider.exhausted and observation and not require_remote and not campaign.needs_review(observation, provider.config.get('work_review_below')):
                result = campaign.local_result(observation)
                observe_decision(BASE_DIR, model, request, result, 'local_primary', notice_context())
                return compared(result, 'local_primary')
            # A failed Work session is not retried in this decision. Its durable
            # cooldown and the existing fallback review preserve the request.
            if not provider.exhausted or api_attempted or isinstance(exc, CreditUnavailable):
                try:
                    return work_decision()
                except Exception as work_error:
                    exc = work_error
        _retry_api_at = time.monotonic() + 120
        if require_remote:
            raise
        from together.notices.intelligence.offline import local_decision
        result = campaign.local_result(observation) if observation else local_decision(request, BASE_DIR)
        result.pop('_local_primary', None)
        result['_local_fallback'] = True
        observe_decision(BASE_DIR,model,request,result,'local_fallback',notice_context())
        key = FallbackReviews(BASE_DIR).record(model, request, result, notice_context(), exc)
        event('API', '로컬 대체 판단 · 복구 후 재검토 대기', level='WARN', error=type(exc).__name__, notice_id=key[:10])
        return compared(result, 'local_fallback')
    finally:
        if credit_reservation:
            provider.settle(credit_reservation, response, api_error)
        if campaign and reservation:
            try:
                campaign.settled(reservation, response)
            except Exception as exc:
                event('검증', 'API 비용 확인 기록 보존 실패', console=False, error=type(exc).__name__)


def answer_gpt(user_content):
    title, separator, body = user_content.partition("\n")
    request = category_request(title, CATEGORIES, body if separator else "")
    result = _decision(CATEGORY_MODEL, request)
    category = result.get("category")
    remember_review(user_content, result)
    if category == "판단보류":
        ApiAccounting(BASE_DIR).store(CATEGORY_MODEL, request, result)
        print("분류 보류: 기타 공지사항으로 처리합니다.", flush=True)
        return "해당없음"
    if category not in CATEGORIES:
        raise ValueError("Unknown notice category")
    ApiAccounting(BASE_DIR).store(CATEGORY_MODEL, request, result)
    return category


def check_title_similarity(new_title, recent_titles, *, context_provider=None):
    from together.notices.intelligence.focus import focus_conflict, shared_language_course, shared_dispatch_recruitment
    from together.notices.intelligence.hiring import same_recommendation
    from together.notices.intelligence.faculty_lecture import same_faculty_lecture, is_faculty_lecture
    from together.operations.events import duplicate_match, duplicate_review_reason
    # 대표 원문 재검토도 독립된 판단이다. 앞선 동일 판정의 근거를 남기지 않는다.
    duplicate_review.set("")
    duplicate_review_reason.set("")
    duplicate_match.set(None)
    shared_program = lambda title: "현장실습학기제" in normalize_title(title).replace(" ", "")
    shared_exchange = lambda title: bool(
        re.search(
            r"계절(?:학기|수업).*교류\s*수학",
            normalize_title(title),
        )
    )
    # 대학 전체 계절·도약수업 안내도 본문으로 대조한다. '수강신청'이라는
    # 단어만으로 학과별 별도 공지라고 확정하던 경로는 공통 안내를 복제했다.
    shared_registration = lambda title: bool(
        re.search(r'(?:계절|도약).*(?:(?:개설강좌|희망과목\s*담기).*수강신청|폐강|수강정정)', normalize_title(title))
    )
    shared_notice = lambda title: (
        shared_program(title) or shared_exchange(title) or shared_registration(title)
        or shared_language_course(title) or shared_dispatch_recruitment(title)
    )
    # 학과별 모집은 모델이 동일 제목을 중복으로 판단하더라도 근거 없이 누락하지 않는다.
    if requires_department_evidence(new_title):
        context = context_provider(recent_titles[:3]) if context_provider else None
        if context:
            source = context.get("new_notice", {}).get("source_url")
            if source and any(
                row.get("source_url") == source
                and normalize_title(row.get("title", "")) == normalize_title(new_title)
                for row in context.get("recent_notices", [])
            ):
                duplicate_review.set("같은 원문·제목 재확인")
                duplicate_match.set({'title':new_title,'source_url':source})
                return "중복"
        if not shared_notice(new_title):
            duplicate_review.set("학과별 모집·대상 확인 필요")
            return "중복 아님"
    candidates = [
        title
        for title in recent_titles[:3]
        if not occurrence_conflict(new_title, title)
        and not focus_conflict(new_title,title)
        and (
            not requires_department_evidence(title)
            or (shared_notice(new_title) and shared_notice(title))
        )
    ]
    if not candidates:
        duplicate_review.set("연도·회차·학과 조건에 맞는 후보 없음")
        return "중복 아님"
    used_context = False
    used_model = False
    used_local = False
    used_work = False
    reviews = []
    final_relation = "different_event"
    labels = {
        "same_event": "동일 행사",
        "different_event": "별도 행사",
        "related_update": "변경·추가 안내",
        "needs_context": "동일성 확인 보류",
    }
    for position, candidate in enumerate(candidates):
        context = context_provider([candidate]) if context_provider else None
        if context and context.get('recent_notices'):
            from together.notices.intelligence.writing_contest import same_writing_contest
            if same_writing_contest(context):
                duplicate_match.set({'title': candidate, 'source_url': context['recent_notices'][0].get('source_url', '')})
                duplicate_review_reason.set('같은 글쓰기 대회명·회차와 실제 개최 날짜·시간·강의실·학부 재학생 대상이 모두 일치')
                duplicate_review.set('글쓰기 대회 실제 일정 대조·동일 행사')
                return '중복'
            body_conflict = focus_conflict(
                new_title, candidate,
                context.get('new_notice', {}).get('body_excerpt', ''),
                context['recent_notices'][0].get('body_excerpt', ''),
            )
            if body_conflict:
                final_relation = 'different_event'
                detail = '공식 기관이 기재한 채용 공고일이 서로 달라 별도 모집 회차로 보존' if body_conflict == 'hiring_official_issue_date_conflict' else '같은 기관이어도 명시된 채용 직무가 서로 달라 각각의 첫 공지로 보존' if body_conflict == 'hiring_position_conflict' else '대상 대학·학기·회차가 달라 별도 공지로 보존'
                reviews.append(f'{position}번 후보: {detail}')
                continue
            if same_recommendation(context):
                duplicate_match.set({'title':candidate, 'source_url':context['recent_notices'][0].get('source_url', '')})
                duplicate_review_reason.set('같은 기업의 같은 연장 단계이며 기업소개·직무·근무조건·지원자격·제출기한·유의사항 전체가 일치; 전달 인사말과 첨부 목록만 제외해 대조')
                duplicate_review.set('추천채용 본문 전체 일치·동일 행사')
                return '중복'
            if same_faculty_lecture(context):
                duplicate_match.set({'title':candidate, 'source_url':context['recent_notices'][0].get('source_url', '')})
                duplicate_review_reason.set('같은 전임교원 공개강의이며 참관 안내 본문 전체가 일치; 초빙분야·개최 일시·장소·참관 조건을 포함한 실제 원문으로 대조')
                duplicate_review.set('전임교원 공개강의 본문 전체 일치·동일 행사')
                return '중복'
        if is_faculty_lecture(new_title) and (not context or not context.get('recent_notices')
                or len(context.get('new_notice',{}).get('body_excerpt','').strip()) < 160
                or len(context['recent_notices'][0].get('body_excerpt','').strip()) < 160):
            final_relation = 'needs_context'
            reviews.append(f'{position}번 후보: 제목만 같은 다른 전공 공개강의의 첫 공지를 보호하기 위해 실제 본문 확인 필요')
            continue
        if shared_notice(new_title) and (
            not context
            or len(context.get("new_notice", {}).get("body_excerpt", "").strip()) < 80
            or not any(len(row.get("body_excerpt", "").strip()) >= 80 for row in context.get("recent_notices", []))
        ):
            final_relation = "needs_context"
            reviews.append(f"{position}번 후보: 학과별 조건을 대조할 본문 부족")
            continue
        from together.notices.intelligence.dispatch import cutoff_conflict
        if shared_notice(new_title) and (department_conditions_differ(context)
                or (shared_dispatch_recruitment(new_title) and cutoff_conflict(context))):
            final_relation = "related_update"
            reviews.append(f"{position}번 후보: 학과별 학생 지원·제출 마감 또는 학점 조건 추가")
            continue
        used_context = used_context or bool(context)
        request = duplicate_request(new_title, [candidate], context)
        used_model = True
        result = _decision(DUPLICATE_MODEL, request)
        used_local = used_local or bool(result.get('_local_fallback') or result.get('_local_primary'))
        used_work = used_work or bool(result.get('_work_remote'))
        relation = result.get("relation")
        if relation not in labels:
            raise ValueError("Unknown duplicate relation")
        if relation == "same_event" and (
            type(result.get("matched_index")) is not int
            or result["matched_index"] != 0
        ):
            raise ValueError("Invalid duplicate match index")
        ApiAccounting(BASE_DIR).store(DUPLICATE_MODEL, request, result)
        reviews.append(f"{position}번 후보: {result.get('reason', '')}")
        if relation == "same_event":
            old=(context.get('recent_notices') or [{}])[0] if context else {}
            duplicate_match.set({'title':candidate,'source_url':old.get('source_url','')})
            final_relation = relation
            break
        if relation in ("related_update", "needs_context"):
            final_relation = relation
    duplicate_review_reason.set(" / ".join(reviews))
    duplicate_review.set(
        ("로컬 대체·" if used_local else "Work 본문 검토·" if used_work and used_context else "Work 후보 검토·" if used_work else "본문 조건 대조·" if not used_model else "GPT 본문 검토·" if used_context else "GPT 후보 검토·")
        + labels[final_relation]
    )
    return "중복" if final_relation == "same_event" else "중복 아님"
