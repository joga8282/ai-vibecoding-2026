from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import unittest
from unittest.mock import patch
import httpx

from app.research.semantic_models import SemanticSettings
from app.research.semantic_provider import LocalSemanticProvider, SemanticProviderError, settings_fingerprint
from app.research.semantic_validation import normalize, validate_output, make_chunks
from app.research.semantic_pipeline import SemanticWorker
from app.research.semantic_report import build_report, render_report_html, render_report_csv
from app.research.worker import ResearchWorker
from tests import test_research_folder_automation as folder_tests


def fixture_output(text):
    return {"metadata":[],"companies":[],"numbers":[],"claims":[{
        "industry_id":"semiconductors","dimension":"long_term_demand",
        "direction":"negative" if "decline" in text else "positive","statement":"Synthetic demand outlook",
        "period":"2027" if "2027" in text else None,"metric":"demand","kind":"forecast","quote":text,
    }]}


class FakeProvider:
    def __init__(self):
        self.calls=[]
    def models(self):
        return [{"name":SemanticSettings().model,"digest":"synthetic-digest","size":0}]
    def verify(self,settings):
        if settings.model_digest and settings.model_digest!="synthetic-digest":
            raise SemanticProviderError("local_model_digest_changed")
        return self.models()[0]
    async def analyze_async(self,text,settings):
        self.calls.append(text)
        return fixture_output(text)


def source_chunk(text,ocr=False):
    normalized,offsets=normalize(text)
    return {"text":normalized,"raw":text,"offsets":offsets,"document_id":"synthetic-doc","evidence_id":1,
            "page":1,"layer":"native","ocr_unreviewed":ocr}


class SemanticValidationTests(unittest.TestCase):
    def test_normalized_quote_maps_back_to_exact_original_offsets(self):
        raw="  In 2027, semiconductor\n industry demand grows 20%.  "
        chunk=source_chunk(raw)
        result=validate_output(fixture_output(chunk["text"]),chunk)
        item=result['accepted']['claims'][0]
        citation=item['citation']
        self.assertEqual(raw[citation['start']:citation['end']],citation['quote'])
        self.assertIn('\n',citation['quote'])
        self.assertFalse(citation['human_verified'])

    def test_fabricated_quote_or_period_is_rejected(self):
        chunk=source_chunk('In 2027, semiconductor demand grows 20%.')
        output=fixture_output(chunk['text'])
        for key,value in [('quote','Invented evidence'),('period','2030')]:
            invalid=deepcopy(output)
            invalid['claims'][0][key]=value
            checked=validate_output(invalid,chunk)
            self.assertEqual(checked['accepted']['claims'],[])
            self.assertEqual(len(checked['rejected']),1)

    def test_numbers_require_value_unit_and_period_linkage(self):
        text='In 2027, revenue is 1,200억원 and demand grows 5%.'
        chunk=source_chunk(text)
        base={"metadata":[],"companies":[],"claims":[],"numbers":[{"raw_value":"1,200","unit":"억원","period":"2027","description":"Revenue","kind":"forecast","quote":text}]}
        checked=validate_output(base,chunk)
        self.assertEqual(checked['accepted']['numbers'][0]['value'],'1200')
        broken=deepcopy(base)
        broken['numbers'][0]['unit']='%'
        self.assertEqual(validate_output(broken,chunk)['rejected'][0]['reason'],'number_unit_not_linked')

    def test_company_symbol_and_published_date_are_not_invented(self):
        text='Published: 2026-10-30. SyntheticChip (123456) manufactures semiconductors.'
        output={"claims":[],"numbers":[],"metadata":[{"field":"published_date","value":"2026-10-29","quote":text}],
                "companies":[{"name":"SyntheticChip","symbol":"999999","industry_ids":["semiconductors"],"relationship":"Manufacturer","quote":text}]}
        checked=validate_output(output,source_chunk(text))
        self.assertEqual(len(checked['rejected']),2)
        self.assertFalse(checked['accepted']['companies'])

    def test_unreviewed_ocr_claims_are_visible_but_not_score_eligible(self):
        text='In 2027 semiconductor demand grows.'
        result=validate_output(fixture_output(text),source_chunk(text,ocr=True))
        self.assertEqual(len(result['accepted']['claims']),1)
        self.assertFalse(result['accepted']['claims'][0]['score_eligible'])

    def test_local_provider_never_uses_remote_models_redirects_or_tools(self):
        sent=[]
        def handler(request):
            self.assertEqual(request.url.host,'127.0.0.1')
            if request.url.path=='/api/tags':
                return httpx.Response(200,json={"models":[{"name":"local-test","digest":"d"},{"name":"remote-test","digest":"r","remote_host":"https://example.com"}]})
            body=json.loads(request.content)
            sent.append(body)
            return httpx.Response(200,json={"model":"local-test","done_reason":"stop","message":{"content":json.dumps({k:[] for k in body['format']['properties']})}})
        provider=LocalSemanticProvider(httpx.MockTransport(handler))
        self.assertEqual(len(provider.models()),1)
        provider.analyze('synthetic',SemanticSettings(model='local-test',model_digest='d'))
        self.assertNotIn('tools',sent[0])
        self.assertEqual(sent[0]['options']['num_gpu'],0)
        self.assertIsInstance(sent[0]['format'],dict)
        with self.assertRaises(SemanticProviderError):
            provider.verify(SemanticSettings(model='remote-test'))


class SemanticPipelineTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=folder_tests.FolderAutomationTests.asyncSetUp
    asyncTearDown=folder_tests.FolderAutomationTests.asyncTearDown
    batch=folder_tests.FolderAutomationTests.batch

    async def prepared(self,text='In 2027 semiconductor industry demand grows 20%.',config=None):
        (self.source/'source.pdf').write_bytes(folder_tests.synthetic_pdf(text))
        bid=await self.batch()
        from app.research.folder_sources import FolderIngestionWorker
        await FolderIngestionWorker(self.repository,self.storage).process_one()
        document=(await self.repository.list_documents())[0]
        await self.repository.finish_pdf_job(document['job_id'],document['id'],[text])
        settings=config or SemanticSettings(enabled=True,model_digest='synthetic-digest')
        run_id,_=await self.repository.create_semantic_run(bid,'synthetic-analysis-'+bid,settings.model_dump(),settings_fingerprint(settings.model_dump()))
        return bid,run_id,document

    async def test_entire_folder_route_reaches_report_and_reuses_model_cache(self):
        positive='In 2027 semiconductor industry demand grows 20%.'
        negative='In 2027 semiconductor industry demand will decline 10%.'
        for name,text in [('positive.pdf',positive),('copy.pdf',positive),('negative.pdf',negative)]:
            (self.source/name).write_bytes(folder_tests.synthetic_pdf(text))
        (self.source/'broken.pdf').write_bytes(b'broken')
        provider=FakeProvider()
        with patch('app.research.semantic_api.LocalSemanticProvider',return_value=provider):
            configured=await self.client.post('/api/research/semantic/settings',json={'enabled':True})
            self.assertEqual(configured.status_code,200,configured.text)
            registered=await self.client.post('/api/research/folder-sources',json={'path':str(self.source),'recursive':True})
            sid=registered.json()['source']['id']
            scanned=await self.client.post(f'/api/research/folder-sources/{sid}/scan',json={'idempotency_key':'synthetic-full-route'})
            bid=scanned.json()['batch']['id']
            worker=ResearchWorker(self.repository,self.storage)
            worker.semantic_worker.provider=provider
            worker.start()
            try:
                for _ in range(240):
                    refs=await self.repository.list_semantic_runs(bid)
                    run=await self.repository.get_semantic_run(refs[0]['id'])
                    if run['report_ready']:
                        break
                    await asyncio.sleep(0.05)
            finally:
                await worker.stop()
            self.assertTrue(run['report_ready'])
            self.assertEqual(run['report']['summary']['analyzed_documents'],2)
            self.assertEqual(run['report']['summary']['failed_files'],1)
            self.assertEqual(len(run['report']['industries'][0]['conflicts']),1)
            self.assertIsNone(run['report']['industries'][0]['growth_score'])
            self.assertEqual(len(provider.calls),2)
            rid=run['id']
            original_report=await self.client.get(f'/api/research/semantic-runs/{rid}/report.json')
            html=await self.client.get(f'/api/research/semantic-runs/{rid}/report.html')
            csv=await self.client.get(f'/api/research/semantic-runs/{rid}/report.csv')
            self.assertEqual(html.status_code,200)
            self.assertIn('/pages/1/preview',html.text)
            self.assertEqual(csv.status_code,200)
            self.assertEqual(html.headers['cache-control'],'no-store')
            second=await self.client.post(f'/api/research/folder-batches/{bid}/analyze',json={'idempotency_key':'synthetic-reanalysis'})
            duplicate=await self.client.post(f'/api/research/folder-batches/{bid}/analyze',json={'idempotency_key':'synthetic-reanalysis'})
            self.assertEqual(second.json()['run']['id'],duplicate.json()['run']['id'])
            semantic=SemanticWorker(self.repository,provider)
            while await semantic.process_one():
                pass
            await semantic.finalize_ready()
            self.assertEqual(len(provider.calls),2)
            self.assertEqual((await self.client.get(f'/api/research/semantic-runs/{rid}/report.json')).content,original_report.content)

    async def test_missing_model_waits_without_fabricating_report(self):
        _,rid,_=await self.prepared()
        provider=FakeProvider()
        provider.verify=lambda _config: (_ for _ in ()).throw(SemanticProviderError('local_model_unavailable'))
        semantic=SemanticWorker(self.repository,provider)
        await semantic.process_one()
        await semantic.finalize_ready()
        run=await self.repository.get_semantic_run(rid)
        self.assertEqual(run['status'],'waiting_model')
        self.assertFalse(run['report_ready'])

    async def test_pause_and_restart_reuse_completed_chunks(self):
        text='Synthetic semiconductor demand. '+' '.join(f'segment{i:04d}' for i in range(130))
        config=SemanticSettings(enabled=True,model_digest='synthetic-digest',chunk_chars=500)
        _,rid,_=await self.prepared(text,config)
        entered=asyncio.Event();release=asyncio.Event()
        provider=FakeProvider()
        async def slow(text,_config):
            provider.calls.append(text)
            if len(provider.calls)==1:
                entered.set();await release.wait()
            return {'metadata':[],'companies':[],'numbers':[],'claims':[]}
        provider.analyze_async=slow
        worker=SemanticWorker(self.repository,provider)
        task=asyncio.create_task(worker.process_one())
        await asyncio.wait_for(entered.wait(),3)
        await self.repository.semantic_control(paused=True)
        release.set();await task
        run=await self.repository.get_semantic_run(rid)
        self.assertEqual(run['files'][0]['status'],'waiting')
        self.assertEqual(run['files'][0]['completed_chunks'],1)
        await self.repository.initialize()
        self.assertTrue((await self.repository.semantic_control())['paused'])
        await self.repository.semantic_control(paused=False)
        await worker.process_one();await worker.finalize_ready()
        run=await self.repository.get_semantic_run(rid)
        self.assertTrue(run['report_ready'])
        self.assertEqual(len(provider.calls),run['files'][0]['total_chunks'])
        self.assertEqual(run['files'][0]['result']['cached_chunks'],1)

    async def test_source_review_change_during_analysis_fails_closed(self):
        _,rid,document=await self.prepared()
        provider=FakeProvider()
        async def changed(text,_config):
            evidence=await self.repository.get_evidence(document['id'])
            await self.repository.update_evidence_review(evidence[0]['id'],validation_status='needs_review',corrected_text='changed source')
            return fixture_output(text)
        provider.analyze_async=changed
        worker=SemanticWorker(self.repository,provider)
        await worker.process_one();await worker.finalize_ready()
        run=await self.repository.get_semantic_run(rid)
        self.assertEqual(run['files'][0]['error_code'],'evidence_changed_during_analysis')
        self.assertEqual(run['report']['summary']['analyzed_documents'],0)

    async def test_foreign_origin_cannot_change_model_or_start_analysis(self):
        for endpoint,payload in [('/semantic/settings',{'enabled':True}),('/semantic/control',{'action':'resume'})]:
            result=await self.client.post('/api/research'+endpoint,headers={'origin':'https://evil.example'},json=payload)
            self.assertEqual(result.status_code,403)

    async def test_html_escapes_source_content_and_csv_prevents_formulas(self):
        _,rid,_=await self.prepared()
        worker=SemanticWorker(self.repository,FakeProvider())
        await worker.process_one();await worker.finalize_ready()
        report=(await self.repository.get_semantic_run(rid))['report']
        report['industries'][0]['name']='=HYPERLINK("bad")'
        report['industries'][0]['claims'][0]['statement']='<script>alert(1)</script>'
        self.assertNotIn('<script>',render_report_html(report))
        self.assertIn('&lt;script&gt;',render_report_html(report))
        self.assertIn("'=HYPERLINK",render_report_csv(report))
