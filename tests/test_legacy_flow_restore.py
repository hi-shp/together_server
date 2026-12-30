import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

from together import application
from together.plato.star_cleanup import collect_old_stars, remove_star
from together.storage.email_outbox import EmailOutbox
from together.plato.service import WriteNoticeService
from together.plato import service as plato_service
from together.notices.intelligence.routing import category_hint


class RestoredFlow(unittest.TestCase):
    def test_english_school_stop_preserves_cursor_and_rechecks(self):
        from together.crawler import announcements
        page = types.SimpleNamespace(page_url='https://mgnb.pusan.ac.kr/mgnb/51829/subview.do', department='연구실', number=42)
        stopped = types.SimpleNamespace(text='<title>manager mode &gt; alert message</title><p>it is homepage that became stop</p>', url=page.page_url)
        reopened = types.SimpleNamespace(text='<table><tbody><tr><td class="_artclTdNum">42</td></tr></tbody></table>', url=page.page_url)
        previous = Path.cwd()
        with tempfile.TemporaryDirectory() as directory:
            try:
                os.chdir(directory)
                Path('yesterday.txt').write_text('\n\n', encoding='utf-8')
                with patch.object(announcements, '_get_board_response', side_effect=[stopped, reopened]), patch.object(announcements, 'record_board_result') as state, patch.object(announcements, 'event'):
                    self.assertEqual(announcements.get_anns_url(page, 1), ([], 42))
                    self.assertEqual(announcements.get_anns_url(page, 1), ([], 42))
                self.assertEqual([call.args[0] for call in state.call_args_list], [None, True])
            finally:
                os.chdir(previous)

    def test_explicit_empty_k2_board_preserves_cursor_without_warning(self):
        from together.crawler import announcements
        page=types.SimpleNamespace(page_url='https://example.pusan.ac.kr/example/1/subview.do', department='새 게시판', number=0)
        html='<table><thead><tr><th class="_artclThNum">번호</th></tr></thead><tbody><tr><td>게시물이(가) 없습니다.</td></tr></tbody></table>'
        with patch.object(announcements, '_get_board_response', return_value=types.SimpleNamespace(text=html)), patch.object(announcements, 'record_board_result'), patch.object(announcements, 'event') as log:
            self.assertEqual(announcements.get_anns_url(page, 1), ([], 0))
        self.assertFalse(any(call.kwargs.get('level')=='WARN' for call in log.call_args_list))

    def test_missing_tbody_is_not_misreported_as_empty_board(self):
        from together.crawler import announcements
        page=types.SimpleNamespace(page_url='https://example.pusan.ac.kr/example/1/subview.do', department='새 게시판', number=42)
        with patch.object(announcements, '_get_board_response', return_value=types.SimpleNamespace(text='<html>Service unavailable</html>')), patch.object(announcements, 'record_board_deferred') as state, patch.object(announcements, 'event') as log:
            self.assertEqual(announcements.get_anns_url(page, 1), ([], 42))
        state.assert_called_once_with()
        self.assertFalse(any(call.kwargs.get('level')=='WARN' for call in log.call_args_list))

    def test_stopped_site_preserves_cursor_and_recovers_on_next_check(self):
        from together.crawler import announcements
        page = types.SimpleNamespace(page_url='https://example.pusan.ac.kr/example/1/subview.do', department='연구실', number=42)
        stopped = types.SimpleNamespace(text='<title>관리모드 &gt; 알림메세지</title><p>중지된 사이트입니다.</p>', url=page.page_url)
        reopened = types.SimpleNamespace(text='<table><tbody><tr><td class="_artclTdNum">43</td><td class="_artclTdTitle"><a class="artclLinkView" href="/bbs/example/1/123/artclView.do">중지된 사이트입니다. 안내 변경</a></td></tr></tbody></table>', url=page.page_url)
        previous = Path.cwd()
        with tempfile.TemporaryDirectory() as directory:
            try:
                os.chdir(directory)
                Path('yesterday.txt').write_text('\n\n', encoding='utf-8')
                with patch.object(announcements, '_get_board_response', side_effect=[stopped, reopened]), patch.object(announcements, 'record_board_result') as state, patch.object(announcements, 'event') as log:
                    self.assertEqual(announcements.get_anns_url(page, 1), ([], 42))
                    urls, number = announcements.get_anns_url(page, 1)
                self.assertEqual(number, 43)
                self.assertEqual(urls, ['https://example.pusan.ac.kr/bbs/example/1/123/artclView.do'])
                self.assertEqual([call.args[0] for call in state.call_args_list], [None, True])
                self.assertFalse(any(call.kwargs.get('level') == 'WARN' for call in log.call_args_list))
            finally:
                os.chdir(previous)

    def test_temporary_missing_table_is_rechecked_before_marking_board_failed(self):
        from together.crawler import announcements
        page = types.SimpleNamespace(page_url='https://example.pusan.ac.kr/example/1/subview.do', department='연구실', number=42)
        temporary = types.SimpleNamespace(text='<html>Service unavailable</html>', url=page.page_url)
        normal = types.SimpleNamespace(text='<table><tbody><tr><td class="_artclTdNum">42</td></tr></tbody></table>', url=page.page_url)
        previous = Path.cwd()
        with tempfile.TemporaryDirectory() as directory:
            try:
                os.chdir(directory)
                Path('yesterday.txt').write_text('\n\n', encoding='utf-8')
                with patch.object(announcements, '_get_board_response', side_effect=[temporary, normal]) as get, patch.object(announcements, 'record_board_result') as state, patch.object(announcements, 'event') as log:
                    self.assertEqual(announcements.get_anns_url(page, 1), ([], 42))
                self.assertEqual(get.call_count, 2)
                state.assert_called_once_with(True)
                self.assertFalse(any(call.kwargs.get('level') == 'WARN' for call in log.call_args_list))
            finally:
                os.chdir(previous)

    def test_temporary_card_layout_is_rechecked_before_marking_board_failed(self):
        from together.crawler import announcements

        page = types.SimpleNamespace(
            page_url='https://pioneer.pusan.ac.kr/pioneer/74125/subview.do',
            department='국립대학육성사업(행사안내)',
            number=1745398,
        )
        temporary = types.SimpleNamespace(
            text='<html>Service unavailable</html>', url=page.page_url
        )
        normal = types.SimpleNamespace(
            text=(
                '<form action="/bbs/pioneer/18475/artclList.do"></form>'
                '<a href="/bbs/pioneer/18475/1745400/artclView.do">행사</a>'
            ),
            url=page.page_url,
        )
        with (
            patch.object(
                announcements,
                '_get_board_response',
                side_effect=[temporary, temporary, normal],
            ) as get,
            patch(
                'together.crawler.article_id_boards.configured_board',
                return_value='k2web:pioneer:18475',
            ),
            patch.object(announcements, 'record_board_result') as state,
            patch.object(announcements, 'event') as log,
        ):
            urls, number = announcements.get_anns_url(page, 1)
        self.assertEqual(get.call_count, 3)
        self.assertEqual(number, 1745400)
        self.assertEqual(
            urls,
            ['https://pioneer.pusan.ac.kr/bbs/pioneer/18475/1745400/artclView.do'],
        )
        state.assert_called_once_with(True)
        self.assertFalse(
            any(call.kwargs.get('level') == 'WARN' for call in log.call_args_list)
        )

    def test_auxiliary_cms_uses_article_identity_and_keeps_pinned_notices(self):
        from together.crawler.auxiliary_cms import collect
        from bs4 import BeautifulSoup
        page=types.SimpleNamespace(page_url='https://www.pusan.ac.kr/kor/CMS/Board/Board.do?mCode=MN103', department='교수초빙/직원채용', number=100)
        html='<tbody>'+''.join(f'<tr><td class="num">{number}</td><td class="subject"><a href="?mode=view&amp;mgr_seq=10&amp;board_seq={identifier}">Notice</a></td></tr>' for number,identifier in [('공지',102),(1,101),(2,99)])+'</tbody>'
        urls, maximum=collect(page,BeautifulSoup(html,'html.parser'),page.page_url,1,MagicMock(),MagicMock())
        self.assertEqual(maximum,102)
        self.assertEqual([url.split('board_seq=')[-1] for url in urls],['101','102'])
        page.number=maximum
        self.assertEqual(collect(page,BeautifulSoup(html,'html.parser'),page.page_url,1,MagicMock(),MagicMock()),([],102))

    def test_auxiliary_cms_rejects_foreign_manager_without_advancing_cursor(self):
        from together.crawler.auxiliary_cms import collect, manager_for
        from bs4 import BeautifulSoup
        self.assertIsNone(manager_for('https://www.pusan.ac.kr/kor/CMS/Board/PopupBoard.do?mgr_seq=3'))
        self.assertIsNone(manager_for('https://www.pusan.ac.kr/kor/CMS/Board/Board.do?mCode=MN095'))
        page=types.SimpleNamespace(page_url='https://www.pusan.ac.kr/kor/CMS/Board/Board.do?mCode=MN103', department='교수초빙/직원채용', number=100)
        state=MagicMock()
        self.assertEqual(collect(page,BeautifulSoup('<tbody><tr><td class="subject"><a href="?mgr_seq=3&amp;board_seq=999">Other</a></td></tr></tbody>','html.parser'),page.page_url,1,MagicMock(),state),([],100))
        state.assert_called_once_with(False)

    def test_card_board_uses_ids_with_plain_and_encoded_links(self):
        from together.crawler.article_id_boards import collect
        from bs4 import BeautifulSoup
        import base64
        page=types.SimpleNamespace(page_url='https://news.pusan.ac.kr/news/1/subview.do',department='뉴스',number=100)
        encoded=base64.b64encode(b'fnct1|@@|/bbs/news/2/102/artclView.do').decode()
        html=f'<form action="/bbs/news/2/artclList.do"></form><a href="/bbs/news/2/99/artclView.do">old</a><a href="/bbs/news/2/101/artclView.do">new</a><a href="?enc={encoded}">newer</a><a href="https://external.example/bbs/news/2/999/artclView.do">foreign</a>'
        soup=BeautifulSoup(html,'html.parser');urls, maximum=collect(page,soup,page.page_url,'k2web:news:2',1,MagicMock(),MagicMock())
        self.assertEqual(maximum,102)
        self.assertEqual(len(urls),2)
        page.number=102
        self.assertEqual(collect(page,soup,page.page_url,'k2web:news:2',1,MagicMock(),MagicMock()),([],102))

    def test_card_board_checks_identity_and_empty_board_cursor(self):
        from together.crawler.article_id_boards import collect
        from bs4 import BeautifulSoup
        page=types.SimpleNamespace(page_url='https://news.pusan.ac.kr/news/1/subview.do',department='뉴스',number=0)
        state=MagicMock()
        self.assertEqual(collect(page,BeautifulSoup('<form action="/bbs/other/2/artclList.do"></form>','html.parser'),page.page_url,'k2web:news:2',1,MagicMock(),state),([],0))
        state.assert_called_once_with(False)
        state=MagicMock()
        self.assertEqual(collect(page,BeautifulSoup('<form action="/bbs/news/2/artclList.do"></form><p>게시물이(가) 없습니다.</p>','html.parser'),page.page_url,'k2web:news:2',1,MagicMock(),state),([],0))
        state.assert_called_once_with(True)

    def test_additional_source_manifest_has_unique_names_urls_and_identities(self):
        rows=json.loads((Path(__file__).resolve().parents[1]/'together/crawler/additional_boards.json').read_text(encoding='utf-8'))
        for field in ('department','page_url','canonical_board'):
            self.assertEqual(len(rows),len({row[field] for row in rows}),field)
        for row in rows:
            self.assertIs(type(row['number']),int)
            self.assertGreaterEqual(row['number'],0)
            self.assertIn(row['verification'],('verified','verified_empty_template'))

    def test_mandatory_video_and_card_news_submission_is_visual_contest(self):
        result=category_hint('지역기업 홍보 콘텐츠 공모전',{},body='필수과제: ①3분 영상(+1분 숏츠 별도), ②카드뉴스(8장 이상), ③자유주제 콘텐츠')
        self.assertEqual(result['category'],'[공모전] 미술/디자인/건축')

    def test_degree_administration_is_distinguished_from_open_lectures(self):
        for title in ('지도교수상담사업 시행 알림(재학생 전원 필수)', '한의학연구과정 지도교수 선정일정 안내', '학위논문발표회 개최 관련 알림', '합격자 초청 특강 자료집 파일 공유(사전 신청자에 한함.)'):
            with self.subTest(title=title):
                self.assertEqual(category_hint(title, {})['category'], '해당없음')
        for title in ('지도교수와 함께하는 연구 특강', '학위논문 발표회 준비를 위한 발표기법 워크숍', '학위논문 작성법 특강'):
            with self.subTest(title=title):
                result=category_hint(title, {})
                self.assertTrue(result is None or result['category']!='해당없음')

    def test_star_only_title_is_never_submitted_as_empty(self):
        service = MagicMock()
        service.driver.find_element.return_value.get_attribute.return_value = '⭐'
        with tempfile.TemporaryDirectory() as temp, patch('together.plato.star_cleanup.PlatoPostEditor'), patch('together.plato.star_cleanup.file_names', return_value=[]):
            with self.assertRaisesRegex(RuntimeError, 'Empty title requires source review'):
                remove_star(service, 'https://dev-plato.pusan.ac.kr/mod/ubboard/article.php?id=123&bwid=456', Path(temp))
        service.driver.execute_script.assert_not_called()

    def test_legacy_navigation_recovers_after_more_than_three_failures(self):
        service = WriteNoticeService.__new__(WriteNoticeService)
        service.driver = MagicMock()
        service.driver.get.side_effect = [TimeoutError()]*5+[None]
        service.restart_driver = MagicMock()
        with patch.object(plato_service.time, 'sleep'), patch.object(plato_service, 'event'):
            service.safe_get('https://dev-plato.pusan.ac.kr/')
        self.assertEqual(service.driver.get.call_count, 6)
        self.assertEqual(service.restart_driver.call_count, 5)

    def test_star_edit_preserves_body_and_attachment_snapshot(self):
        for old, options in [('⭐ old post', {}), ('⭐', {'recovered_subject':'old post', 'recovery_evidence':'original attachment filename'})]:
            with self.subTest(subject=old), tempfile.TemporaryDirectory() as temp:
                service = MagicMock()
                subject = MagicMock()
                subject.get_attribute.side_effect = [old, 'old post']
                body = MagicMock()
                body.get_attribute.return_value = '<p>Original content</p>'
                service.driver.find_element.side_effect = lambda by, name: body if name == 'id_contenteditable' else subject
                with patch('together.plato.star_cleanup.PlatoPostEditor') as editor, patch('together.plato.star_cleanup.file_names', return_value=['original.pdf']), patch('together.plato.star_cleanup.WebDriverWait'), patch('together.notices.intelligence.enrichment.PublishedNoticeStore') as store:
                    editor.return_value._notice_state.return_value = False
                    store.return_value.load.return_value = []
                    saved = remove_star(service, 'https://dev-plato.pusan.ac.kr/mod/ubboard/article.php?id=123&bwid=456', Path(temp), **options)
                proof = json.loads((Path(temp)/'.runtime/star-cleanup/456.json').read_text())
                self.assertEqual(saved, 'old post')
                self.assertTrue(proof['verified'])
                self.assertEqual(proof['before']['body_html'], proof['after']['body_html'])
                self.assertEqual(proof['after']['files'], ['original.pdf'])

    def test_one_star_edit_failure_keeps_other_posts_and_boards_running(self):
        with tempfile.TemporaryDirectory() as temp:
            service = WriteNoticeService.__new__(WriteNoticeService)
            service.driver = MagicMock()
            service.driver.get_cookies.return_value = []
            service.driver.find_element.return_value.get_attribute.return_value = 'https://dev-plato.pusan.ac.kr/mod/ubboard/view.php?id=123'
            service.safe_get = MagicMock()
            service.restart_driver = MagicMock()
            service.login_ready = MagicMock()
            service.login = MagicMock()
            service.plato_id = 'self'
            service.plato_pw = 'test'
            with patch.object(plato_service, 'BASE_DIR', Path(temp)), patch('together.plato.star_cleanup.collect_old_stars', side_effect=[(['bad','good'], [1,2,3,4,5])] + [([], [1])]*10) as scan, patch('together.plato.star_cleanup.remove_star', side_effect=[RuntimeError(), 'preserved title']) as edit, patch.object(plato_service, 'event'):
                failures = service.remove_stars('https://dev-plato.pusan.ac.kr/course/view.php?id=157301', '2026-10-28')
            self.assertEqual(scan.call_count, 11)
            self.assertEqual(edit.call_count, 2)
            self.assertEqual(len(failures), 1)
            self.assertFalse(service._title_maintenance)
            self.assertEqual(service.login_ready.call_count, 2)
            self.assertEqual(service.login.call_count, 2)
            self.assertEqual(len(json.loads((Path(temp)/'.runtime/star-cleanup/pending.json').read_text())['items']), 1)

    def test_initialization_happens_before_browser_and_later_failure_keeps_committed_state(self):
        trace = []
        class LaterFailure(Exception):
            pass
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'yesterday.txt').write_text('new ordinary\nnew pinned\n')
            (root / 'pages.csv').write_text('committed university numbers')
            service = MagicMock()
            def prepare():
                trace.extend(['date', 'updater', 'initial-pages'])
                return ('2026-10-28', object(), object())
            def start():
                trace.append('browser')
                return service
            def cycle(*args):
                trace.extend(['participants', 'survey', 'university-update', 'reload-pages', 'other-department-failure'])
                raise LaterFailure()
            cwd = Path.cwd()
            try:
                with patch.object(application, 'BASE_DIR', root), patch.object(application, 'prepare_cycle', side_effect=prepare), patch.object(application, 'WriteNoticeService', side_effect=start), patch.object(application, 'run_cycle', side_effect=cycle), patch.object(application, 'finish_cycle'), contextlib.redirect_stdout(io.StringIO()):
                    with self.assertRaises(LaterFailure):
                        application.main()
                self.assertEqual(trace, ['date','updater','initial-pages','browser','participants','survey','university-update','reload-pages','other-department-failure'])
                self.assertEqual((root / 'yesterday.txt').read_text(), 'new ordinary\nnew pinned\n')
                self.assertEqual((root / 'pages.csv').read_text(), 'committed university numbers')
                service.close.assert_called_once()
            finally:
                os.chdir(cwd)

    def test_star_scan_reaches_pages_five_six_and_seven_after_a_page_without_stars(self):
        class Response:
            def __init__(self, page):
                title = '⭐ old post' if page in (1, 5, 6, 7) else 'ordinary post'
                date = '2026-10-28' if page == 7 else '2026-10-27'
                self.text = f'<table><tbody><tr><td><a href="article.php?id=123&bwid={page}">{title}</a></td><td>{date}</td></tr></tbody></table><a href="view.php?id=123&page=7">last</a>'
            def raise_for_status(self):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
        session = MagicMock()
        session.get.side_effect = lambda url, **kw: Response(kw['params']['page'])
        urls, pages = collect_old_stars(session, 'https://dev-plato.pusan.ac.kr/mod/ubboard/view.php?id=123', '2026-10-28')
        self.assertEqual(pages, [1,2,3,4,5,6,7])
        self.assertEqual([url.split('bwid=')[1] for url in urls], ['1','5','6'])

    def test_ordered_mail_does_not_skip_an_earlier_unconfirmed_or_delayed_request(self):
        with tempfile.TemporaryDirectory() as temp:
            outbox = EmailOutbox(temp)
            first = outbox.enqueue({'event_key':'first','department':'test','title':'first','recipients':['self']})
            outbox.enqueue({'event_key':'second','department':'test','title':'second','recipients':['self']})
            job = outbox.claim(ordered=True)
            self.assertEqual(job['id'], first['id'])
            self.assertIsNone(outbox.claim(ordered=True))
            outbox.defer(job, True, 'awaiting_email_receipt')
            self.assertIsNone(outbox.claim(ordered=True))
            outbox.complete(job, 1)
            self.assertEqual(outbox.claim(ordered=True)['payload']['title'], 'second')

    def test_recovered_boards_append_once_and_preserve_existing_csv_bytes(self):
        path = Path(__file__).resolve().parents[1] / 'ops/restore_boards.py'
        spec = importlib.util.spec_from_file_location('restore_boards_for_test', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {'PAGE_NAME':'pages.csv'}):
            root = Path(temp)
            (root / 'together/crawler').mkdir(parents=True)
            (root / 'together/crawler/recovered_boards.json').write_text(json.dumps([{'department':'restored','previous_url':'https://old.invalid','page_url':'https://new.invalid','number':7}]))
            original = b'department,page_url,number\r\nexisting,https://existing.invalid,99\r\n'
            (root / 'pages.csv').write_bytes(original)
            self.assertEqual(module.restore_boards(root), ['restored'])
            once = (root / 'pages.csv').read_bytes()
            self.assertTrue(once.startswith(original))
            self.assertEqual(module.restore_boards(root), [])
            self.assertEqual((root / 'pages.csv').read_bytes(), once)

    def test_new_sources_preserve_the_old_rows_and_skip_existing_urls(self):
        path = Path(__file__).resolve().parents[1] / 'ops/restore_boards.py'
        spec = importlib.util.spec_from_file_location('append_sources_test', path)
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {'PAGE_NAME':'pages.csv'}):
            root = Path(temp); config = root / 'together/crawler'; config.mkdir(parents=True)
            (config / 'recovered_boards.json').write_text('[]')
            (config / 'additional_boards.json').write_text(json.dumps([
                {'department':'new department','page_url':'https://new.invalid/list','number':42},
                {'department':'same old board alias','page_url':'https://existing.invalid','number':0}]))
            original = b'department,page_url,number\r\nexisting,https://existing.invalid,99\r\n'
            (root / 'pages.csv').write_bytes(original)
            self.assertEqual(module.restore_boards(root), ['new department'])
            once = (root / 'pages.csv').read_bytes()
            self.assertTrue(once.startswith(original))
            self.assertIn(b'new department,https://new.invalid/list,42', once)
            self.assertEqual(module.restore_boards(root), [])
            self.assertEqual((root / 'pages.csv').read_bytes(), once)

    def test_invalid_source_baseline_cannot_partially_modify_the_csv(self):
        path = Path(__file__).resolve().parents[1] / 'ops/restore_boards.py'
        spec = importlib.util.spec_from_file_location('invalid_sources_test', path)
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {'PAGE_NAME':'pages.csv'}):
            root = Path(temp); config = root / 'together/crawler'; config.mkdir(parents=True)
            (config / 'recovered_boards.json').write_text('[]')
            (config / 'additional_boards.json').write_text(json.dumps([
                {'department':'valid','page_url':'https://valid.invalid','number':1},
                {'department':'invalid','page_url':'https://invalid.invalid','number':-1}]))
            original = b'department,page_url,number\nexisting,https://existing.invalid,99\n'
            (root / 'pages.csv').write_bytes(original)
            with self.assertRaises(AssertionError): module.restore_boards(root)
            self.assertEqual((root / 'pages.csv').read_bytes(), original)

    def test_authenticated_sources_append_without_replacing_completed_boundaries(self):
        path = Path(__file__).resolve().parents[1] / 'ops/restore_boards.py'
        spec = importlib.util.spec_from_file_location('authenticated_sources_test', path)
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {'PAGE_NAME':'pages.csv'}):
            root = Path(temp); config = root / 'together/crawler'; config.mkdir(parents=True)
            (config / 'recovered_boards.json').write_text('[]')
            (config / 'authenticated_boards.json').write_text(json.dumps([
                {'department':'old','page_url':'https://existing.invalid','number':1},
                {'department':'authenticated','page_url':'https://onestop.pusan.ac.kr/page?menuCD=000000000000386','number':2216}]))
            original = b'department,page_url,number\r\nold,https://existing.invalid,9999\r\n'
            (root / 'pages.csv').write_bytes(original)
            self.assertEqual(module.restore_boards(root), ['authenticated'])
            once = (root / 'pages.csv').read_bytes()
            self.assertTrue(once.startswith(original))
            self.assertEqual(module.restore_boards(root), [])
            self.assertEqual((root / 'pages.csv').read_bytes(), once)
