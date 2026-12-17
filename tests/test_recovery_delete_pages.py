import unittest
from unittest.mock import MagicMock,patch
from urllib.parse import parse_qs,urlsplit
from together.notices.intelligence.recovery import _delete_once
from together.notices.intelligence.post_editor import PostEditError


class RecoveryDeletePageTests(unittest.TestCase):
    board='https://dev-plato.pusan.ac.kr/mod/ubboard/view.php?id=1885169'
    article='https://dev-plato.pusan.ac.kr/mod/ubboard/article.php?id=1885169&bwid=200'
    subject='[기관] 「도우미」과정 홍보'

    def client(self,render):
        client=MagicMock();client._form_values.return_value={'id':'1885169','sesskey':'test'}
        def get(url,**kw):
            response=MagicMock();response.__enter__.return_value=response;response.text=render(url);return response
        client.get.side_effect=get;return client

    def form(self,pid,action='/mod/ubboard/action.php'):
        return '<form id="ubboard_list_form" action="'+action+'"><input name="manage[]" value="'+pid+'"></form>'

    def test_exact_target_on_later_literal_search_page_is_verified_before_delete(self):
        def render(url):
            q=parse_qs(urlsplit(url).query)
            if 'keyword' not in q:return self.form('100')
            self.assertEqual(q['keyword'],['도우미'])
            if q.get('page')==['3']:return self.form('200')
            return self.form('100')+'<div class="paging"><a href="'+self.board+'&amp;page=3">3</a></div>'
        client=self.client(render);checkpoint=MagicMock()
        with patch('together.notices.intelligence.recovery._links',side_effect=[{'200':self.article},{}]):_delete_once(client,self.board,self.article,self.subject,checkpoint)
        client.post_once.assert_called_once();self.assertEqual(client.post_once.call_args.kwargs['data']['manage[]'],'200');checkpoint.assert_called_once_with('delete_submitting')

    def test_unverified_login_page_never_authorizes_deletion(self):
        client=self.client(lambda url:self.form('100') if 'keyword' not in url else '<input name="username">')
        with patch('together.notices.intelligence.recovery._links',return_value={'200':self.article}):
            with self.assertRaises(PostEditError):_delete_once(client,self.board,self.article,self.subject,MagicMock())
        client.post_once.assert_not_called()

    def test_verified_checkbox_cannot_send_school_form_to_a_different_host(self):
        client=self.client(lambda url:self.form('200','https://evil.invalid/mod/ubboard/action.php'))
        with patch('together.notices.intelligence.recovery._links',return_value={'200':self.article}):
            with self.assertRaises(PostEditError):_delete_once(client,self.board,self.article,self.subject,MagicMock())
        client.post_once.assert_not_called()
