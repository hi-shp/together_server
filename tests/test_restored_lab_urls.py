import unittest
from together.crawler.pages import AnnouncementPage


class RestoredLabUrlTests(unittest.TestCase):
    def test_nmel_official_notice_menu_keeps_original_identity_and_cursor(self):
        old='https://nmel.pusan.ac.kr/nmel_/69036/subview.do';new='https://nmel.pusan.ac.kr/nmel/19130/subview.do'
        p=AnnouncementPage('나노구조소재공학연구실(공지)',old,'https://nmel.pusan.ac.kr',7)
        self.assertEqual(p.source_url,old);self.assertEqual(p.page_url,new);self.assertEqual(p.number,7)

    def test_drugdelivery_official_notice_menu_keeps_original_identity_and_cursor(self):
        old='https://drugdelivery.pusan.ac.kr/drugdelivery_/68894/subview.do';new='https://drugdelivery.pusan.ac.kr/drugdelivery/19062/subview.do'
        p=AnnouncementPage('부산대 유진욱 교수 연구실(공지)',old,'https://drugdelivery.pusan.ac.kr',1)
        self.assertEqual(p.source_url,old);self.assertEqual(p.page_url,new);self.assertEqual(p.number,1)
