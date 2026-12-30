import io
import json
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import zipfile

from together.notices.intelligence.document_context import document_text, decision_body, _documents
from together.notices.intelligence.context import duplicate_context
from together.storage.attachment_material import MAX_MATERIAL_BYTES


class DocumentContextTests(unittest.TestCase):
    title = '[언어교육원] 겨울학기 대학원 학위청구 외국어시험(영어) 대체강좌 수강생 모집 안내'

    def hwp(self, text, flags=0):
        header = bytearray(256); header[:17] = b'HWP Document File'; header[35] = 5
        struct.pack_into('<I', header, 36, flags)
        raw = text.encode('utf-16le'); section = struct.pack('<I', 67 | len(raw) << 20) + raw
        doc = MagicMock(); doc.__enter__.return_value = doc
        doc.openstream.side_effect = lambda path: io.BytesIO(bytes(header) if path == 'FileHeader' else section)
        doc.listdir.return_value = [['BodyText','Section0']]; doc.get_size.return_value = len(section)
        return patch('olefile.OleFileIO', return_value=doc)

    def test_hwp_reads_all_paragraphs_including_schedule_after_preview_length(self):
        text = '모집 안내 ' * 300 + '2026.12.1~12.11 접수, 영어, 12.28 개강, 180명'
        with self.hwp(text):
            self.assertEqual(document_text(bytes.fromhex('d0cf11e0a1b11ae1')), text)

    def test_unknown_encrypted_oversized_and_truncated_documents_stay_unknown(self):
        self.assertEqual(document_text(b'<html>login</html>'), '')
        self.assertEqual(document_text(b'x' * (MAX_MATERIAL_BYTES + 1)), '')
        with self.hwp('기밀', flags=2): self.assertEqual(document_text(bytes.fromhex('d0cf11e0a1b11ae1')), '')
        with self.hwp('\x01잘린컨트롤'): self.assertEqual(document_text(bytes.fromhex('d0cf11e0a1b11ae1')), '')

    def test_hwpx_preserves_paragraph_and_table_text(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream,'w') as doc:
            doc.writestr('Contents/section0.xml', '<s><p><t>영어</t></p><table><t>12월 1~11일 접수</t></table></s>')
        self.assertEqual(document_text(stream.getvalue()), '영어\n12월 1~11일 접수')

    def test_existing_html_and_unrelated_notices_do_not_download_documents(self):
        with patch('together.notices.intelligence.document_context._documents') as documents:
            self.assertEqual(decision_body(self.title, '기존 본문 ' * 30, 'url', '.', {}), '기존 본문 ' * 30)
            self.assertEqual(decision_body('다른 프로그램 모집', '', 'url', '.', {}), '')
        documents.assert_not_called()

    def test_short_program_notice_reads_plan_and_identifies_unread_attachments(self):
        meta = {'attachment_links': [
            {'url': 'https://dhc.pusan.ac.kr/a.hwp', 'name': 'DH II 운영 계획(안).hwp'},
            {'url': 'https://dhc.pusan.ac.kr/a.zip', 'name': '홍보 포스터.zip'},
        ]}
        with tempfile.TemporaryDirectory() as root, patch(
            'together.notices.intelligence.document_context._documents',
            return_value=(('DH II 운영 계획(안).hwp', 'a' * 64, '2027년 1월 12~15일, 학부생 및 대학원생'),),
        ) as documents:
            body = decision_body('DH 다가가기 II', '신청 링크', 'source', root, meta)
        self.assertTrue(body.startswith('신청 링크'))
        self.assertIn('2027년 1월 12~15일', body)
        self.assertIn('추가 조건이 없다고 단정하지', body)
        self.assertEqual(documents.call_args.args[-1], ('DH II 운영 계획(안).hwp',))

    def test_short_program_candidate_uses_frozen_plan_and_keeps_local_condition(self):
        record = {'article_url': 'https://dev-plato.pusan.ac.kr/mod/ubboard/article.php?id=1&bwid=2',
                  'file_hashes': {'운영계획.hwp': 'a' * 64, '포스터.zip': 'b' * 64}}
        with patch('together.notices.intelligence.document_context._record', return_value=record), patch(
            'together.notices.intelligence.document_context._documents',
            return_value=(('운영계획.hwp', 'a' * 64, '공통 접수는 1월 11일까지'),),
        ) as documents:
            body = decision_body('비교과 프로그램', '우리 학과는 1월 9일까지 제출', 'old', '.', {})
        self.assertIn('우리 학과는 1월 9일까지 제출', body)
        self.assertIn('공통 접수는 1월 11일까지', body)
        self.assertEqual(documents.call_args.args[2], record['article_url'])
        self.assertEqual(documents.call_args.args[3], (('운영계획.hwp', 'a' * 64),))

    def test_unreadable_program_plan_does_not_invent_body(self):
        meta = {'attachment_links': [{'url': 'https://dhc.pusan.ac.kr/a.hwp', 'name': '운영계획.hwp'}]}
        with tempfile.TemporaryDirectory() as root, patch(
            'together.notices.intelligence.document_context._documents', return_value=(),
        ):
            self.assertEqual(decision_body('비교과 프로그램', '접수 안내', 'source', root, meta), '접수 안내')

    def test_image_only_current_notice_gets_document_text_without_changing_html(self):
        meta={'attachment_links':[{'url':'https://www.pusan.ac.kr/download.do?x=1','name':'모집.hwp'},
                                  {'url':'https://www.pusan.ac.kr/a.png','name':'포스터.png','image_excluded_from_download':True}]}
        with tempfile.TemporaryDirectory() as root, patch('together.notices.intelligence.document_context._documents', return_value=(('모집.hwp','a'*64,'전체 신청 조건 '*30),)) as docs:
            body=decision_body(self.title, '학과 12월 8일 마감', 'source', root, meta)
        self.assertTrue(body.startswith('학과 12월 8일 마감'))
        self.assertIn('전체 신청 조건',body)
        self.assertEqual(len(docs.call_args.args[-1]),1)

    def test_candidate_uses_frozen_publication_not_changed_original(self):
        with tempfile.TemporaryDirectory() as root:
            folder=Path(root)/'.runtime/intelligence';folder.mkdir(parents=True)
            (folder/'published-posts.json').write_text(json.dumps({'schema':1,'posts':[{'article_url':'https://dev-plato.pusan.ac.kr/mod/ubboard/article.php?id=1&bwid=2','notice':{'source_url':'old'},'file_hashes':{'모집.hwp':'a'*64}}]}),encoding='utf-8')
            with patch('together.notices.intelligence.document_context._documents',return_value=(('모집.hwp','a'*64,'과거에 실제 게시된 신청 조건 '*20),)) as docs:
                body=decision_body(self.title,'','old',root,{'attachment_links':[{'url':'https://changed.pusan.ac.kr/new.hwp','name':'변경.hwp'}]})
        self.assertIn('과거에 실제 게시된',body)
        self.assertIn('bwid=2',docs.call_args.args[2])

    def test_unread_addendum_or_incomplete_scan_is_not_presented_as_complete_evidence(self):
        for extra in ({'url':'https://www.pusan.ac.kr/local.zip','name':'학과별 추가조건.zip'}, None):
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as root:
                meta={'attachment_links':[{'url':'https://www.pusan.ac.kr/a.hwp','name':'공통.hwp'}]}
                if extra:meta['attachment_links'].append(extra)
                else:meta['attachment_scan_complete']=False
                with patch('together.notices.intelligence.document_context._documents') as documents:
                    self.assertEqual(decision_body(self.title,'','new',root,meta),'')
                documents.assert_not_called()

    def pdf(self, texts, password=None):
        from pypdf import PdfWriter
        from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
        writer=PdfWriter()
        for text in texts:
            page=writer.add_blank_page(width=612,height=792)
            font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Helvetica')})
            page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):font})})
            stream=DecodedStreamObject();stream.set_data(('BT /F1 12 Tf 72 720 Td ('+text+') Tj ET').encode('ascii'))
            page[NameObject('/Contents')]=writer._add_object(stream)
        if password:writer.encrypt(password)
        output=io.BytesIO();writer.write(output);return output.getvalue()

    def test_pdf_reads_real_text_from_every_page(self):
        data=self.pdf(['2026 winter English course 180 students','Registration 2026-12-01 to 2026-12-11'])
        text=document_text(data)
        self.assertIn('English course 180',text)
        self.assertIn('2026-12-01 to 2026-12-11',text)

    def test_encrypted_malformed_or_oversized_page_pdf_stays_unknown(self):
        for data in (self.pdf(['private'],password='secret'),self.pdf(['']*21),b'%PDF-1.7\ninvalid'):
            with self.subTest(size=len(data)):self.assertEqual(document_text(data),'')

    def test_readable_pdf_addendum_keeps_its_distinct_department_deadline(self):
        meta={'attachment_links':[{'url':'https://www.pusan.ac.kr/a.hwp','name':'공통.hwp'},
                                  {'url':'https://www.pusan.ac.kr/local.pdf','name':'학과별 추가조건.pdf'}]}
        with tempfile.TemporaryDirectory() as root,patch('together.notices.intelligence.document_context._documents',return_value=(('공통.hwp','a'*64,'공통 모집 안내 '*30),('학과별 추가조건.pdf','b'*64,'우리 학과는 학과사무실에 12월 8일까지 제출'))):
            result=decision_body(self.title,'','new',root,meta)
        self.assertIn('공통 모집 안내',result)
        self.assertIn('학과사무실에 12월 8일까지 제출',result)

    def test_duplicate_context_recovers_both_empty_bodies_before_missing_body_guard(self):
        import sqlite3
        from datetime import datetime
        with tempfile.TemporaryDirectory() as root:
            folder=Path(root)/'.runtime/intelligence';folder.mkdir(parents=True)
            with sqlite3.connect(folder/'observations.sqlite3') as db:
                db.execute('CREATE TABLE notices(id INTEGER PRIMARY KEY,observed_at TEXT,title TEXT,source_url TEXT,department TEXT,body_excerpt TEXT,metadata_json TEXT)')
                db.execute('INSERT INTO notices VALUES(1,?,?,?,?,?,?)',('2026-11-20T10:00:00',self.title,'old','대학 공지','','{}'))
            ann=SimpleNamespace(title=self.title,url='new',content_text='',metadata={})
            with patch('together.notices.intelligence.document_context.decision_body', side_effect=lambda title,body,source,*args:'2026 겨울 영어 접수 12월 1~11일 ' * 20):
                result=duplicate_context(ann,'대학 공지',[self.title],{self.title:datetime(2026,11,20,10)},root)
            self.assertGreater(len(result['new_notice']['body_excerpt']),80)
            self.assertGreater(len(result['recent_notices'][0]['body_excerpt']),80)

    def test_actual_representative_recheck_retains_recovered_document_evidence(self):
        from datetime import datetime
        from together.notices import history
        from together.operations.events import duplicate_match
        previous = self.title.replace('겨울학기', '2026학년도 겨울학기')
        calls = []
        def compare(title, candidates, *, context_provider):
            calls.append(title)
            if len(calls) == 2:
                context = context_provider(candidates)
                self.assertGreater(len(context['new_notice']['body_excerpt']),80)
                self.assertGreater(len(context['recent_notices'][0]['body_excerpt']),80)
            duplicate_match.set({'title':candidates[0],'source_url':'https://old.pusan.ac.kr/post'})
            return '중복'
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/'titles.txt';path.write_text(datetime.now().strftime('%Y-%m-%d %H:%M:%S')+'$'+previous+'\n',encoding='utf-8')
            ann=SimpleNamespace(title=self.title,url='https://new.pusan.ac.kr/post',content_text='',metadata={})
            representative=MagicMock(side_effect=[{'status':'recheck','_actual_candidates':[{'title':previous,'source_url':'https://old.pusan.ac.kr/post','body_excerpt':''}]},{'status':'verified','article_url':'https://dev-plato.pusan.ac.kr/mod/ubboard/article.php?id=1&bwid=2'}])
            with patch.object(history,'BASE_DIR',Path(root)),patch.object(history,'check_title_similarity',side_effect=compare),patch.object(history,'event'),patch('together.notices.intelligence.document_context.decision_body',side_effect=lambda title,body,*args:body or '2026 겨울 영어 동일 강좌 접수 12월 1~11일 '*10):
                result=history.is_recent_title_duplicate(self.title,str(path),announcement=ann,department='대학 공지',representative_check=representative)
        self.assertEqual(result,'중복')
        self.assertEqual(len(calls),2)


if __name__ == '__main__': unittest.main()
