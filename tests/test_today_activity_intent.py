import unittest
from together.notices.intelligence.routing import verified_activity_category


class TodayActivityIntentTests(unittest.TestCase):
    def test_ai_participation_essay_is_classified_by_actual_submission(self):
        result = verified_activity_category('PNU AI융합교육 수기 공모전 참가자 모집',
            'AI 교육 참여 경험 수기 작성. 접수방법 학생역량지원시스템. 제출서류 공모전 제출 양식. 1,000자~3,000자.')
        self.assertEqual(result['category'], '[공모전] 문학/수기/에세이')
        self.assertIsNone(verified_activity_category('AI 프로그램 개발 공모전', '접수방법 온라인, 프로그램 구현과 수기 작성.'))

    def test_student_loan_plan_is_administration_even_with_scholarship_foundation(self):
        result = verified_activity_category('[한국장학재단] 학자금 대출 기본계획 안내',
            '대출금리 1.7%. 대출 신청 후 대출 실행. 장학금 수혜 시 상환해야 함.')
        self.assertEqual(result['category'], '해당없음')

    def test_loan_interest_support_is_not_treated_as_a_loan_plan(self):
        self.assertIsNone(verified_activity_category('학자금 대출 이자지원 장학금 신청',
            '대출금리와 대출 실행 내역 확인 후 이자 지원.'))

    def test_interview_result_is_administration_not_a_second_new_opportunity(self):
        result=verified_activity_category('동계 영어 역량강화 프로그램 1차 서류전형 결과 및 2차 면접전형 안내','면접대상: 1차 서류전형 합격자 45명. 서류전형 합격 여부는 개별 안내.')
        self.assertEqual(result['category'],'해당없음')

    def test_new_additional_recruitment_with_an_old_result_is_preserved(self):
        self.assertIsNone(verified_activity_category('서류전형 결과 및 추가모집 안내','면접대상: 서류전형 합격자, 신규 지원자 접수'))

    def test_existing_ai_service_manual_is_not_a_training_class(self):
        self.assertEqual(verified_activity_category('산지니 AI 활용 안내','서비스 제공. 이용대상 학생. 주요 기능 파일 분석. 사용방법 설명서 참조.')['category'],'해당없음')

    def test_real_ai_training_is_not_filtered_by_its_service_description(self):
        self.assertIsNone(verified_activity_category('산지니 AI 활용 안내','서비스 소개. 이용대상 학생. 주요 기능, 사용방법 실습. 교육일시 12월 22일, 수강신청 선착순.'))

    def test_paid_company_internship_with_actual_job_documents_is_employment(self):
        self.assertEqual(verified_activity_category('2027 KOTRA 해외무역관 현장실습제도 모집 안내','현장실습제도 참여. 실습지원비와 항공비 지원. 직무기술서 및 지원서 제출, 블라인드 채용.')['category'],'취업 정보')

    def test_generic_program_or_exploratory_visit_is_not_forced_into_employment(self):
        self.assertIsNone(verified_activity_category('KOTRA 해외 기업탐방 참가자 모집','교육 프로그램. 현장 견학과 직무 설명회를 진행.'))

    def test_company_and_faculty_consulting_grant_is_not_student_education(self):
        body='지원대상 기업 및 교원/의료진. 지식재산권 컨설팅, 투자유치, 기업 멘토링 지원.'
        self.assertEqual(verified_activity_category('산학협력 기업 지원 사업 공고',body)['category'],'해당없음')
        self.assertIsNone(verified_activity_category('학생 창업팀 기업 지원 사업 공고',body+' 학생 창업팀도 참여 가능.'))
