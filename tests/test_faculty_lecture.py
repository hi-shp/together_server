import importlib.util
from datetime import datetime,timedelta
from pathlib import Path
from types import SimpleNamespace
import sqlite3,tempfile,unittest
from unittest.mock import patch,MagicMock

from together.notices import history
from together.notices.intelligence.faculty_lecture import (
    is_faculty_lecture,same_faculty_lecture,identical_body_entries,lecture_scope,separate_lecture_conditions)
from together.notices.intelligence.events import Notice
from together.notices.intelligence.enrichment import PublishedNoticeStore,apply_enrichment
from together.operations.events import duplicate_match

_spec=importlib.util.spec_from_file_location('faculty_test_api',Path(__file__).resolve().parents[1]/'together/integrations/openai_client.py')
api=importlib.util.module_from_spec(_spec);_spec.loader.exec_module(api)


class FacultyLectureTests(unittest.TestCase):
    title='2027학년도 상반기 전임교원 신규채용 공개강의'
    explicit=title+'_스마트시티전공'
    body=('공과대학 스마트시티전공에서는 「2027학년도 상반기 전임교원 신규채용 공개강의」를 실시할 예정입니다. '
          '참관을 희망하시는 학내 구성원 학생 교직원께서는 아래 사항을 참고해 주시기 바랍니다. '
          '1. 초빙분야 : 스마트시티(도시, 건축, 환경, 조경) '
          '2. 일 시 : 2026. 12. 14. (월) 12:00 3. 장 소 : 건설관 721호(세미나실) '
          '4. 문 의 : 스마트시티전공 사무실. 시작 시간 10분 전까지 입실해 주시기 바랍니다.')

    def context(self,body=None,old_title=None):
        return {'new_notice':{'title':self.title,'body_excerpt':self.body},
                'recent_notices':[{'title':old_title or self.explicit,'body_excerpt':body or self.body,'source_url':'https://dept.pusan.ac.kr/old'}]}

    def database(self,root,rows):
        p=Path(root)/'.runtime/intelligence/observations.sqlite3';p.parent.mkdir(parents=True)
        with sqlite3.connect(p) as db:
            db.execute('CREATE TABLE notices (id INTEGER PRIMARY KEY,title TEXT,observed_at TEXT,body_excerpt TEXT)')
            db.executemany('INSERT INTO notices(title,observed_at,body_excerpt) VALUES(?,?,?)',rows)

    def test_only_relevant_faculty_public_lectures(self):
        self.assertTrue(is_faculty_lecture(self.explicit));self.assertTrue(is_faculty_lecture(self.title.replace('공개강의','공개 강의')))
        self.assertFalse(is_faculty_lecture('전임교원 신규채용 지원서 접수'));self.assertFalse(is_faculty_lecture('스마트시티 전문가 공개강의'))

    def test_equal_complete_body_ignores_whitespace_and_title_department_suffix(self):
        self.assertTrue(same_faculty_lecture(self.context(body=self.body.replace(' ','\n'))))

    def test_different_department_date_time_field_or_room_never_exact_match(self):
        for old in (self.body.replace('스마트시티전공','영어교육과'),self.body.replace('12. 14.','12. 9.'),
                    self.body.replace('12:00','14:00'),self.body.replace('721호','722호'),self.body.replace('초빙분야 : 스마트시티','초빙분야 : 도시계획')):
            self.assertFalse(same_faculty_lecture(self.context(body=old)))

    def test_different_academic_year_or_half_is_not_same_even_with_copied_body(self):
        for old in (self.explicit.replace('2027','2028'),self.explicit.replace('상반기','하반기')):
            self.assertFalse(same_faculty_lecture(self.context(old_title=old)))

    def test_truncated_or_image_only_schedule_is_not_exact_evidence(self):
        for old in ('동일한 홍보문구 '*50,self.body.replace('12:00','…'),self.body.replace('일 시 :','시간 :'),self.body.replace('12:00','첨부 참조')):
            context=self.context(body=old);context['new_notice']['body_excerpt']=old
            self.assertFalse(same_faculty_lecture(context))

    def test_identical_body_is_retrieved_from_bounded_past_entries(self):
        now=datetime.now();ann=SimpleNamespace(title=self.title,content_text=self.body)
        with tempfile.TemporaryDirectory() as root:
            self.database(root,[(self.explicit,(now-timedelta(minutes=1)).isoformat(),self.body),
                                (self.title,(now-timedelta(minutes=2)).isoformat(),self.body.replace('스마트시티전공','영어교육과'))])
            entries=[(now,self.title),(now,self.explicit)]
            self.assertEqual(identical_body_entries(ann,entries,root),[(now,self.explicit)])
            self.assertEqual(identical_body_entries(ann,entries[:1],root),[])

    def test_future_observation_cannot_rescue_missing_past_evidence(self):
        now=datetime.now()
        with tempfile.TemporaryDirectory() as root:
            self.database(root,[(self.explicit,(now+timedelta(seconds=6)).isoformat(),self.body)])
            self.assertEqual(identical_body_entries(SimpleNamespace(title=self.title,content_text=self.body),[(now,self.explicit)],root),[])

    def test_body_match_outranks_three_more_similar_titles_from_other_departments(self):
        now=datetime.now();other=[self.title+' 안내',self.title+' 개최','2027년도 상반기 전임교원 신규채용 공개강의 안내']
        with tempfile.TemporaryDirectory() as root:
            self.database(root,[(t,(now-timedelta(minutes=1)).isoformat(),self.body.replace('스마트시티전공','영어교육과')) for t in other]
                          +[(self.explicit,(now-timedelta(minutes=1)).isoformat(),self.body)])
            p=Path(root)/'titles.txt';p.write_text(''.join(f'{now:%Y-%m-%d %H:%M:%S}${t}\n' for t in other+[self.explicit]),encoding='utf-8')
            ann=SimpleNamespace(title=self.title,content_text=self.body)
            with patch.object(history,'BASE_DIR',Path(root)),patch.object(history,'event') as event,patch.object(history,'duplicate_context',return_value=self.context()),patch.object(history,'check_title_similarity',side_effect=api.check_title_similarity),patch.object(api,'_decision',side_effect=AssertionError('Exact body must avoid model')):
                self.assertEqual(history.is_recent_title_duplicate(self.title,str(p),announcement=ann), '중복')
            self.assertEqual(event.call_args.kwargs['candidates'][0],self.explicit)

    def test_missing_or_unreadable_database_is_not_duplicate_evidence(self):
        with tempfile.TemporaryDirectory() as root:
            ann=SimpleNamespace(title=self.title,content_text=self.body)
            self.assertEqual(identical_body_entries(ann,[(datetime.now(),self.explicit)],root),[])

    def test_complete_identical_conditions_skip_paid_judgment(self):
        with patch.object(api,'_decision',side_effect=AssertionError('No paid judgment')):
            self.assertEqual(api.check_title_similarity(self.title,[self.explicit],context_provider=lambda _:self.context()),'중복')
        self.assertEqual(duplicate_match.get()['source_url'],'https://dept.pusan.ac.kr/old')

    def test_title_only_cannot_suppress_a_different_departments_first_notice(self):
        with patch.object(api,'_decision',side_effect=AssertionError('No body, no suppression')):
            self.assertEqual(api.check_title_similarity(self.title,[self.title]),'중복 아님')

    def test_identical_title_does_not_bypass_body_review(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)/'titles.txt';p.write_text(f'{datetime.now():%Y-%m-%d %H:%M:%S}${self.title}\n',encoding='utf-8')
            with patch.object(history,'event'),patch.object(history,'check_title_similarity',return_value='중복 아님') as model:
                self.assertEqual(history.is_recent_title_duplicate(self.title,str(p)), '중복 아님')
            model.assert_called_once()

    def test_body_match_still_needs_real_representative(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)/'titles.txt';p.write_text(f'{datetime.now():%Y-%m-%d %H:%M:%S}${self.explicit}\n',encoding='utf-8')
            with patch.object(history,'event'),patch.object(history,'check_title_similarity',return_value='중복'):
                self.assertEqual(history.is_recent_title_duplicate(self.title,str(p),representative_check=lambda _:{'status':'first_publication'}),'중복 아님')

    def test_better_body_with_same_organizer_field_schedule_and_place_keeps_enrichment(self):
        old=Notice(self.title,body_text=self.body);new=Notice(self.title,body_text=self.body+'참관자는 자료집을 받을 수 있습니다.')
        self.assertIsNotNone(lecture_scope(self.body));self.assertFalse(separate_lecture_conditions(old,new))

    def test_changed_scope_is_not_absorbed_as_enrichment(self):
        old=Notice(self.title,body_text=self.body);new=Notice(self.title,body_text=self.body.replace('12:00','14:00'))
        self.assertTrue(separate_lecture_conditions(old,new))
        with tempfile.TemporaryDirectory() as root,patch('together.notices.intelligence.enrichment.PlatoPostEditor') as editor:
            ann=SimpleNamespace(title=self.title,url='https://dept.pusan.ac.kr/new',content_text=new.body_text,content_html='',metadata={})
            self.assertIsNone(apply_enrichment(MagicMock(),{'notice':old.__dict__},ann,'스마트시티전공',root))
            editor.assert_not_called()

    def test_find_target_protects_first_notice_even_if_titles_identical_and_new_has_document(self):
        with tempfile.TemporaryDirectory() as root:
            store=PublishedNoticeStore(root);old=Notice(self.title,body_text=self.body)
            store.put({'article_url':'https://dev-plato.pusan.ac.kr/mod/ubboard/article.php?id=1&bwid=2','notice':old.__dict__,'sources':['https://dept.pusan.ac.kr/old']})
            ann=SimpleNamespace(title=self.title,url='https://dept.pusan.ac.kr/new',content_text=self.body.replace('721호','722호'),content_html='',metadata={'attachment_links':[{'url':'https://dept.pusan.ac.kr/new.pdf'}]})
            self.assertIsNone(store.find(ann,'스마트시티전공'))
