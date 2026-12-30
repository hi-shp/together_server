"""제목 전체의 대괄호와 판단 당시 본문 연결을 검사한다."""

import ast
from datetime import datetime
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch
from together.notices.intelligence.text import requires_department_evidence, normalize_title
from together.notices.history import comparison_title, calculate_similarity, candidate_title_similarities
from together.notices.intelligence.context import duplicate_context, department_conditions_differ
from together.notices.intelligence.prompts import duplicate_request
from together.operations.events import duplicate_review, duplicate_review_reason


class ContextTests(unittest.TestCase):
    def test_event_name_inside_brackets_with_generic_tail_is_preserved(self):
        title = "[ 2026 Arise Together : 문제해결 프로젝트 ] 모집 안내"
        self.assertIn("arisetogether", comparison_title(title))
        candidates = ["[홍보·안내] SSAFY 17기 모집 안내", "[현장실습지원센터] 26겨울계절학기 참여학생 모집 안내", "[글로컬 3-2-2] 「2026 Arise Together_ 문제해결 프로젝트」안내"]
        ranked = candidate_title_similarities(title, candidates)
        self.assertEqual(ranked[0][1], comparison_title(candidates[-1]))

    def test_same_named_cohort_is_retrieved_before_shorter_information_sessions(self):
        title = "삼성청년SW·AI아카데미(SSAFY) 사무국 - SSAFY AI인재 양성 17기 교육생 모집"
        previous = "[삼성청년SW,AI아카데미] AI역량부터 취업까지 한 번에 준비할 기회! 삼성이 만든 AI교육 SSAFY! 17기 모집 시작(~11/9)"
        candidates = ["삼성청년 SW·AI 아카데미(SSAFY) 설명회 안내", "삼성청년 SW·AI 아카데미(SSAFY) 설명회 안내 및 홍보", "삼성청년 SW·AI 아카데미(SSAFY) 설명회 일정 안내", previous]
        self.assertIn(comparison_title(previous), [value for _, value in candidate_title_similarities(title, candidates)])

    def test_brackets_around_the_whole_title_keep_the_event_name(self):
        first = "[기타] [2026 경기도 친환경차 부품개발 인력양성 교육생 모집]"
        second = "[공지] [2026 전혀 다른 창업 프로그램 모집]"
        self.assertIn("친환경차", comparison_title(first))
        self.assertLess(
            calculate_similarity(comparison_title(first), comparison_title(second)), 1
        )
        self.assertEqual(comparison_title(first, "legacy"), "")

    def test_current_later_observation_is_not_used_as_old_candidate_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            folder = root / ".runtime/intelligence"
            folder.mkdir(parents=True)
            with sqlite3.connect(folder / "observations.sqlite3") as db:
                db.execute(
                    "CREATE TABLE notices (id INTEGER PRIMARY KEY, observed_at TEXT,title TEXT,source_url TEXT,department TEXT,body_excerpt TEXT)"
                )
                db.executemany(
                    "INSERT INTO notices VALUES (?,?,?,?,?,?)",
                    [
                        (
                            1,
                            "2026-10-27T10:00:00",
                            "영어 프로그램",
                            "https://example.invalid/old",
                            "기존 학과",
                            "기존 일정 " * 50,
                        ),
                        (
                            2,
                            "2026-10-27T11:00:00",
                            "영어 프로그램",
                            "https://example.invalid/new",
                            "다른 학과",
                            "나중 일정 " * 50,
                        ),
                    ],
                )
            ann = types.SimpleNamespace(
                title="영어 프로그램",
                url="https://example.invalid/current",
                content_text="현재 일정 " * 50,
            )
            data = duplicate_context(
                ann,
                "현재 학과",
                ["영어 프로그램"],
                {"영어 프로그램": datetime(2026, 10, 27, 10, 1)},
                root,
            )
            self.assertEqual(
                data["recent_notices"][0]["source_url"], "https://example.invalid/old"
            )
            self.assertIn("기존 일정", data["recent_notices"][0]["body_excerpt"])

    def test_uncertain_title_decision_uses_bodies_before_returning_a_final_result(self):
        source = (
            Path(__file__).resolve().parents[1]
            / "together/integrations/openai_client.py"
        )
        tree = ast.parse(source.read_text(encoding="utf-8"))
        fn = next(
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "check_title_similarity"
        )
        decision = MagicMock(
            side_effect=[
                {
                    "relation": "same_event",
                    "matched_index": 0,
                    "reason": "프로그램 일정과 대상 일치",
                },
            ]
        )
        provider = MagicMock(
            return_value={
                "new_notice": {"body_excerpt": "이번 본문"},
                "recent_notices": [{"body_excerpt": "기존 본문"}],
            }
        )
        accounting = MagicMock()
        scope = {
            "requires_department_evidence": lambda _: False,
            "normalize_title": normalize_title,
            "occurrence_conflict": lambda a, b: None,
            "duplicate_request": duplicate_request,
            "_decision": decision,
            "DUPLICATE_MODEL": "test",
            "BASE_DIR": "test",
            "ApiAccounting": MagicMock(return_value=accounting),
            "duplicate_review": duplicate_review,
            "duplicate_review_reason": duplicate_review_reason,
            "department_conditions_differ": department_conditions_differ,
            "re": re,
        }
        exec(
            compile(ast.Module(body=[fn], type_ignores=[]), str(source), "exec"), scope
        )
        self.assertEqual(
            scope["check_title_similarity"](
                "이번", ["기존"], context_provider=provider
            ),
            "중복",
        )
        self.assertEqual(decision.call_count, 1)
        payload = json.loads(
            decision.call_args_list[0].args[1]["messages"][1]["content"]
        )
        self.assertEqual(payload["new_notice"]["body_excerpt"], "이번 본문")
        self.assertIn("GPT 본문 검토", duplicate_review.get())
        duplicate_review.set("")
        duplicate_review_reason.set("")

    def protected_checker(self):
        source=Path(__file__).resolve().parents[1]/'together/integrations/openai_client.py'
        fn=next(n for n in ast.parse(source.read_text(encoding='utf-8')).body if isinstance(n,ast.FunctionDef) and n.name=='check_title_similarity')
        decision=MagicMock()
        scope={'requires_department_evidence':requires_department_evidence,'normalize_title':normalize_title,'occurrence_conflict':lambda a,b:None,'duplicate_request':duplicate_request,'department_conditions_differ':department_conditions_differ,'_decision':decision,'DUPLICATE_MODEL':'test','BASE_DIR':'test','ApiAccounting':MagicMock(),'duplicate_review':duplicate_review,'duplicate_review_reason':duplicate_review_reason,'re':re}
        exec(compile(ast.Module(body=[fn],type_ignores=[]),str(source),'exec'),scope)
        return scope['check_title_similarity'],decision

    def test_each_candidate_is_checked_without_skipping_the_second(self):
        check, decision = self.protected_checker()
        decision.side_effect = [
            {"relation": "different_event", "matched_index": -1, "reason": "다른 행사"},
            {"relation": "same_event", "matched_index": 0, "reason": "본문 일정 일치"},
        ]
        provider = MagicMock(return_value=None)
        self.assertEqual(check("신규 행사", ["첫 후보", "둘째 후보", "셋째 후보"], context_provider=provider), "중복")
        self.assertEqual(decision.call_count, 2)
        self.assertEqual([call.args[0] for call in provider.call_args_list], [["첫 후보"], ["둘째 후보"]])
        payloads = [json.loads(call.args[1]["messages"][1]["content"]) for call in decision.call_args_list]
        self.assertEqual([p["candidate_titles"] for p in payloads], [["첫 후보"], ["둘째 후보"]])

    def test_all_three_different_candidates_are_reviewed(self):
        check, decision = self.protected_checker()
        decision.return_value = {"relation": "different_event", "matched_index": -1, "reason": "별도 행사"}
        self.assertEqual(check("신규 행사", ["가", "나", "다"]), "중복 아님")
        self.assertEqual(decision.call_count, 3)

    def test_different_explicit_hiring_employer_is_rejected_before_model_suppression(self):
        check,decision=self.protected_checker()
        first='(재)부산대학교발전재단 사무원 서류전형 합격자 공고 및 면접전형 일정 안내'
        other='부산대학교 학생성공개발원 국립대학육성사업 사무원 공개채용시험 서류전형 합격자 공고 및 면접전형 일정 안내'
        decision.return_value={'relation':'same_event','matched_index':0,'reason':'잘못된 동일 판단'}
        self.assertEqual(check(first,[other]),'중복 아님')
        decision.assert_not_called()

    def test_common_course_registration_compares_bodies_but_preserves_department_conditions(self):
        check,decision=self.protected_checker()
        title='2026학년도 겨울 계절·도약수업 개설강좌 확정 및 수강신청(대기순번제) 안내'
        body='부산대학교 겨울계절수업 공통 개설강좌 확정, 11월 13일부터 17일까지 수강신청. '*5
        context={'new_notice':{'department':'나노에너지공학과','body_excerpt':body},'recent_notices':[{'title':title,'department':'나노메카트로닉스공학과','body_excerpt':body}]}
        decision.return_value={'relation':'same_event','matched_index':0,'reason':'대학 공통 일정과 신청 조건 일치'}
        self.assertEqual(check(title,[title],context_provider=lambda _:context),'중복')
        decision.assert_called_once();decision.reset_mock()
        context['new_notice']['body_excerpt']='나노에너지공학과 학생은 3학년만 이수 인정하며 별도로 신청서를 제출합니다. '+body
        self.assertEqual(check(title,[title],context_provider=lambda _:context),'중복 아님')
        decision.assert_not_called()

    def test_different_official_hiring_dates_do_not_reach_model_suppression(self):
        check, decision = self.protected_checker()
        title = '부산대학교 연구처 연구안보센터 계약직원 공개채용 공고'
        common = '연구안보센터 전임연구원을 다음과 같이 공개 모집합니다. ' * 4
        context = {'new_notice': {'body_excerpt': common + '2026. 11. 17. 부산대학교 연구처장'}, 'recent_notices': [{'title': title, 'body_excerpt': common + '2026. 11. 3. 부산대학교 연구처장'}]}
        decision.return_value = {'relation': 'same_event', 'matched_index': 0, 'reason': '같은 제목이라는 오판'}
        self.assertEqual(check(title, [title], context_provider=lambda _: context), '중복 아님')
        decision.assert_not_called()

    def test_common_wish_list_registration_compares_actual_bodies(self):
        check, decision = self.protected_checker()
        title = '2026학년도 겨울계절·도약수업 희망과목담기 및 수강신청 안내'
        body = '부산대학교 공통 일정: 희망과목담기 11월 11일, 수강신청 11월 13일부터 17일까지. ' * 4
        context = {'new_notice': {'department': '영어영문학과', 'body_excerpt': body}, 'recent_notices': [{'title': title, 'department': '사학과', 'body_excerpt': body}]}
        decision.return_value = {'relation': 'same_event', 'matched_index': 0, 'reason': '대학 공통 일정과 신청 조건 일치'}
        self.assertEqual(check(title, [title], context_provider=lambda _: context), '중복')
        decision.assert_called_once()

    def test_unnamed_local_office_cutoff_preserves_exchange_notice(self):
        from together.notices.intelligence.context import department_conditions_differ
        body = '겨울계절수업 고려대학교·성균관대학교·울산대학교 공통 교류수학 일정. ' * 5
        context = {'new_notice': {'department': '생명과학과', 'body_excerpt': '희망하는 경우 11/2(월)까지 서류를 메일 또는 직접 제출. 제출처: 학과사무실. 제출서류: 수학신청원, 성적증명서. ' + body}, 'recent_notices': [{'department': '의생명융합공학부', 'body_excerpt': body}]}
        self.assertTrue(department_conditions_differ(context))

    def test_identical_local_submission_instruction_is_not_a_difference(self):
        from together.notices.intelligence.context import department_conditions_differ
        body = '학생은 11/2까지 제출처: 학과사무실에 수학신청원 제출. 제출서류와 공통 일정을 확인하세요.'
        self.assertFalse(department_conditions_differ({'new_notice': {'body_excerpt': body}, 'recent_notices': [{'body_excerpt': body}]}))

    def test_common_office_inquiry_does_not_borrow_the_next_section_deadline(self):
        common = '언어교육원 홈페이지에서 신청. 수강자격은 증명서 제출자 또는 면접 통과자.'
        old = '경영학과 대학원생은 학과사무실로 문의하신 후 수강 신청 바람. 4. 제출서류: 수강신청 마감일까지 어학성적 제출. ' + common
        context = {'new_notice': {'department': '의류학과', 'body_excerpt': common},
                   'recent_notices': [{'department': '수학과', 'body_excerpt': old}]}
        self.assertFalse(department_conditions_differ(context))
        context['recent_notices'][0]['body_excerpt'] = '학과사무실로 문의 후 11/2까지 서류 제출. ' + common
        self.assertTrue(department_conditions_differ(context))

    def test_common_course_registration_with_missing_body_keeps_first_notice(self):
        check,decision=self.protected_checker()
        title='2026학년도 겨울 계절·도약수업 개설강좌 확정 및 수강신청 안내'
        self.assertEqual(check(title,[title]),'중복 아님')
        decision.assert_not_called()

    def test_common_course_cancellation_is_reviewed_but_local_conditions_are_kept(self):
        check, decision = self.protected_checker()
        title = '2026학년도 겨울 계절·도약수업 2차 폐강 및 수강정정 안내'
        body = '부산대학교 공통 2차 폐강 및 수강정정 기간 12월 4일부터 7일까지. ' * 4
        context = {'new_notice': {'department': '수학과', 'body_excerpt': body},
                   'recent_notices': [{'title': title, 'department': '물리학과', 'body_excerpt': body}]}
        decision.return_value = {'relation': 'same_event', 'matched_index': 0, 'reason': '공통 일정과 대상 일치'}
        self.assertEqual(check(title, [title], context_provider=lambda _: context), '중복')
        decision.assert_called_once()
        decision.reset_mock()
        context['new_notice']['body_excerpt'] = '수학과 학생은 3학년만 이수 인정하며 별도로 신청서를 제출합니다. ' + body
        self.assertEqual(check(title, [title], context_provider=lambda _: context), '중복 아님')
        decision.assert_not_called()

    def test_common_course_cancellation_without_body_keeps_first_notice(self):
        check, decision = self.protected_checker()
        title = '2026학년도 겨울 계절·도약수업 2차 폐강 및 수강정정 안내'
        self.assertEqual(check(title, [title]), '중복 아님')
        decision.assert_not_called()

    def test_common_language_course_is_reviewed_across_departments(self):
        check, decision = self.protected_checker()
        title = '2026학년도 겨울학기 대학원 학위청구 외국어시험(영어) 대체강좌 수강생 모집'
        body = '언어교육원 대학원 전체 공통 강좌, 12월 1일부터 11일까지 홈페이지 신청. ' * 5
        context = {'new_notice': {'department': '화학교육과', 'body_excerpt': body},
                   'recent_notices': [{'title': title, 'department': '수학과', 'body_excerpt': body}]}
        decision.return_value = {'relation': 'same_event', 'matched_index': 0, 'reason': '같은 영어 과정·접수·대상·일정'}
        self.assertEqual(check(title, [title], context_provider=lambda _: context), '중복')
        decision.assert_called_once()
        decision.reset_mock()
        context['new_notice']['body_excerpt'] = '화학교육과 학생은 학과에 신청서 제출, 3학년만 이수 인정. ' + body
        self.assertEqual(check(title, [title], context_provider=lambda _: context), '중복 아님')
        decision.assert_not_called()

    def test_language_courses_keep_missing_body_and_different_language_or_term(self):
        check, decision = self.protected_checker()
        title = '2026학년도 겨울학기 대학원 학위청구 외국어시험(영어) 대체강좌 수강생 모집'
        decision.return_value = {'relation': 'same_event', 'matched_index': 0, 'reason': '잘못된 일치'}
        for candidate in (title, title.replace('영어', '한국어'), title.replace('겨울', '여름')):
            self.assertEqual(check(title, [candidate]), '중복 아님')
        decision.assert_not_called()

    def test_shortened_degree_language_title_still_requires_body_review(self):
        check, decision = self.protected_checker()
        title = '2026학년도 겨울학기 대학원 학위청구 대체강좌(영어) 수강생 모집 안내'
        previous = '2026학년도 겨울학기 대학원 학위청구 외국어시험(영어) 대체강좌 수강생 모집'
        body = '대학원 공통 영어 대체강좌. 12월 1~11일 언어교육원 홈페이지 신청, 180명. ' * 5
        context = {'new_notice': {'department': '수소미래에너지융합전공', 'body_excerpt': body},
                   'recent_notices': [{'title': previous, 'department': '수학과', 'body_excerpt': body}]}
        decision.return_value = {'relation': 'same_event', 'matched_index': 0, 'reason': '대상·접수·강의일정 일치'}
        self.assertEqual(check(title, [previous], context_provider=lambda _: context), '중복')
        decision.assert_called_once()
        decision.reset_mock()
        self.assertEqual(check(title, [previous]), '중복 아님')
        decision.assert_not_called()
        context['new_notice']['body_excerpt'] = '수소미래에너지융합전공 학생은 전공사무실에 신청서 제출, 3학년만 이수 인정. ' + body
        self.assertEqual(check(title, [previous], context_provider=lambda _: context), '중복 아님')
        decision.assert_not_called()

    def test_language_mismatch_is_excluded_even_with_shortened_title(self):
        from together.notices.intelligence.focus import focus_conflict
        check, decision = self.protected_checker()
        english = '2026학년도 겨울학기 대학원 학위청구 대체강좌(영어) 수강생 모집 안내'
        korean = '2026학년도 겨울학기 대학원 학위청구 외국어시험(한국어) 대체강좌 수강생 모집'
        body = '언어교육원 신청 및 강의일정 안내. ' * 10
        provider = lambda _: {'new_notice': {'body_excerpt': body}, 'recent_notices': [{'body_excerpt': body}]}
        self.assertEqual(focus_conflict(english, korean), 'substitute_course_language_conflict')
        self.assertEqual(check(english, [korean], context_provider=provider), '중복 아님')
        decision.assert_not_called()

    def test_actual_representative_ranking_does_not_starve_same_language(self):
        korean = '2026학년도 겨울학기 대학원 학위청구 외국어시험(한국어) 대체강좌 수강생 모집'
        english = korean.replace('한국어', '영어')
        previous = '2026학년도 겨울학기 대학원 학위청구 외국어시험 대체강좌 (한국어) 수강생 모집'
        candidates = [english, english, '[대학원] ' + english + ' 안내', previous]
        ranked = candidate_title_similarities(korean, candidates)
        self.assertEqual([v for _, v in ranked], [comparison_title(previous)])

    def test_recheck_without_candidates_clears_previous_reason_and_match(self):
        from together.operations.events import duplicate_match
        check, decision = self.protected_checker()
        duplicate_review_reason.set('앞선 후보와 일치한다는 오래된 근거')
        duplicate_match.set({'title': '이전 후보', 'source_url': 'https://school.invalid/old'})
        self.assertEqual(check('새로운 공지', []), '중복 아님')
        self.assertEqual(duplicate_review_reason.get(), '')
        self.assertIsNone(duplicate_match.get())
        decision.assert_not_called()

    def test_later_candidate_failure_is_not_reported_as_a_complete_review(self):
        check, decision = self.protected_checker()
        decision.side_effect = [{"relation": "different_event", "matched_index": -1}, RuntimeError("API unavailable")]
        with self.assertRaises(RuntimeError):
            check("신규 행사", ["가", "나"])
        self.assertEqual(decision.call_count, 2)

    def test_same_scholarship_title_keeps_different_department_submission(self):
        check,decision=self.protected_checker();title='2027년도 한국지도자육성장학재단 장학생 선발 안내'
        context={'new_notice':{'source_url':'https://school.invalid/department-b'},'recent_notices':[{'title':title,'source_url':'https://school.invalid/department-a'}]}
        self.assertEqual(check(title,[title],context_provider=lambda _:context),'중복 아님')
        decision.assert_not_called()

    def test_retry_of_same_department_source_and_title_is_duplicate(self):
        check,decision=self.protected_checker();title='2026학년도 치의학과 학위청구논문 발표 계획'
        context={'new_notice':{'source_url':'https://school.invalid/same'},'recent_notices':[{'title':title,'source_url':'https://school.invalid/same'}]}
        self.assertEqual(check(title,[title],context_provider=lambda _:context),'중복')
        decision.assert_not_called()

    def test_common_internship_uses_both_bodies_instead_of_skipping_every_department(self):
        check, decision = self.protected_checker()
        title = "2026학년도 겨울계절학기 현장실습학기제 학생 모집 및 수강신청 안내"
        body = "현장실습지원센터 공통 운영 일정 12월 23일부터 2월 28일까지. 학생 모집 11월 20일부터 24일까지. " * 3
        context = {"new_notice": {"source_url": "https://school.invalid/new", "body_excerpt": body}, "recent_notices": [{"title": title, "source_url": "https://school.invalid/old", "body_excerpt": body}]}
        decision.return_value = {"relation": "same_event", "matched_index": 0, "reason": "동일 공통 운영 일정과 신청 조건"}
        self.assertEqual(check(title, [title], context_provider=lambda _: context), "중복")
        decision.assert_called_once()
        payload = json.loads(decision.call_args.args[1]["messages"][1]["content"])
        self.assertEqual(payload["candidates"][0]["body_excerpt"], body)

    def test_common_internship_without_both_bodies_does_not_merge(self):
        check, decision = self.protected_checker()
        title = "2026학년도 겨울계절학기 현장실습학기제 학생 모집 및 수강신청 안내"
        self.assertEqual(check(title, [title]), "중복 아님")
        decision.assert_not_called()

    def test_common_exchange_notice_uses_both_bodies_instead_of_skipping_departments(self):
        check, decision = self.protected_checker()
        title = "2026학년도 겨울계절수업 교류 수학 안내 [한양대, 서울시립대, 고려대]"
        body = (
            "한양대학교 서울시립대학교 고려대학교 겨울계절수업 교류 수학을 안내합니다. "
            "추천기한과 수업기간 및 수학신청자 정보 입력 절차는 다음과 같습니다. "
        ) * 4
        context = {
            "new_notice": {
                "source_url": "https://department-a.invalid/notice",
                "department": "실내환경디자인학과",
                "body_excerpt": body,
            },
            "recent_notices": [
                {
                    "title": title,
                    "source_url": "https://department-b.invalid/notice",
                    "department": "물리학과(학부)",
                    "body_excerpt": body,
                }
            ],
        }
        decision.return_value = {
            "relation": "same_event",
            "matched_index": 0,
            "reason": "같은 대학·추천기한·수업기간과 신청 절차",
        }
        self.assertEqual(
            check(title, [title], context_provider=lambda _: context), "중복"
        )
        decision.assert_called_once()

    def test_common_exchange_notice_without_both_bodies_remains_separate(self):
        check, decision = self.protected_checker()
        title = "2026학년도 겨울계절수업 교류 수학 안내"
        self.assertEqual(check(title, [title]), "중복 아님")
        decision.assert_not_called()

    def test_department_internship_conditions_can_remain_an_additional_notice(self):
        check, decision = self.protected_checker()
        title = "2026학년도 겨울계절학기 현장실습학기제 학생 모집 및 수강신청 안내"
        context = {"new_notice": {"body_excerpt": "학과별 제출 기한과 학점 인정 조건이 있습니다. " * 10}, "recent_notices": [{"title": title, "body_excerpt": "현장실습지원센터 전체 학생 공통 운영 일정을 안내합니다. " * 10}]}
        decision.return_value = {"relation": "related_update", "matched_index": -1, "reason": "학과별 인정 학점과 제출 기한 추가"}
        self.assertEqual(check(title, [title], context_provider=lambda _: context), "중복 아님")
        self.assertIn("변경·추가 안내", duplicate_review.get())

    def test_department_specific_credit_conditions_are_preserved_even_if_model_would_merge(self):
        check, decision = self.protected_checker()
        title = "2026학년도 겨울계절학기 현장실습학기제 학생 모집 및 수강신청 안내"
        body = "현장실습지원센터 겨울계절학기 운영 일정과 수강신청 절차를 안내합니다. " * 4
        context = {"new_notice": {"department": "경영학과(학부)", "body_excerpt": "경영학과의 현장실습 학점인정은 최대 일반선택 6학점입니다. 전공선택 학점 인정 불가. " + body}, "recent_notices": [{"title": title, "department": "나노에너지공학과", "body_excerpt": body}]}
        decision.return_value = {"relation": "same_event", "matched_index": 0, "reason": "공통 일정 일치"}
        self.assertEqual(check(title, [title], context_provider=lambda _: context), "중복 아님")
        decision.assert_not_called()
        self.assertIn("본문 조건 대조", duplicate_review.get())

    def test_ai_learning_assistant_lecture_is_not_assistant_recruitment(self):
        self.assertFalse(requires_department_evidence('학습전략특강(나만의 AI 학습 조교 설계하기)'))
        self.assertTrue(requires_department_evidence('2027학년도 교육조교 모집 안내'))

    def test_scholarship_is_published_per_department_without_model_review(self):
        from together.notices import history
        title='2027년도 한국지도자육성장학재단 장학생 선발 안내'
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'titles.txt';path.write_text(datetime.now().strftime('%Y-%m-%d %H:%M:%S')+'$'+title+'\n',encoding='utf-8')
            with patch.object(history,'check_title_similarity',return_value='중복 아님') as review:
                self.assertEqual(history.is_recent_title_duplicate(title,str(path)),'중복 아님')
            review.assert_not_called()


    def test_scholarship_program_title_bypasses_history_and_api(self):
        from together.notices import history
        for title in ('2025년 우수학생 국가장학사업 사전신청 안내', '2026학년도 장학 지원 및 추천 안내'):
            with self.subTest(title=title), patch.object(history, 'check_title_similarity') as review, patch.object(history, 'event') as logged:
                self.assertEqual(history.is_recent_title_duplicate(title, '/nonexistent/history.txt'), '중복 아님')
                review.assert_not_called()
                self.assertIn('중복 허용 (장학금,', logged.call_args.args[1])
