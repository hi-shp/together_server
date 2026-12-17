import unittest
from together.notices.intelligence.recovery import _same_relocated_material


class RecoveryHtmlMaterialTests(unittest.TestCase):
    def test_native_void_tag_serialization_reconciles_accepted_copy(self):
        a={'subject':'도우미 교육','body_html':'<p>신청</p><img src="https://a.pusan.ac.kr/poster.png">','notice':None,'files':[]}
        self.assertTrue(_same_relocated_material(a,dict(a,subject='⭐도우미 교육',notice=False,body_html=a['body_html'].replace('png">','png"/>'))))

    def test_semantic_body_title_pin_and_attachment_changes_are_protected(self):
        a={'subject':'교육','body_html':'<p>12월 22일</p><img src="https://a.pusan.ac.kr/1.png">','notice':False,'files':[{'name':'안내.pdf','sha256':'one'}]}
        for change in [{'subject':'다른 교육'},{'body_html':a['body_html'].replace('22일','23일')},{'body_html':a['body_html'].replace('1.png','2.png')},{'notice':True},{'files':[]},{'files':[{'name':'안내.pdf','sha256':'two'}]}]:
            with self.subTest(change=change):self.assertFalse(_same_relocated_material(a,dict(a,**change)))
