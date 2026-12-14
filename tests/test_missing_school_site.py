import os,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from together.crawler import announcements


class MissingSchoolSiteTests(unittest.TestCase):
    url='https://example.pusan.ac.kr/example/1/subview.do'
    stopped='<title>알림메세지</title><p>사이트이(가) 존재 하지 않습니다.</p>'

    def test_official_missing_site_is_unavailable_not_deferred_and_keeps_cursor(self):
        page=SimpleNamespace(page_url=self.url,department='연구실',number=42)
        response=SimpleNamespace(text=self.stopped,url=self.url)
        with patch.object(announcements,'_get_board_response',return_value=response) as get,patch.object(announcements,'record_board_result') as state,patch.object(announcements,'record_board_deferred') as deferred,patch.object(announcements,'event'),patch('together.crawler.list_recovery.recover_list',return_value=None):
            self.assertEqual(announcements.get_anns_url(page,1),([],42))
            state.assert_called_once_with(None);deferred.assert_not_called();self.assertEqual(get.call_count,1)

    def test_missing_site_is_checked_again_and_reopened_real_notices_are_collected(self):
        page=SimpleNamespace(page_url=self.url,department='연구실',number=42)
        reopened='<title>알림메세지</title><table><tbody><tr><td class="_artclTdNum">43</td><td class="_artclTdTitle"><a class="artclLinkView" href="/bbs/example/1/123/artclView.do">사이트이(가) 존재 하지 않습니다. 안내 변경</a></td></tr></tbody></table>'
        previous=Path.cwd()
        with tempfile.TemporaryDirectory() as directory:
            try:
                os.chdir(directory);Path('yesterday.txt').write_text('\n\n',encoding='utf-8')
                with patch.object(announcements,'_get_board_response',return_value=SimpleNamespace(text=self.stopped,url=self.url)) as get,patch.object(announcements,'record_board_result') as state,patch.object(announcements,'record_board_deferred'),patch.object(announcements,'event'),patch('together.crawler.list_recovery.recover_list',return_value=None):
                    self.assertEqual(announcements.get_anns_url(page,1),([],42))
                    get.return_value=SimpleNamespace(text=reopened,url=self.url)
                    self.assertEqual(announcements.get_anns_url(page,1),(['https://example.pusan.ac.kr/bbs/example/1/123/artclView.do'],43))
                    self.assertEqual([c.args[0] for c in state.call_args_list],[None,True])
            finally:os.chdir(previous)

    def test_unknown_or_login_shell_is_still_unconfirmed_not_a_closed_site(self):
        page=SimpleNamespace(page_url=self.url,department='연구실',number=42)
        response=SimpleNamespace(text='<title>로그인</title><p>일시적으로 사용할 수 없습니다.</p>',url=self.url)
        with patch.object(announcements,'_get_board_response',return_value=response),patch.object(announcements,'record_board_result') as state,patch.object(announcements,'record_board_deferred') as deferred,patch.object(announcements,'event'),patch('together.crawler.list_recovery.recover_list',return_value=None):
            self.assertEqual(announcements.get_anns_url(page,1),([],42))
            state.assert_not_called();deferred.assert_called_once_with()
