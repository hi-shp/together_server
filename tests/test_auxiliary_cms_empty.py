from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock
from bs4 import BeautifulSoup
from together.crawler.auxiliary_cms import collect


class AuxiliaryEmptyTests(unittest.TestCase):
    url='https://www.pusan.ac.kr/kor/CMS/Board/Board.do?mCode=MN077'

    def run_collect(self,html):
        page=SimpleNamespace(page_url=self.url,number=1494000,department='부산대학교(학술행사)')
        event,result=MagicMock(),MagicMock()
        notices,number=collect(page,BeautifulSoup(html,'html.parser'),self.url,494,event,result)
        return notices,number,event,result

    def test_official_no_articles_wording_is_empty_not_failed_and_keeps_cursor(self):
        notices,number,event,result=self.run_collect('<table><tbody><tr><td colspan="5">등록된 게시글이 없습니다.</td></tr></tbody></table>')
        self.assertEqual(notices,[]);self.assertEqual(number,1494000);result.assert_called_once_with(True)
        self.assertNotIn('level',event.call_args.kwargs)

    def test_unknown_linkless_rows_are_still_unconfirmed_not_a_normal_empty_board(self):
        _,number,_,result=self.run_collect('<table><tbody><tr><td>서버 점검 중</td></tr></tbody></table>')
        self.assertEqual(number,1494000);result.assert_called_once_with(False)

    def test_real_new_academic_article_remains_collected_in_number_order(self):
        html='<table><tbody>'+''.join('<tr><td class="subject"><a href="?mCode=MN077&amp;mgr_seq=2&amp;board_seq='+str(n)+'">학술행사 안내</a></td></tr>' for n in [1494002,1494001])+'</tbody></table>'
        notices,number,_,result=self.run_collect(html)
        self.assertEqual([int(url.rsplit('=',1)[1]) for url in notices],[1494001,1494002]);self.assertEqual(number,1494002);result.assert_called_once_with(True)
