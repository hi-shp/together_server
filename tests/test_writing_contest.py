import unittest
from together.notices.intelligence.writing_contest import same_writing_contest


class WritingContestTests(unittest.TestCase):
    def context(self):
        return {'new_notice': {
            'title': '제4회 「효원 글쓰기 대회」 안내',
            'body_excerpt': '대회일시: 2027. 1. 7.(목) 14:00~17:00 장소: 성학관 803호 참가대상: 부산대학교 학부 재학생'},
            'recent_notices': [{
                'title': '제4회 효원 글쓰기 대회 개최 안내',
                'body_excerpt': '일시: 2027.1.7.(목) 14:00~17:00, 성학관 803호 대상: 부산대학교 학부 재학생 신청기한: 2027.1.6.'}]}

    def test_actual_schedule_matches(self):
        self.assertTrue(same_writing_contest(self.context()))

    def test_different_conditions_preserved(self):
        for old, new in [('2027.1.7.', '2027.1.8.'), ('14:00', '15:00'),
                         ('803호', '804호'), ('학부 재학생', '대학원생')]:
            with self.subTest(new=new):
                c = self.context()
                c['recent_notices'][0]['body_excerpt'] = c['recent_notices'][0]['body_excerpt'].replace(old, new)
                self.assertFalse(same_writing_contest(c))

    def test_other_round_preserved(self):
        c = self.context()
        c['new_notice']['title'] = c['new_notice']['title'].replace('4회', '5회')
        self.assertFalse(same_writing_contest(c))

    def test_missing_body_preserved(self):
        c = self.context()
        c['new_notice']['body_excerpt'] = ''
        self.assertFalse(same_writing_contest(c))

    def test_changed_notice_preserved(self):
        c = self.context()
        c['new_notice']['body_excerpt'] += ' 변경 안내'
        self.assertFalse(same_writing_contest(c))

    def test_bk21_deadlines_preserved(self):
        c = self.context()
        c['new_notice']['title'] = 'BK21 우수논문상 공모(~1/6)'
        c['recent_notices'][0]['title'] = 'BK21 우수논문상 공모(~1/5)'
        self.assertFalse(same_writing_contest(c))


if __name__ == '__main__':
    unittest.main()
