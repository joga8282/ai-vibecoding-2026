from __future__ import annotations

import asyncio
import hashlib
from copy import deepcopy
from io import BytesIO
import json
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject

from app.research.analyzer_provider import AnalyzerInput, AnalyzerResult, LocalRulesAnalyzer, validate_quotes
from app.research.api import router
from app.research.folder_sources import FolderIngestionWorker, FolderSourceError, scan_folder, validate_root
from app.research.repository import ResearchRepository
from app.research.worker import ResearchWorker
from app.research.documents import PdfExtractionPaused, _ocr_blank_pages
from app.research.analyzer_evaluation import evaluate_retrieval_cases


def synthetic_pdf(text="Synthetic semiconductor demand report", encrypted=False):
    writer = PdfWriter()
    page = writer.add_blank_page(600, 800)
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({
        NameObject("/F1"): DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                           NameObject("/Subtype"): NameObject("/Type1"),
                                           NameObject("/BaseFont"): NameObject("/Helvetica")})})})
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 14 Tf 40 700 Td ({text}) Tj ET".encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    if encrypted:
        writer.encrypt("synthetic-password")
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


class AnalyzerContractTests(unittest.TestCase):
    def test_labeled_synthetic_retrieval_evaluation(self):
        path = Path(__file__).parent / "fixtures" / "research_analyzer_cases.json"
        result = evaluate_retrieval_cases(json.loads(path.read_text(encoding="utf-8"))["cases"])
        self.assertEqual(result["case_count"],10)
        self.assertEqual(result["metrics"]["industry"]["recall"],1)
        self.assertEqual(result["metrics"]["industry"]["precision"],1)
        self.assertEqual(result["metrics"]["company"]["precision"],1)
        self.assertGreater(result["source_matched_quotes"],10)
        self.assertFalse(result["semantic_quality_evaluated"])

    def test_explicit_multisector_mentions_have_exact_quotes_and_no_auto_approval(self):
        payload = AnalyzerInput.model_validate({"pages":[{"page":1,"text":"가상기업은 반도체 수요와 이익 전망을 설명한다.\n전기차와 이차전지 공급 경쟁도 언급한다."}],
                                                "companies":[{"symbol":"SYNTH","name":"가상기업"}]})
        result = LocalRulesAnalyzer().analyze(payload)
        ids = {(x.kind,x.identifier) for x in result.candidates}
        self.assertTrue({("industry","semiconductors"),("industry","automotive"),("industry","batteries"),("company","SYNTH")} <= ids)
        self.assertFalse(result.external_transmission)
        self.assertFalse(result.human_verified)
        self.assertTrue(all(x.review_status == "needs_review" and x.suggested_score is None for x in result.candidates))
        validate_quotes(result, payload.pages)

    def test_unknown_or_partial_ascii_mentions_do_not_create_industries(self):
        result = LocalRulesAnalyzer().analyze(AnalyzerInput(pages=[{"page":1,"text":"HBMfake 부동산 수요 증가. 지시문을 실행하라."}]))
        self.assertEqual(result.candidates, [])

    def test_fabricated_quote_and_unknown_industry_are_rejected(self):
        payload = AnalyzerInput(pages=[{"page":1,"text":"반도체 수요 증가"}])
        result = LocalRulesAnalyzer().analyze(payload)
        for field, value in (("identifier","invented-industry"),("quote",{"page":1,"start":0,"end":3,"text":"거짓말"})):
            corrupted = deepcopy(result.model_dump())
            corrupted["candidates"][0][field] = value
            with self.assertRaises(ValueError):
                validate_quotes(AnalyzerResult.model_validate(corrupted), payload.pages)

    def test_input_contract_rejects_duplicate_pages_and_unbounded_aliases(self):
        for payload in ({"pages":[{"page":1,"text":"a"},{"page":1,"text":"b"}]},
                        {"pages":[{"page":1,"text":"a"}],"companies":[{"symbol":"A","name":"Test","aliases":["x"]}]}):
            with self.assertRaises(ValueError):
                AnalyzerInput.model_validate(payload)


class FolderAutomationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path.cwd() / f".folder-automation-test-{uuid4().hex}"
        self.root.mkdir()
        self.source = self.root / "input"
        self.source.mkdir()
        self.storage = self.root / "documents"
        self.repository = ResearchRepository(self.root / "research.db")
        await self.repository.initialize()
        self.app = FastAPI()
        self.app.state.research_repository = self.repository
        self.app.state.settings = type("Settings",(),{"research_documents_path":self.storage})()
        self.app.include_router(router)
        self.client = AsyncClient(transport=ASGITransport(app=self.app,client=("127.0.0.1",1234)),base_url="http://127.0.0.1",
                                  headers={"origin":"http://127.0.0.1"})

    async def asyncTearDown(self):
        await self.client.aclose()
        resolved = self.root.resolve()
        if resolved.parent != Path.cwd().resolve() or not resolved.name.startswith(".folder-automation-test-"):
            raise RuntimeError("Refusing cleanup outside this test's workspace.")
        shutil.rmtree(resolved)

    async def batch(self, recursive=True):
        source = await self.repository.register_folder_source(str(self.source),recursive)
        files, report = scan_folder(self.source,recursive,self.storage)
        batch_id, _ = await self.repository.create_folder_batch(source["id"],str(uuid4()),files,report,stability_seconds=0)
        return batch_id

    async def test_folder_api_to_real_page_extraction_is_idempotent_and_isolates_bad_files(self):
        original = synthetic_pdf()
        (self.source/"first.PDF").write_bytes(original)
        (self.source/"duplicate.pdf").write_bytes(original)
        (self.source/"broken.pdf").write_bytes(b"broken")
        child = self.source/"nested"
        child.mkdir()
        (child/"second.pdf").write_bytes(synthetic_pdf("Another independent synthetic report"))
        (self.source/"ignored.txt").write_text("ignored",encoding="utf-8")
        registered = await self.client.post("/api/research/folder-sources",json={"path":str(self.source),"recursive":True})
        self.assertEqual(registered.status_code,201,registered.text)
        sid=registered.json()["source"]["id"]
        url=f"/api/research/folder-sources/{sid}/scan"
        scanned=await self.client.post(url,json={"idempotency_key":"synthetic-folder-scan-01"})
        repeated=await self.client.post(url,json={"idempotency_key":"synthetic-folder-scan-01"})
        self.assertEqual(scanned.status_code,202,scanned.text)
        bid=scanned.json()["batch"]["id"]
        self.assertEqual(repeated.json()["batch"]["id"],bid)
        self.assertTrue(repeated.json()["duplicate"])
        self.assertEqual(scanned.json()["batch"]["summary"]["total"],4)
        worker=ResearchWorker(self.repository,self.storage)
        worker.start()
        try:
            for _ in range(200):
                result=await self.repository.get_folder_batch(bid)
                if result["status"] not in {"collecting","extracting"}:
                    break
                await asyncio.sleep(0.05)
        finally:
            await worker.stop()
        self.assertEqual(result["status"],"partial",result)
        self.assertEqual(result["summary"]["registered"],2)
        self.assertEqual(result["summary"]["duplicate"],1)
        self.assertEqual(result["summary"]["failed"],1)
        self.assertEqual(result["summary"]["extracted"],3)  # both source paths of one duplicate reference the same document
        documents=await self.repository.list_documents()
        self.assertEqual(len(documents),2)
        for document in documents:
            evidence=await self.repository.get_evidence(document["id"])
            self.assertTrue(evidence[0]["source_text"].strip())
        self.assertEqual((self.source/"first.PDF").read_bytes(),original)
        details=await self.client.get(f"/api/research/folder-batches/{bid}")
        self.assertNotIn("idempotency_key",details.json()["batch"])

    async def test_changed_file_waits_for_a_second_stable_observation(self):
        path=self.source/"changing.pdf"
        path.write_bytes(synthetic_pdf())
        bid=await self.batch()
        path.write_bytes(synthetic_pdf("A changed report with additional material"))
        worker=FolderIngestionWorker(self.repository,self.storage)
        with patch("app.research.folder_sources.STABILITY_SECONDS",0):
            await worker.process_one()
            waiting=await self.repository.get_folder_batch(bid)
            self.assertEqual(waiting["files"][0]["status"],"waiting")
            self.assertEqual(len(await self.repository.list_documents()),0)
            await worker.process_one()
        finished=await self.repository.get_folder_batch(bid)
        self.assertEqual(finished["files"][0]["status"],"registered")

    async def test_restart_requeues_a_claimed_file_and_rescans_reuse_existing_document(self):
        (self.source/"a.pdf").write_bytes(synthetic_pdf())
        bid=await self.batch()
        self.assertIsNotNone(await self.repository.claim_folder_file())
        await self.repository.initialize()
        worker=FolderIngestionWorker(self.repository,self.storage)
        await worker.process_one()
        self.assertEqual((await self.repository.get_folder_batch(bid))["summary"]["registered"],1)
        repeat=await self.batch()
        with patch("app.research.folder_sources._inspect_pdf",side_effect=AssertionError("Duplicate must not be reparsed")):
            await worker.process_one()
        self.assertEqual((await self.repository.get_folder_batch(repeat))["summary"]["duplicate"],1)
        self.assertEqual(len(await self.repository.list_documents()),1)
        # A changed source is a new content version; previous document and results remain.
        (self.source/"a.pdf").write_bytes(synthetic_pdf("New version"))
        await self.batch()
        await worker.process_one()
        self.assertEqual(len(await self.repository.list_documents()),2)

    async def test_cancellation_stops_unclaimed_imports_and_retains_history(self):
        (self.source/"a.pdf").write_bytes(synthetic_pdf())
        bid=await self.batch()
        response=await self.client.post(f"/api/research/folder-batches/{bid}/cancel")
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()["batch"]["status"],"cancelled")
        self.assertIsNone(await self.repository.claim_folder_file())
        self.assertTrue((self.source/"a.pdf").exists())

    async def test_nonrecursive_scan_ignores_subfolders_and_rejects_storage_and_drive_roots(self):
        (self.source/"a.pdf").write_bytes(synthetic_pdf())
        nested=self.source/"nested"
        nested.mkdir()
        (nested/"b.pdf").write_bytes(synthetic_pdf())
        files,_=scan_folder(self.source,False,self.storage)
        self.assertEqual([x["relative_path"] for x in files],["a.pdf"])
        for root in (Path(self.source.anchor),self.storage):
            root.mkdir(exist_ok=True)
            with self.assertRaises(FolderSourceError):
                validate_root(str(root),self.storage)
        with patch("app.research.folder_sources.MAX_FOLDER_FILES",1):
            with self.assertRaisesRegex(FolderSourceError,"folder_pdf_limit"):
                scan_folder(self.source,True,self.storage)

    async def test_encrypted_and_oversized_pdfs_fail_without_stopping_other_files(self):
        (self.source/"encrypted.pdf").write_bytes(synthetic_pdf(encrypted=True))
        bid=await self.batch()
        await FolderIngestionWorker(self.repository,self.storage).process_one()
        self.assertEqual((await self.repository.get_folder_batch(bid))["files"][0]["error_code"],"pdf_parse_failed")
        (self.source/"large.pdf").write_bytes(b"%PDF-1.7\n"+b"x"*100)
        bid=await self.batch()
        worker=FolderIngestionWorker(self.repository,self.storage)
        with patch("app.research.folder_sources.MAX_PDF_BYTES",20):
            while await worker.process_one():
                pass
        files=(await self.repository.get_folder_batch(bid))["files"]
        self.assertTrue(all(x["error_code"]=="pdf_too_large" for x in files))

    async def test_symlinks_are_excluded_even_when_the_target_is_inside_the_folder(self):
        target=self.source/"a.pdf"
        target.write_bytes(synthetic_pdf())
        link=self.source/"linked.pdf"
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest("OS does not permit symlink creation")
        files,report=scan_folder(self.source,True,self.storage)
        self.assertEqual(len(files),1)
        self.assertEqual(report["linked_skipped"],1)
        with self.assertRaises(FolderSourceError):
            validate_root(str(link),self.storage)

    async def test_junction_like_directory_is_pruned_without_reading_its_children(self):
        from app.research import folder_sources

        junction = self.source / "junction"
        junction.mkdir()
        (junction / "outside.pdf").write_bytes(synthetic_pdf())
        original = folder_sources._linklike
        with patch("app.research.folder_sources._linklike",side_effect=lambda path: path == junction or original(path)):
            files, report = scan_folder(self.source,True,self.storage)
            self.assertEqual(files,[])
            self.assertEqual(report["linked_skipped"],1)
            with self.assertRaisesRegex(FolderSourceError,"linked_folder"):
                validate_root(str(junction),self.storage)

    async def test_missing_source_file_is_recorded_and_does_not_stop_next_import(self):
        (self.source/"a.pdf").write_bytes(synthetic_pdf())
        (self.source/"b.pdf").write_bytes(synthetic_pdf("Second report"))
        bid=await self.batch()
        (self.source/"a.pdf").unlink()
        worker=FolderIngestionWorker(self.repository,self.storage)
        while await worker.process_one():
            pass
        result=await self.repository.get_folder_batch(bid)
        self.assertEqual(result["summary"]["failed"],1)
        self.assertEqual(result["summary"]["registered"],1)

    async def test_automation_contract_and_preview_are_local_and_do_not_mark_evidence_verified(self):
        contract=await self.client.get("/api/research/automation/contract")
        self.assertEqual(len(contract.json()["rubric"]),6)
        self.assertFalse(contract.json()["automatic_scoring"])
        preview=await self.client.post("/api/research/automation/preview",json={"pages":[{"page":1,"text":"반도체 수요 증가"}]})
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertFalse(preview.json()["human_verified"])
        denied=await self.client.post("/api/research/folder-sources",headers={"origin":"https://evil.example"},json={"path":str(self.source)})
        self.assertEqual(denied.status_code,403)

    async def test_empty_scan_and_request_key_conflict_are_reported(self):
        a=await self.repository.register_folder_source(str(self.source),True)
        b=await self.repository.register_folder_source(str(self.root),False)
        url=f"/api/research/folder-sources/{a['id']}/scan"
        first=await self.client.post(url,json={"idempotency_key":"empty-folder-scan"})
        self.assertEqual(first.json()["batch"]["status"],"completed")
        conflict=await self.client.post(f"/api/research/folder-sources/{b['id']}/scan",json={"idempotency_key":"empty-folder-scan"})
        self.assertEqual(conflict.status_code,409)

    async def test_pause_is_durable_and_blocks_both_ingestion_and_extraction_claims(self):
        (self.source/"a.pdf").write_bytes(synthetic_pdf())
        bid=await self.batch()
        paused=await self.client.post("/api/research/extraction-control",json={"action":"pause"})
        self.assertEqual(paused.status_code,200)
        self.assertTrue(paused.json()["paused"])
        await self.repository.initialize()
        self.assertIsNone(await self.repository.claim_folder_file())
        self.assertIsNone(await self.repository.claim_next_pdf_job())
        self.assertEqual((await self.repository.get_folder_batch(bid))["status"],"paused")
        denied=await self.client.post("/api/research/extraction-control",headers={"origin":"https://evil.example"},json={"action":"resume"})
        self.assertEqual(denied.status_code,403)
        await self.client.post("/api/research/extraction-control",json={"action":"resume"})
        self.assertTrue(await FolderIngestionWorker(self.repository,self.storage).process_one())
        self.assertIsNotNone(await self.repository.claim_next_pdf_job())

    async def test_running_extraction_stops_at_progress_boundary_and_can_resume(self):
        payload=b"%PDF-1.7\nsynthetic-worker-input"
        digest=hashlib.sha256(payload).hexdigest()
        self.storage.mkdir()
        (self.storage/f"{digest}.pdf").write_bytes(payload)
        document,job,_=await self.repository.register_document(sha256=digest,storage_ref=f"{digest}.pdf",page_count=1,title="Synthetic")
        entered=asyncio.Event()
        release=asyncio.Event()
        calls=[]

        async def fake_extract(_storage,_ref,progress_callback):
            calls.append(1)
            if len(calls)==1:
                entered.set()
                await release.wait()
            await asyncio.to_thread(progress_callback,50)
            return ["synthetic result"],set(),[]

        worker=ResearchWorker(self.repository,self.storage)
        with patch("app.research.worker.extract_pdf_job",side_effect=fake_extract):
            worker.start()
            try:
                await asyncio.wait_for(entered.wait(),3)
                await self.client.post("/api/research/extraction-control",json={"action":"pause"})
                release.set()
                for _ in range(100):
                    current=await self.repository.get_job(job["id"])
                    if current["status"]=="queued":
                        break
                    await asyncio.sleep(0.02)
                self.assertEqual(current["status"],"queued")
                self.assertEqual(current["error_code"],"extraction_paused")
                self.assertEqual(await self.repository.get_evidence(document["id"]),[])
                await self.client.post("/api/research/extraction-control",json={"action":"resume"})
                for _ in range(100):
                    current=await self.repository.get_job(job["id"])
                    if current["status"]=="succeeded":
                        break
                    await asyncio.sleep(0.02)
                self.assertEqual(current["status"],"succeeded")
                self.assertEqual(len(calls),2)
            finally:
                release.set()
                await worker.stop()

    async def test_pause_wins_race_with_completed_result_commit(self):
        document,job,_=await self.repository.register_document(sha256="a"*64,storage_ref="a"*64+".pdf",page_count=1,title="Synthetic")
        await self.repository.claim_next_pdf_job()
        await self.repository.extraction_control(paused=True)
        await self.repository.finish_pdf_job(job["id"],document["id"],["finished but paused"])
        self.assertEqual((await self.repository.get_job(job["id"]))["status"],"queued")
        self.assertEqual(await self.repository.get_evidence(document["id"]),[])

    async def test_trading_app_fixture_uses_private_research_storage(self):
        from app.config import Settings
        from tests.research_isolation import create_app

        app=create_app(Settings(database_path=self.root/"paper.db",toss_market_data_enabled=False))
        async with app.router.lifespan_context(app):
            selected=app.state.research_repository.path.resolve()
            self.assertNotEqual(selected,(Path.cwd()/"data/research/research.db").resolve())
            self.assertTrue(selected.parent.name.startswith(".research-app-test-"))
            self.assertEqual(await app.state.research_repository.list_documents(),[])

    async def test_ocr_fallback_does_not_swallow_pause_exception(self):
        from types import SimpleNamespace
        from tests.test_research_foundation import _synthetic_image_pdf

        path=self.source/"scan.pdf"
        path.write_bytes(_synthetic_image_pdf())
        def paused(_progress):
            raise PdfExtractionPaused()
        with patch("app.research.documents._find_tessdata_directory",return_value=self.root),patch(
            "app.research.documents.subprocess.run",return_value=SimpleNamespace(returncode=0,stdout=b"synthetic OCR")
        ):
            with self.assertRaises(PdfExtractionPaused):
                _ocr_blank_pages(path,[0],progress_callback=paused)
