import json
import importlib.util
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from together.notices.intelligence.focus import shared_dispatch_recruitment
from together.notices.intelligence.dispatch import PLAN_MARKER, plan_excerpt, plan_name, student_cutoffs, cutoff_conflict
from together.notices.intelligence.document_context import decision_body, _documents
from together.notices.intelligence.context import excerpt
from together.notices.intelligence.prompts import duplicate_request
from together.notices import history

# Legacy suites replace the canonical module in sys.modules during discovery.
# Load the real adapter under an isolated name; these tests still mock all calls.
_spec = importlib.util.spec_from_file_location(
    'dispatch_test_openai_client', Path(__file__).resolve().parents[1]/'together/integrations/openai_client.py')
api = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(api)


class DispatchContextTests(unittest.TestCase):
    title = '[국립대육성] 2026학년도 동계 단기파견 프로그램 지원자 추가 모집 안내'
    plan = '2026학년도 동계 단기파견(영어연수) 추가 운영계획(안).hwp'
    source = 'https://dept.pusan.ac.kr/bbs/dept/1/2/artclView.do'

    def metadata(self):
        return {'attachment_links': [
            {'name': self.plan, 'url': 'https://dept.pusan.ac.kr/plan/download.do'},
            {'name': '파견대학별 안내자료.zip', 'url': 'https://dept.pusan.ac.kr/info.zip'},
            {'name': '홍보.png', 'url': 'https://dept.pusan.ac.kr/info.png', 'image_excluded_from_download': True},
        ], 'attachment_scan_complete': True}

    def test_recruitment_variants_are_not_interview_result_or_orientation(self):
        for title in (self.title, '2026학년도 동계 단기 파견 프로그램 참가자모집',
                      '[단기파견] 2026학년도 영어연수 추가 선발 안내'):
            self.assertTrue(shared_dispatch_recruitment(title), title)
        for title in ('[단기파견] 2026 동계 SAM 추가 선발 합격자 발표',
                      '[단기파견] 2026 동계 KWP 면접 안내',
                      '2026 단기파견 지원자 오리엔테이션 안내', '2026 해외취업 참가자 모집'):
            self.assertFalse(shared_dispatch_recruitment(title), title)

    def test_only_relevant_plan_documents_are_selected(self):
        self.assertTrue(plan_name(self.plan))
        self.assertTrue(plan_name('단기파견 선발 요강.PDF'))
        for name in ('프로그램 안내자료.zip', '운영계획.png', 'PNU 해외파견 운영지침.pdf', '지원서식.hwp'):
            self.assertFalse(plan_name(name), name)

    def test_long_school_body_mismatch_keeps_original_and_adds_actual_plan(self):
        original = '지도교수상담제 상담기간 및 상담일지 등록 안내 ' * 30
        document = '영어연수, 4개국 5개 대학 35명, 온라인 11월 27일~12월 4일, 행정 전달 12월 7일'
        with tempfile.TemporaryDirectory() as root, patch(
                'together.notices.intelligence.document_context._documents',
                return_value=((self.plan, 'a'*64, document),)) as docs:
            result = decision_body(self.title, original, self.source, root, self.metadata())
        self.assertTrue(result.startswith(original))
        self.assertIn(document, result)
        self.assertIn('전체 첨부 판독을 뜻하지 않음', result)
        self.assertEqual(docs.call_args.args[-1], (self.plan,))
        self.assertEqual(len(docs.call_args.args[4]), 1)  # No ZIP/image download.

    def test_failed_document_read_does_not_invent_support_for_duplicate(self):
        original = '본문을 확인하지 못함'
        with tempfile.TemporaryDirectory() as root, patch(
                'together.notices.intelligence.document_context._documents', return_value=()):
            self.assertEqual(decision_body(self.title, original, self.source, root, self.metadata()), original)

    def test_frozen_published_plan_is_preferred_over_mutable_source_links(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)/'.runtime/intelligence'; folder.mkdir(parents=True)
            (folder/'published-posts.json').write_text(json.dumps({'schema': 1, 'posts': [{
                'article_url': 'https://dev-plato.pusan.ac.kr/mod/ubboard/article.php?id=1&bwid=2',
                'notice': {'source_url': self.source},
                'file_hashes': {self.plan: 'a'*64, '다른 안내.zip': 'b'*64},
            }]}), encoding='utf-8')
            with patch('together.notices.intelligence.document_context._documents',
                       return_value=((self.plan, 'a'*64, '실제 게시한 운영계획'),)) as docs:
                result = decision_body(self.title, '기존 본문', self.source, root, self.metadata())
            self.assertEqual(docs.call_args.args[3], ((self.plan, 'a'*64),))
            self.assertIn('bwid=2', docs.call_args.args[2])
            self.assertIn('실제 게시한 운영계획', result)

    def test_repeated_enrichment_does_not_append_plan_twice(self):
        body = '신청 기간' + PLAN_MARKER + '기존 문서 근거'
        with patch('together.notices.intelligence.document_context._documents') as docs:
            self.assertEqual(decision_body(self.title, body, self.source, '.', self.metadata()), body)
        docs.assert_not_called()

    def test_middle_schedule_and_student_local_cutoff_survive_excerpt(self):
        document = '프로그램 목적 ' * 350 + '추진일정 11.27~12.4 학생지원시스템 On-line 지원, 12.7 단과대학→국제처 추천' + ' 기타 ' * 800
        selected = plan_excerpt(document)
        self.assertIn('12.7 단과대학→국제처', selected)
        body = '우리 학과 학생은 12월 3일 15시까지 지원해야 합니다. ' + '4개국 5개대학 35명. ' * 20
        rendered = excerpt(body + PLAN_MARKER + selected, self.title)
        self.assertIn('12월 3일 15시', rendered)
        self.assertIn('12.4 학생지원시스템', rendered)
        self.assertIn('12.7 단과대학→국제처', rendered)

    def test_student_application_and_administrative_forwarding_are_different_actors(self):
        self.assertEqual(student_cutoffs('2026.12.4.(금)18:00까지 지원을 완료한 학생'), {(12,4,'18:00')})
        self.assertEqual(student_cutoffs('2026.11.27.(금)~12.4.(금)18:00 On-line 지원 학생지원시스템'), {(12,4,'18:00')})
        self.assertEqual(student_cutoffs('2026.12.7.(월)18:00까지 단과대 소속학생 관련 공문 발송 및 지원서류 인편 제출'), set())
        self.assertEqual(student_cutoffs('2026.12.7.(월)18:00 단과대학 추천 지원서 전달 단과대학→국제처'), set())

    def test_explicit_early_department_cutoff_is_not_erased_by_identical_plan(self):
        common = '2026.11.27.(금)~12.4.(금)18:00 On-line 지원 학생지원시스템'
        local = '파견일정이 촉박한 관계로 ’26.12.3.(목)15:00까지 지원하시기 바랍니다. '+common
        context = {'new_notice': {'body_excerpt': local+PLAN_MARKER+common},
                   'recent_notices': [{'body_excerpt': common+PLAN_MARKER+common}]}
        self.assertTrue(cutoff_conflict(context))
        context['new_notice']['body_excerpt'] = '12.7.(월)18:00까지 단과대 소속학생 관련 공문 발송 및 지원서류 인편 제출. '+common+PLAN_MARKER+common
        self.assertFalse(cutoff_conflict(context))

    def test_different_student_deadlines_are_preserved_without_any_document(self):
        context = {'new_notice': {'body_excerpt': '12.3.(목)15:00까지 지원하시기 바랍니다'},
                   'recent_notices': [{'body_excerpt':'12.4.(금)18:00까지 지원을 완료한 학생'}]}
        self.assertTrue(cutoff_conflict(context))
        context['new_notice']['body_excerpt'] = '12.4까지 지원하시기 바랍니다'
        self.assertFalse(cutoff_conflict(context))  # Missing time is not a changed deadline.

    def test_early_student_cutoff_is_protected_before_remote_verdict(self):
        common = '2026.11.27.(금)~12.4.(금)18:00 On-line 지원 학생지원시스템. '+ '동계 영어연수 추가 모집 ' * 15
        context = {'new_notice': {'body_excerpt': '12.3.(목)15:00까지 지원하시기 바랍니다. '+common+PLAN_MARKER+common},
                   'recent_notices': [{'body_excerpt': common+PLAN_MARKER+common}]}
        with patch.object(api, '_decision') as model:
            self.assertEqual(api.check_title_similarity(self.title, [self.title], context_provider=lambda _: context), '중복 아님')
        model.assert_not_called()

    def test_administrative_forwarding_keeps_normal_semantic_and_representative_path(self):
        common = '12.4.(금)18:00까지 지원을 완료한 학생. '+ '동계 영어연수 4개국5개대학35명 추가 모집 ' * 10
        context = {'new_notice': {'body_excerpt': '12.7.(월)18:00까지 단과대 소속학생 관련 공문 발송 및 지원서류 인편 제출. '+common+PLAN_MARKER+common},
                   'recent_notices': [{'body_excerpt': common+PLAN_MARKER+common}]}
        with patch.object(api, '_decision', return_value={'relation':'same_event','matched_index':0,'reason':'같은 학생 접수와 운영 일정'}) as model, patch.object(api.ApiAccounting,'store'):
            self.assertEqual(api.check_title_similarity(self.title, [self.title], context_provider=lambda _: context), '중복')
        model.assert_called_once()

    def test_dispatch_request_explains_administrative_forwarding_without_changing_other_prompts(self):
        context = {'new_notice': {'body_excerpt': '온라인 12월4일 마감. 단과대학→국제처 12월7일 서류 전달'},
                   'recent_notices': [{'body_excerpt': '학생 지원은 12월4일까지'}]}
        request = duplicate_request(self.title, [self.title], context)
        self.assertIn('학생의 온라인/단과대 서류접수 마감', request['messages'][0]['content'])
        self.assertIn('같은 첨부라도 이 조건을 버리지 않는다', request['messages'][0]['content'])
        self.assertEqual(json.loads(request['messages'][1]['content'])['candidates'][0]['body_excerpt'],
                         context['recent_notices'][0]['body_excerpt'])
        self.assertNotIn('학생의 온라인/단과대 서류접수 마감', duplicate_request('다른 행사', ['다른 행사'])['messages'][0]['content'])

    def test_identical_dispatch_title_cannot_bypass_different_department_deadline_review(self):
        with tempfile.TemporaryDirectory() as root:
            file = Path(root)/'titles.txt'; file.write_text(f'{datetime.now():%Y-%m-%d %H:%M:%S}${self.title}\n', encoding='utf-8')
            ann = SimpleNamespace(title=self.title, url=self.source, content_text='12월3일 학과 마감', metadata={})
            with patch.object(history, 'event'), patch.object(history, 'check_title_similarity', return_value='중복 아님') as decide:
                result = history.is_recent_title_duplicate(self.title, str(file), announcement=ann,
                            representative_check=lambda _: {'status':'verified'})
            self.assertEqual(result, '중복 아님')
            decide.assert_called_once()

    def test_same_occurrence_still_requires_actual_representative(self):
        from together.notices.intelligence.representative import RepresentativeUnconfirmed
        with tempfile.TemporaryDirectory() as root:
            file = Path(root)/'titles.txt'; file.write_text(f'{datetime.now():%Y-%m-%d %H:%M:%S}${self.title}\n', encoding='utf-8')
            with patch.object(history, 'event'), patch.object(history, 'check_title_similarity', return_value='중복'):
                with self.assertRaises(RepresentativeUnconfirmed):
                    history.is_recent_title_duplicate(self.title, str(file), representative_check=lambda _: {'status':'pending'})

    def enrichment_pair(self):
        from together.notices.intelligence.events import Notice
        common = '12.4.(금)18:00까지 지원을 완료한 학생. '+ '동계 영어연수 4개국 5개 대학 35명 추가 모집 ' * 10
        old = Notice(self.title, datetime.now().isoformat(), 'https://old.pusan.ac.kr/post',
                     '기존 학과', common, ['https://old.pusan.ac.kr/plan.hwp'], True)
        body = '우리 학과 학생은 12.3.(목)15:00까지 지원하시기 바랍니다. '+common
        ann = SimpleNamespace(title=self.title,url=self.source,content_text=body,content_html='<p>'+body+'</p>',
                              files=[],metadata={'attachment_links':[{'url':'https://new.pusan.ac.kr/plan.hwp'}]})
        record = {'article_url':'https://dev-plato.pusan.ac.kr/mod/ubboard/article.php?id=1&bwid=10',
                  'signature':'before','board':'교육/특강/프로그램','notice':asdict(old),'sources':[old.source_url],
                  'departments':['기존 학과'],'updates':0,'file_hashes':{}}
        return record,ann

    def test_a_new_early_deadline_is_not_routed_into_common_post_enrichment(self):
        from together.notices.intelligence.enrichment import PublishedNoticeStore
        record,ann = self.enrichment_pair()
        with tempfile.TemporaryDirectory() as root:
            store = PublishedNoticeStore(root);store.put(record)
            self.assertIsNone(store.find(ann,'다른 학과'))

    def test_stale_enrichment_target_returns_first_publication_path_without_saving_or_aliasing(self):
        from together.notices.intelligence import enrichment
        record,ann = self.enrichment_pair()
        with tempfile.TemporaryDirectory() as root, patch.object(enrichment,'PlatoPostEditor') as editor:
            enrichment.PublishedNoticeStore(root).put(record)
            editor.return_value.read.return_value={'signature':'before','files':[],'body_html':'<p>'+record['notice']['body_text']+'</p>'}
            self.assertIsNone(enrichment.apply_enrichment(MagicMock(),record,ann,'다른 학과',root))
            self.assertEqual(enrichment.PublishedNoticeStore(root).load()[0]['sources'],record['sources'])
        editor.assert_not_called()

    def test_actual_recheck_keeps_common_representative_beside_nearer_local_deadline_notice(self):
        from together.notices.intelligence import representative
        common = '[국제처] 2026학년도 동계 단기파견(영어연수) 프로그램 지원자 추가 선발 안내(~12.4.(금)18:00)'
        records = [{'article_url': 'https://dev-plato.pusan.ac.kr/mod/ubboard/article.php?id=1&bwid='+pid,
                    'sources':[source], 'notice': {'title':title,'source_url':source,'body_text':body}}
                   for pid,source,title,body in [
                       ('10','https://stat.pusan.ac.kr/old',self.title,'12월3일 학과 마감'),
                       ('11','https://www.pusan.ac.kr/old',common,'12월4일 학생 지원, 12월7일 행정 전달')]]
        evidence = {'title':self.title.replace('[국립대육성]', '[국제협력실]'),
                    'source_url':'https://ste.pusan.ac.kr/unposted-alias','current_source_url':self.source}
        with tempfile.TemporaryDirectory() as root, patch.object(
                representative.PublishedNoticeStore,'load',return_value=records), patch.object(
                representative,'_article',return_value=True) as read:
            proof = representative.verify_representative(SimpleNamespace(_http=MagicMock()),evidence,root,
                        ['교육/특강/프로그램'],current_notice={'title':'2026학년도 동계 단기파견 프로그램 참가자모집'})
        self.assertEqual(proof['status'],'recheck')
        self.assertEqual({r['source_url'] for r in proof['_actual_candidates']}, {'https://stat.pusan.ac.kr/old','https://www.pusan.ac.kr/old'})
        self.assertEqual(read.call_count,2)

    def test_spacing_aliases_cannot_fill_all_three_candidate_slots(self):
        common = '[국제처] 2026학년도 동계 단기파견(영어연수) 지원자 추가 선발 안내'
        ranked = history.candidate_title_similarities(self.title, [self.title, self.title.replace('] ', ']'), self.title, common])
        self.assertEqual(len(ranked), 2)
        self.assertIn(history.comparison_title(common), [value for _, value in ranked])

    def test_dispatch_pool_limit_and_fourteen_day_window_are_unchanged(self):
        common = '[국제처] 2026학년도 동계 단기파견(영어연수) 지원자 추가 선발 안내'
        for days, present in ((4, False), (15, False)):
            with self.subTest(days=days), tempfile.TemporaryDirectory() as root:
                path = Path(root)/'titles.txt'; now = datetime.now()
                lines = [f'{now-timedelta(days=days):%Y-%m-%d %H:%M:%S}${common}\n']
                lines += [f'{now:%Y-%m-%d %H:%M:%S}$2026학년도 다른 부서 소식 {i}\n' for i in range(1001)]
                path.write_text(''.join(lines), encoding='utf-8')
                with patch.object(history, 'event'), patch.object(history, 'check_title_similarity', return_value='중복 아님') as compare:
                    history.is_recent_title_duplicate(self.title, str(path))
                self.assertEqual(common in compare.call_args.args[1], present)

    def test_frozen_document_fallback_downloads_only_explicitly_selected_plan(self):
        from together.plato.http_client import PlatoHttpClient
        url = 'https://dev-plato.pusan.ac.kr/mod/ubboard/article.php?id=1&bwid=2'
        plan_url = 'https://dev-plato.pusan.ac.kr/pluginfile.php/1/mod_ubboard/attachment/2/'+self.plan
        response = MagicMock(); response.__enter__.return_value = response
        response.text = '<a href="'+plan_url+'">계획</a><a href="https://dev-plato.pusan.ac.kr/pluginfile.php/1/mod_ubboard/attachment/2/추가조건.pdf">다른 문서</a>'
        client = MagicMock(); client.get.return_value = response
        with tempfile.TemporaryDirectory() as root, patch.object(PlatoHttpClient, 'login', return_value=client), patch(
                'together.crawler.files.download_attachment', return_value=None) as download:
            self.assertEqual(_documents(root, self.source, url, (), (), (self.plan,)), ())
            self.assertEqual(download.call_count, 1)
            self.assertEqual(download.call_args.args[0], plan_url)


if __name__ == '__main__':
    unittest.main()
