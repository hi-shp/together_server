import unittest
from unittest.mock import MagicMock
from urllib.parse import parse_qs,urlsplit

from together.notices.intelligence.recovery import _links
from together.notices.intelligence.post_editor import PostEditError


class RecoverySearchTests(unittest.TestCase):
    board='https://dev-plato.pusan.ac.kr/mod/ubboard/view.php?id=1885169'

    def page(self,pid,links=''):
        return ('<form id="ubboard_list_form"><input name="manage[]" value="'+pid+'">'
                '<a href="/mod/ubboard/article.php?id=1885169&amp;bwid='+pid+'">조음 실험 참가자 모집</a></form>'+links)

    def client(self,render):
        client=MagicMock()
        def get(url,**kw):
            response=MagicMock();response.text=render(url);response.__enter__.return_value=response
            return response
        client.get.side_effect=get
        return client

    def test_header_link_must_not_drop_search_and_scan_whole_board(self):
        header='<div class="page-header"><a href="'+self.board+'">교육 게시판</a></div>'
        client=self.client(lambda url:self.page('100',header))
        self.assertEqual(set(_links(client,self.board,'조음 실험 참가자 모집')),{'100'})
        self.assertEqual(client.get.call_count,1)

    def test_numbered_links_keep_keyword_even_when_school_omits_it(self):
        next_page='<div class="paging"><a href="'+self.board+'&amp;page=2">2</a></div>'
        def render(url):
            query=parse_qs(urlsplit(url).query)
            if query.get('page')==['2']:
                return self.page('200' if query.get('keyword')==['참가자'] else '999')
            return self.page('100',next_page)
        client=self.client(render)
        self.assertEqual(set(_links(client,self.board,'조음 실험 참가자 모집')),{'100','200'})
        self.assertEqual(client.get.call_count,2)

    def test_all_seven_matching_pages_are_read_once_with_canonical_query(self):
        def render(url):
            n=int(parse_qs(urlsplit(url).query).get('page',['1'])[0])
            links='<div class="paging">'+''.join('<a href="'+self.board+'&amp;page='+str(i)+'">'+str(i)+'</a>' for i in range(2,8))+'</div>'
            return self.page(str(100+n),links)
        client=self.client(render)
        self.assertEqual(set(_links(client,self.board,'조음 실험 참가자 모집')),{str(i) for i in range(101,108)})
        self.assertEqual(client.get.call_count,7)

    def test_verified_empty_result_does_not_follow_unfiltered_footer(self):
        client=self.client(lambda _: '<form id="ubboard_list_form"></form><div class="paging"><a href="'+self.board+'&amp;page=2">2</a></div>')
        self.assertEqual(_links(client,self.board,'조음 실험 참가자 모집'),{})
        self.assertEqual(client.get.call_count,1)

    def test_login_page_is_not_reported_as_no_existing_copy(self):
        client=self.client(lambda _: '<form action="/login.php"><input name="username"></form>')
        with self.assertRaises(PostEditError):_links(client,self.board,'조음 실험 참가자 모집')

    def test_other_host_and_board_pagination_are_not_followed(self):
        links='<div class="paging"><a href="https://example.org/mod/ubboard/view.php?id=1885169&amp;page=2">2</a><a href="/mod/ubboard/view.php?id=10&amp;page=2">2</a></div>'
        client=self.client(lambda _: self.page('100',links))
        self.assertEqual(set(_links(client,self.board,'조음 실험 참가자 모집')),{'100'})
        self.assertEqual(client.get.call_count,1)

    def test_broad_keyword_hits_do_not_download_unrelated_candidate_posts(self):
        html=self.page('100')+'<form id="other"></form>'
        html=html.replace('</form>', '<a href="/mod/ubboard/article.php?id=1885169&amp;bwid=999">다른 프로그램 참가자 모집</a></form>',1)
        client=self.client(lambda _:html)
        self.assertEqual(set(_links(client,self.board,'조음 실험 참가자 모집')),{'100'})

    def test_copy_title_with_only_star_policy_difference_is_kept(self):
        client=self.client(lambda _:self.page('100'))
        self.assertEqual(set(_links(client,self.board,'⭐조음 실험 참가자 모집')),{'100'})

    def test_highlight_span_does_not_invent_space_before_closing_quote(self):
        subject='[한문학과] 「내 손 안의 AI 건강·복지 도우미」과정 홍보'
        html=self.page('100').replace('조음 실험 참가자 모집',subject.replace('도우미','<span class="highlight">도우미</span>'))
        self.assertEqual(set(_links(self.client(lambda _:html),self.board,subject)),{'100'})

    def test_highlight_preserves_real_word_spaces_and_rejects_different_title(self):
        subject='조음 실험 참가자 모집'
        for actual,expected in [('조음 실험 <span>참가자</span> 모집',{'100'}),('조음 실험 <span>참가자</span> 추가 모집',set())]:
            html=self.page('100').replace(subject,actual)
            self.assertEqual(set(_links(self.client(lambda _:html),self.board,subject)),expected)

    def test_indentation_before_copied_star_does_not_hide_accepted_copy(self):
        subject='[학생성공개발원] 글로벌 비즈니스 영어 역량강화 프로그램 서류전형 결과'
        html=self.page('100').replace('조음 실험 참가자 모집','\n    ⭐'+subject.replace('비즈니스','<span>비즈니스</span>')+'\n')
        self.assertEqual(set(_links(self.client(lambda _:html),self.board,'⭐'+subject)),{'100'})
