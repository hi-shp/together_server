import gzip,hashlib,json,sqlite3,tempfile,unittest
import sys
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch,MagicMock
from together.notices.intelligence import poster_context as p


class PosterContextTests(unittest.TestCase):
    source='https://soc.pusan.ac.kr/bbs/soc/1/2/artclView.do'
    html='<div><img src="/poster.png"></div>'
    text='북구 지역사회 연구 세미나 2026년 12월 22일 14:00~17:20 부산 북구청 소회의실 본관 2층. '+('사회학과 조사 결과 발표 ' * 10)

    def test_sparse_poster_is_decision_context_not_a_duplicate_verdict_or_upload(self):
        with patch.object(p.shutil,'which',return_value='/bin/tesseract'),patch.object(p,'_download',return_value=b'poster'),patch.object(p,'_ocr',return_value=self.text):
            body=p.poster_body('',self.source,'.',html=self.html)
        self.assertIn(self.text,body);self.assertIn('오인식 가능',body);self.assertNotIn('중복',body)

    def test_existing_complete_text_does_not_download_images(self):
        with patch.object(p,'_download') as download:
            original='행사 일정과 대상 안내 '*30
            self.assertEqual(p.poster_body(original,self.source,'.',html=self.html),original)
        download.assert_not_called()

    def test_unavailable_recognition_or_unreadable_image_keeps_first_notice_evidence_unknown(self):
        with patch.object(p,'_download',return_value=b'image'),patch.object(p,'_ocr',return_value=''):
            self.assertEqual(p.poster_body('',self.source,'.',html=self.html),'')
        with patch.object(p.shutil,'which',return_value='/bin/tesseract'),patch.object(p,'_download',return_value=b''):
            self.assertEqual(p.poster_body('',self.source,'.',html=self.html),'')

    def test_incomplete_or_large_poster_set_is_not_presented_as_complete_evidence(self):
        with patch.object(p.shutil,'which',return_value='/bin/tesseract'),patch.object(p,'_download',side_effect=[b'a',b'']),patch.object(p,'_ocr',return_value=self.text):
            self.assertEqual(p.poster_body('',self.source,'.',html='<img src="/a.png"><img src="/b.png">'),'')
        with patch.object(p.shutil,'which',return_value='/bin/tesseract'),patch.object(p,'_download') as download:
            self.assertEqual(p.poster_body('',self.source,'.',html='<img src="/a.png"><img src="/b.png"><img src="/c.png">'),'')
        download.assert_not_called()

    def test_external_hosts_credentials_ports_and_data_urls_are_not_fetched(self):
        for url in ['https://pusan.ac.kr.evil.invalid/a.png','http://127.0.0.1/a.png','https://x.pusan.ac.kr:8080/a.png','https://user:pass@x.pusan.ac.kr/a.png','data:image/png,abc']:
            with self.subTest(url=url):self.assertFalse(p._allowed(url))
        self.assertTrue(p._allowed('https://soc.pusan.ac.kr:443/poster.png'))

    def test_redirect_to_external_host_is_rejected_before_a_second_request(self):
        response=MagicMock();response.__enter__.return_value=response;response.status_code=302;response.headers={'Location':'https://evil.invalid/poster.png'}
        with patch.object(p.requests,'get',return_value=response) as get:
            self.assertEqual(p._download('https://soc.pusan.ac.kr/a.png',p.time.monotonic()+25),b'')
        self.assertEqual(get.call_count,1)

    def test_frozen_collection_respects_historical_time_and_blob_hash(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)/'.runtime/intelligence/collection';root.mkdir(parents=True)
            with sqlite3.connect(root/'index.sqlite3') as db:
                db.execute('CREATE TABLE samples(source_url TEXT,artifact TEXT,first_seen TEXT)')
                for time,text in [('2026-12-17T15:58:34+09:00','<img src="/old.png">'),('2026-12-17T17:00:00+09:00','<img src="/future.png">')]:
                    raw=json.dumps({'body_html':text}).encode();sha=hashlib.sha256(raw).hexdigest();path=root/'bodies'/sha[:2]/(sha+'.json.gz');path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(gzip.compress(raw));db.execute('INSERT INTO samples VALUES(?,?,?)',(self.source,str(path.relative_to(root)).replace('\\','/'),time))
            self.assertEqual(p._frozen_html(folder,self.source,'2026-12-17T16:00:00+09:00'),'<img src="/old.png">')
            self.assertEqual(p._frozen_html(folder,self.source,'2026-12-17T15:00:00+09:00'),'')

    def test_identical_image_bytes_reuse_ocr_without_a_second_process(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(p.shutil,'which',return_value='/bin/tesseract'),patch.object(p,'_prepared_image',return_value=b'prepared'),patch.object(p.subprocess,'run',return_value=MagicMock(returncode=0,stdout=self.text.encode())) as run:
            self.assertEqual(p._ocr(b'poster',folder,p.time.monotonic()+25),self.text.strip())
            self.assertEqual(p._ocr(b'poster',folder,p.time.monotonic()+25),self.text.strip())
            self.assertEqual(run.call_count,1)
            self.assertNotIn('preexec_fn', run.call_args.kwargs)
            self.assertEqual(list(Path(folder).rglob('poster')),[])

    def test_three_candidates_share_one_time_budget_and_context_cache(self):
        @p.bounded_poster_evidence
        def decision():
            a=p.poster_body('',self.source,'.',html=self.html)
            b=p.poster_body('',self.source,'.',html=self.html)
            return a,b,p._decision_deadline.get()
        with patch.object(p.shutil,'which',return_value='/bin/tesseract'),patch.object(p,'_download',return_value=b'poster') as download,patch.object(p,'_ocr',return_value=self.text):
            a,b,deadline=decision()
        self.assertEqual(a,b);self.assertEqual(download.call_count,1)
        self.assertIsNone(p._decision_deadline.get());self.assertIsNone(p._decision_cache.get())

    def api_fixture(self, content, finish='stop'):
        import together.integrations as integrations
        fake=SimpleNamespace(CATEGORY_MODEL='configured-model',_retry_api_at=0,client=MagicMock())
        fake.client.with_options.return_value.chat.completions.create.return_value=SimpleNamespace(choices=[SimpleNamespace(finish_reason=finish,message=SimpleNamespace(content=content))])
        return integrations,fake

    def test_remote_poster_facts_use_configured_model_and_one_accounted_request(self):
        integrations,fake=self.api_fixture(json.dumps({'text':self.text,'identity_complete':True}))
        with patch.object(integrations,'openai_client',fake,create=True),patch('together.storage.decision_provider.DecisionProvider') as provider,patch('together.storage.api_usage.ApiAccounting') as accounting:
            provider.return_value.enabled=True;provider.return_value.exhausted=False;provider.return_value.reserve.return_value='reserved'
            self.assertEqual(p._api_ocr(b'png','.',p.time.monotonic()+25),self.text.strip())
            accounting.return_value.record.assert_called_once();provider.return_value.settle.assert_called_once()
            call=fake.client.with_options.return_value.chat.completions.create.call_args.kwargs
            self.assertEqual(call['model'],'configured-model');self.assertEqual(call['max_completion_tokens'],500)

    def test_exhausted_credit_does_not_submit_an_image_or_change_provider(self):
        integrations,fake=self.api_fixture('{}')
        with patch.object(integrations,'openai_client',fake,create=True),patch('together.storage.decision_provider.DecisionProvider') as provider:
            provider.return_value.enabled=True;provider.return_value.exhausted=True
            self.assertEqual(p._api_ocr(b'png','.',p.time.monotonic()+25),'')
            provider.return_value.reserve.assert_not_called();fake.client.with_options.assert_not_called()

    def test_truncated_or_invalid_remote_text_is_unknown_and_never_double_accounted(self):
        for content,finish in [('bad json','stop'),(json.dumps({'text':self.text,'identity_complete':True}),'length'),(json.dumps({'text':self.text,'identity_complete':False}),'stop')]:
            integrations,fake=self.api_fixture(content,finish)
            with self.subTest(finish=finish,content=content),patch.object(integrations,'openai_client',fake,create=True),patch('together.storage.decision_provider.DecisionProvider') as provider,patch('together.storage.api_usage.ApiAccounting') as accounting:
                provider.return_value.enabled=True;provider.return_value.exhausted=False;provider.return_value.reserve.return_value='reserved'
                self.assertEqual(p._api_ocr(b'png','.',p.time.monotonic()+25),'')
                self.assertEqual(fake.client.with_options.return_value.chat.completions.create.call_count,1)
                accounting.return_value.record.assert_called_once();provider.return_value.settle.assert_called_once()
