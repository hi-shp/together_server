import importlib.util
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from together.notices import history
from together.notices.intelligence.hiring import recommendation_title, same_recommendation
from together.operations.events import duplicate_match

_spec = importlib.util.spec_from_file_location(
    'recommendation_test_api', Path(__file__).resolve().parents[1]/'together/integrations/openai_client.py')
api = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(api)


class RecommendationTests(unittest.TestCase):
    title = '[학생성공개발원] (주)예시기업 추천채용 연장'
    variant = '(주) 예시기업 추천 애용 연장 안내'
    core = ('1.기업소개-기업 서비스 전문기업 안내' + '세부 기업 소개와 근무 환경 안내' * 12
            + '2.근무조건 홍보관 도슨트 정규직 구미시 3800만원'
            + '3.추천개요 기졸업자 또는 2027년 2월 졸업예정자 영어 자격'
            + '4.추천혜택 서류전형 면제 5.지원방법 이메일 제출'
            + "가.제출기한：'26.12.29.(화)23:59까지 나.제출서류 이력서"
            + '6.유의사항 기업 내부 사정에 따라 전형일정이 변경될 수 있음')

    def context(self, new_body=None, old_body=None, new_title=None, old_title=None):
        return {'new_notice': {'title':new_title or self.variant, 'body_excerpt':new_body or self.core},
                'recent_notices':[{'title':old_title or self.title, 'body_excerpt':old_body or self.core,
                                   'source_url':'https://dept.pusan.ac.kr/bbs/dept/1/2/artclView.do'}]}

    def test_employer_and_extension_candidate_survive_three_initial_aliases(self):
        titles = ['(주) 예시기업 추천 채용 안내', '(주)예시기업 추천채용 안내',
                  '[취업정보] (주)예시기업 추천채용 안내', self.title]
        scored = history.candidate_title_similarities(self.variant, titles)
        self.assertEqual(scored[0][1], history.comparison_title(self.title))
        self.assertEqual(len(scored), 2)

    def test_typo_only_changes_comparison_not_original_title(self):
        self.assertEqual(recommendation_title(self.variant)['employer'], '예시기업')
        self.assertTrue(same_recommendation(self.context()))
        self.assertIn('애용', self.variant)

    def test_only_known_forwarding_greetings_and_inventory_are_ignored(self):
        prefix = '㈜예시기업 신입사원 추천채용을 안내드립니다.(연장)많은 학생들의 관심과 적극적인 지원 바랍니다.**자세한 사항은 붙임 참고 바람'
        tail = '붙임 1. 개인정보 수집·이용 및 제3자 제공 동의서 1부.2. 추천채용 지원자 명단 1부.３. 추천채용 의뢰서 1부. 끝.'
        self.assertTrue(same_recommendation(self.context(new_body=prefix+self.core+tail)))

    def test_changed_deadline_role_or_eligibility_is_not_exact_duplicate(self):
        for old in (self.core.replace('12.29.', '12.3.'), self.core.replace('도슨트', '개발자'),
                    self.core.replace('기졸업자 또는 ', ''), self.core.replace('3800만원', '4000만원')):
            self.assertFalse(same_recommendation(self.context(old_body=old)))

    def test_unknown_local_conditions_or_extra_tail_are_not_discarded(self):
        for body in ('우리 학과는 12월 20일까지 제출.'+self.core,
                     '영어영문학과 학생만 지원가능.'+self.core,
                     self.core+'붙임 1. 추가 지원조건 안내. 끝.'):
            self.assertFalse(same_recommendation(self.context(new_body=body)))

    def test_other_company_year_or_initial_round_not_merged(self):
        for old in (self.title.replace('예시기업','다른기업'), self.title.replace('연장','안내'),
                    '2025년 '+self.title):
            new = '2026년 '+self.variant if old.startswith('2025') else self.variant
            self.assertFalse(same_recommendation(self.context(new_title=new, old_title=old)))

    def test_missing_or_truncated_body_never_proves_same_recruitment(self):
        self.assertFalse(same_recommendation(self.context(old_body='제출기한 12.29.')))
        self.assertFalse(same_recommendation(None))

    def test_identical_complete_terms_override_wrong_local_update_without_api(self):
        with patch.object(api, '_decision', side_effect=AssertionError('No model needed')):
            result=api.check_title_similarity(self.variant,[self.title],context_provider=lambda _:self.context())
        self.assertEqual(result,'중복')
        self.assertEqual(duplicate_match.get()['source_url'], self.context()['recent_notices'][0]['source_url'])

    def test_same_title_uses_body_before_first_notice_suppression(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/'titles.txt';path.write_text(datetime.now().strftime('%Y-%m-%d %H:%M:%S')+'$'+self.title+'\n',encoding='utf-8')
            with patch.object(history, 'check_title_similarity',return_value='중복 아님') as check:
                result=history.is_recent_title_duplicate(self.title, str(path), announcement=SimpleNamespace(title=self.title))
        self.assertEqual(result,'중복 아님')
        check.assert_called_once()

    def test_duplicate_still_requires_actual_published_representative(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/'titles.txt';path.write_text(datetime.now().strftime('%Y-%m-%d %H:%M:%S')+'$'+self.title+'\n',encoding='utf-8')
            with patch.object(history,'check_title_similarity',return_value='중복'):
                result=history.is_recent_title_duplicate(self.variant,str(path),representative_check=lambda _:{'status':'first_publication'})
        self.assertEqual(result,'중복 아님')

    def test_model_path_remains_for_unproven_conditions(self):
        context=self.context(old_body=self.core.replace('12.29.', '12.3.'))
        with patch.object(api, '_decision', return_value={'relation':'related_update','matched_index':-1,'reason':'지원 마감 변경'}) as decide, patch.object(api.ApiAccounting,'store'):
            result=api.check_title_similarity(self.variant,[self.title],context_provider=lambda _:context)
        self.assertEqual(result,'중복 아님');decide.assert_called_once()
