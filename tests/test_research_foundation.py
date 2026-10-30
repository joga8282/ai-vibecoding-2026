from __future__ import annotations

import sqlite3
import asyncio
import hashlib
import sys
import threading
from contextlib import closing
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.config import Settings
from app.research.api import router
from app.research.repository import IdempotencyConflict, ResearchRepository
from app.research.worker import ResearchWorker


def _test_db_path(label: str) -> Path:
    return Path.cwd() / f".research-test-{uuid4().hex}-{label}.db"


def _remove_db_files(path: Path) -> None:
    for suffix in ("", "-journal", "-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)


def _synthetic_image_pdf() -> bytes:
    from PIL import Image, ImageDraw, ImageFont
    import pypdfium2 as pdfium

    image = Image.new("RGB", (900, 300), "white")
    ImageDraw.Draw(image).text(
        (40, 90), "SYNTHETIC PAGE 2026", fill="black",
        font=ImageFont.load_default(size=80),
    )
    jpeg = BytesIO()
    image.save(jpeg, format="JPEG", quality=95)
    jpeg.seek(0)
    document = pdfium.PdfDocument.new()
    page = document.new_page(450, 150)
    pdf_image = pdfium.PdfImage.new(document)
    pdf_image.load_jpeg(jpeg, inline=True)
    pdf_image.set_matrix(pdfium.PdfMatrix(450, 0, 0, 150, 0, 0))
    page.insert_obj(pdf_image)
    page.gen_content()
    output = BytesIO()
    document.save(output)
    document.close()
    image.close()
    jpeg.close()
    return output.getvalue()


class ResearchRepositoryTest(IsolatedAsyncioTestCase):
    async def test_initialize_is_idempotent_and_marks_database(self):
        path = _test_db_path("initialize")
        try:
            repository = ResearchRepository(path)

            await repository.initialize()
            await repository.initialize()

            with closing(sqlite3.connect(path)) as connection:
                application_id = connection.execute("PRAGMA application_id").fetchone()[0]
                tables = {row[0] for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )}
            self.assertEqual(application_id, 0x52535243)
            self.assertTrue({
                "research_jobs", "research_documents", "research_evidence_revisions",
                "research_price_snapshots", "research_analysis_runs",
                "research_industry_claims", "research_industry_assessments",
                "research_company_mappings", "research_universe_snapshots",
                "research_document_metadata_revisions",
                "research_paper_observations", "research_paper_observation_outcomes",
                "research_model_experiments", "research_model_experiment_runs",
                "research_model_reviews", "research_active_models", "research_model_events",
            }.issubset(tables))
            with closing(sqlite3.connect(path)) as connection:
                schema_version = connection.execute(
                    "SELECT value FROM research_schema_meta WHERE key='schema_version'"
                ).fetchone()[0]
            self.assertEqual(schema_version, "13")
        finally:
            _remove_db_files(path)

    async def test_initialize_refuses_unmarked_existing_database(self):
        path = _test_db_path("existing")
        try:
            with closing(sqlite3.connect(path)) as connection:
                with connection:
                    connection.execute("CREATE TABLE user_data(value TEXT)")
                    connection.execute("INSERT INTO user_data VALUES('preserve')")

            with self.assertRaises(RuntimeError):
                await ResearchRepository(path).initialize()

            with closing(sqlite3.connect(path)) as connection:
                rows = connection.execute("SELECT value FROM user_data").fetchall()
            self.assertEqual(rows, [("preserve",)])
        finally:
            _remove_db_files(path)

    async def test_job_idempotency_and_conflicting_reuse(self):
        path = _test_db_path("jobs")
        try:
            repository = ResearchRepository(path)
            await repository.initialize()

            first = await repository.create_job("pdf_extract", "request-1", "doc-1")
            duplicate = await repository.create_job("pdf_extract", "request-1", "doc-1")
            self.assertEqual(first["id"], duplicate["id"])
            with self.assertRaises(IdempotencyConflict):
                await repository.create_job("pdf_extract", "request-1", "doc-2")
        finally:
            _remove_db_files(path)

    async def test_evidence_review_appends_history_without_overwriting_source(self):
        path = _test_db_path("evidence-review")
        try:
            repository = ResearchRepository(path)
            await repository.initialize()
            document, job, _ = await repository.register_document(
                sha256="e" * 64, storage_ref=f"{'e' * 64}.pdf", page_count=1, title="Review"
            )
            await repository.finish_pdf_job(job["id"], document["id"], ["original extract"])
            evidence_id = (await repository.get_evidence(document["id"]))[0]["id"]

            first = await repository.update_evidence_review(
                evidence_id,
                validation_status="verified",
                corrected_text="corrected extract",
                note="matched to source page",
            )
            second = await repository.update_evidence_review(
                evidence_id, validation_status="needs_review", note="recheck footnote"
            )

            self.assertEqual(first["source_text"], "original extract")
            self.assertEqual(first["current_text"], "corrected extract")
            self.assertEqual(second["current_text"], "corrected extract")
            self.assertEqual(second["review_version"], 2)
            history = await repository.get_evidence_history(evidence_id)
            self.assertEqual([item["version"] for item in history], [1, 2])
            self.assertEqual(history[0]["corrected_text"], "corrected extract")
        finally:
            _remove_db_files(path)

    async def test_blank_evidence_cannot_be_verified(self):
        path = _test_db_path("blank-review")
        try:
            repository = ResearchRepository(path)
            await repository.initialize()
            document, job, _ = await repository.register_document(
                sha256="f" * 64, storage_ref=f"{'f' * 64}.pdf", page_count=1, title="Blank"
            )
            await repository.finish_pdf_job(job["id"], document["id"], [""])
            evidence_id = (await repository.get_evidence(document["id"]))[0]["id"]

            with self.assertRaises(ValueError):
                await repository.update_evidence_review(
                    evidence_id, validation_status="verified"
                )
        finally:
            _remove_db_files(path)

    async def test_interrupted_pdf_job_is_requeued_on_initialize(self):
        path = _test_db_path("recovery")
        try:
            repository = ResearchRepository(path)
            await repository.initialize()
            document, job, _ = await repository.register_document(
                sha256="a" * 64, storage_ref=f"{'a' * 64}.pdf", page_count=1, title=None
            )
            claimed = await repository.claim_next_pdf_job()
            self.assertEqual(claimed["id"], job["id"])
            await repository.initialize()
            recovered = await repository.get_job(job["id"])
            self.assertEqual(recovered["status"], "queued")
            self.assertEqual((await repository.get_document(document["id"]))["status"], "queued")
        finally:
            _remove_db_files(path)

    async def test_failed_pdf_job_can_be_retried_idempotently(self):
        path = _test_db_path("retry")
        try:
            repository = ResearchRepository(path)
            await repository.initialize()
            document, job, _ = await repository.register_document(
                sha256="b" * 64, storage_ref=f"{'b' * 64}.pdf", page_count=1, title="Retry"
            )
            await repository.fail_pdf_job(job["id"], document["id"], "pdf_processing_failed")

            first = await repository.retry_failed_pdf_job(job["id"], "retry-key-0001")
            duplicate = await repository.retry_failed_pdf_job(job["id"], "retry-key-0001")

            self.assertEqual(first["status"], "queued")
            self.assertEqual(duplicate["id"], first["id"])
            self.assertEqual((await repository.get_document(document["id"]))["job_id"], first["id"])
            with self.assertRaises(ValueError):
                await repository.retry_failed_pdf_job(job["id"], "retry-key-0002")
        finally:
            _remove_db_files(path)

    async def test_queued_pdf_job_can_be_cancelled_but_running_job_cannot(self):
        path = _test_db_path("cancel")
        try:
            repository = ResearchRepository(path)
            await repository.initialize()
            cancelled_document, queued, _ = await repository.register_document(
                sha256="c" * 64, storage_ref=f"{'c' * 64}.pdf", page_count=1, title="Cancel"
            )
            cancelled = await repository.cancel_queued_pdf_job(queued["id"])
            repeated = await repository.cancel_queued_pdf_job(queued["id"])
            self.assertEqual(cancelled["status"], "cancelled")
            self.assertEqual(repeated["id"], queued["id"])
            self.assertEqual((await repository.get_document(cancelled_document["id"]))["status"], "cancelled")

            _, running, _ = await repository.register_document(
                sha256="d" * 64, storage_ref=f"{'d' * 64}.pdf", page_count=1, title="Running"
            )
            await repository.claim_next_pdf_job()
            with self.assertRaises(ValueError):
                await repository.cancel_queued_pdf_job(running["id"])
        finally:
            _remove_db_files(path)

    async def test_settings_reject_shared_trading_database_path(self):
        shared = _test_db_path("shared")
        with self.assertRaises(RuntimeError):
            Settings(database_path=shared, research_database_path=shared)


class ResearchApiTest(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db_path = _test_db_path("api")
        self.storage_path = Path.cwd() / f".research-test-storage-{uuid4().hex}"
        self.repository = ResearchRepository(self.db_path)
        await self.repository.initialize()
        self.app = FastAPI()
        self.app.state.research_repository = self.repository
        self.app.state.settings = type(
            "TestSettings", (), {"research_documents_path": self.storage_path}
        )()
        self.app.include_router(router)

    async def asyncTearDown(self):
        _remove_db_files(self.db_path)
        if self.storage_path.exists():
            for path in self.storage_path.iterdir():
                path.unlink(missing_ok=True)
            self.storage_path.rmdir()

    async def test_local_status_and_job_status_hide_internal_fields(self):
        job = await self.repository.create_job("pdf_extract", "secret-key", "private-ref")
        transport = ASGITransport(app=self.app, client=("127.0.0.1", 12345))
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            status_response = await client.get("/api/research/status")
            job_response = await client.get(f"/api/research/jobs/{job['id']}")

        self.assertEqual(status_response.status_code, 200)
        self.assertFalse(status_response.json()["external_data_enabled"])
        self.assertEqual(job_response.status_code, 200)
        self.assertEqual(job_response.json()["status"], "queued")
        self.assertNotIn("idempotency_key", job_response.json())
        self.assertNotIn("input_ref", job_response.json())

    async def test_remote_client_is_denied(self):
        transport = ASGITransport(app=self.app, client=("192.0.2.10", 12345))
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            response = await client.get("/api/research/status")
        self.assertEqual(response.status_code, 403)

    async def test_research_routes_reject_rebinding_foreign_origins_and_cross_site_fetches(self):
        cases = (
            ("http://evil.example", {}, "/api/research/status", "GET"),
            ("http://127.0.0.1", {"origin": "https://evil.example"}, "/api/research/status", "GET"),
            ("http://127.0.0.1", {"origin": "http://evil.example"}, "/api/research/evidence/1", "PATCH"),
            ("http://127.0.0.1", {"origin": "http://127.0.0.1", "sec-fetch-site": "cross-site"}, "/api/research/evidence/1", "PATCH"),
        )
        for base_url, headers, path, method in cases:
            with self.subTest(base_url=base_url, headers=headers, path=path):
                transport = ASGITransport(app=self.app, client=("127.0.0.1", 12345))
                async with AsyncClient(transport=transport, base_url=base_url) as client:
                    response = await client.request(method, path, headers=headers, json={"validation_status": "verified"} if method == "PATCH" else None)
                self.assertEqual(response.status_code, 403)

    async def test_original_pdf_page_preview_is_local_hash_checked_and_rasterized(self):
        payload = _synthetic_image_pdf()
        digest = hashlib.sha256(payload).hexdigest()
        storage_ref = f"{digest}.pdf"
        self.storage_path.mkdir(parents=True, exist_ok=True)
        source_path = self.storage_path / storage_ref
        source_path.write_bytes(payload)
        document, _, _ = await self.repository.register_document(
            sha256=digest, storage_ref=storage_ref, page_count=1, title="Synthetic preview"
        )
        transport = ASGITransport(app=self.app, client=("127.0.0.1", 12345))
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            preview = await client.get(
                f"/api/research/documents/{document['id']}/pages/1/preview"
            )
            missing_page = await client.get(
                f"/api/research/documents/{document['id']}/pages/2/preview"
            )
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(preview.headers["content-type"], "image/png")
        self.assertEqual(preview.content[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(preview.headers["cache-control"], "no-store")
        self.assertEqual(missing_page.status_code, 404)

        source_path.write_bytes(payload + b"tampered")
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            tampered = await client.get(
                f"/api/research/documents/{document['id']}/pages/1/preview"
            )
        self.assertEqual(tampered.status_code, 409)

    async def test_price_snapshot_features_and_backtest_are_persisted_and_idempotent(self):
        from datetime import date, timedelta

        start = date(2024, 1, 1)
        bars = []
        for offset in range(35):
            day = start + timedelta(days=offset)
            for symbol, slope in (("000001", 2), ("000002", 1), ("000003", -0.2)):
                close = 100 + slope * offset
                bars.append({
                    "symbol": symbol, "industry_id": "semiconductors", "day": day.isoformat(),
                    "close": close, "available_at": day.isoformat(),
                    "volume": 100_000,
                    "open": close, "high": close + 1, "low": close - 1,
                })
            index_close = 100 + offset * 0.5
            bars.append({
                "symbol": "KOSPI", "industry_id": "market", "day": day.isoformat(),
                "close": index_close, "available_at": day.isoformat(),
                "volume": 100_000, "open": index_close,
                "high": index_close + 1, "low": index_close - 1,
                "is_benchmark": True,
            })
        financials = [{
            "symbol": symbol, "period_end": (start - timedelta(days=1)).isoformat(),
            "available_at": start.isoformat(), "net_income": 100,
            "operating_cash_flow": 120, "debt_to_equity": 0.5,
            "price_to_earnings": 18,
        } for symbol in ("000001", "000002", "000003")]
        transport = ASGITransport(app=self.app, client=("127.0.0.1", 12345))
        headers = {"origin": "http://127.0.0.1"}
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            event_loop_thread = threading.current_thread()
            prepare_threads = []
            from app.research import api as research_api
            prepare_snapshot = research_api._prepare_price_snapshot

            def record_prepare_thread(payload):
                prepare_threads.append(threading.current_thread())
                return prepare_snapshot(payload)

            with patch("app.research.api._prepare_price_snapshot", side_effect=record_prepare_thread):
                uploaded = await client.post("/api/research/datasets/price-snapshots", headers=headers, json={
                    "name": "synthetic-test", "source_label": "synthetic", "rights_confirmed": True,
                    "rights_note": "Synthetic data generated locally for unit testing.", "bars": bars,
                    "financials": financials,
                })
            self.assertEqual(len(prepare_threads), 1)
            self.assertIsNot(prepare_threads[0], event_loop_thread)
            self.assertEqual(uploaded.status_code, 201, uploaded.text)
            dataset = uploaded.json()["dataset"]
            feature = await client.post("/api/research/features/runs", headers=headers, json={
                "dataset_id": dataset["id"], "idempotency_key": "features-run-001",
                "as_of": (start + timedelta(days=30)).isoformat(), "lookback": 10,
            })
            self.assertEqual(feature.status_code, 201, feature.text)
            self.assertEqual(len(feature.json()["items"]), 3)
            backtest_payload = {
                "dataset_id": dataset["id"], "idempotency_key": "backtest-run-001",
                "initial_cash": 100000, "lookback": 10, "hold_days": 5,
            }
            backtest = await client.post("/api/research/backtests", headers=headers, json=backtest_payload)
            repeated = await client.post("/api/research/backtests", headers=headers, json=backtest_payload)
            details = await client.get(f"/api/research/analysis-runs/{backtest.json()['run_id']}")
            gap_backtest_payload = {
                **backtest_payload, "idempotency_key": "gap-backtest-001",
                "strategy": "laggard_gap",
            }
            gap_backtest = await client.post(
                "/api/research/backtests", headers=headers, json=gap_backtest_payload,
            )
            industry_equal_backtest = await client.post(
                "/api/research/backtests", headers=headers, json={
                    **backtest_payload, "idempotency_key": "industry-equal-backtest-001",
                    "strategy": "industry_equal",
                },
            )
            market_backtest = await client.post(
                "/api/research/backtests", headers=headers, json={
                    **backtest_payload, "idempotency_key": "market-backtest-001",
                    "strategy": "market_index",
                },
            )
            quality_backtest = await client.post(
                "/api/research/backtests", headers=headers, json={
                    **backtest_payload, "idempotency_key": "quality-backtest-001",
                    "strategy": "laggard_quality",
                },
            )
            volume_backtest = await client.post(
                "/api/research/backtests", headers=headers, json={
                    **backtest_payload, "idempotency_key": "volume-backtest-001",
                    "strategy": "leader", "execution_model": "volume_limited",
                    "max_volume_participation": 0.1, "sell_tax_rate": 0.002,
                },
            )
            recovery_payload = {
                "dataset_id": dataset["id"], "idempotency_key": "recovery-run-001",
                "lookback": 10, "horizon": 5, "leaders_per_industry": 1,
            }
            recovery = await client.post(
                "/api/research/recovery-labels/runs", headers=headers,
                json=recovery_payload,
            )
            repeated_recovery = await client.post(
                "/api/research/recovery-labels/runs", headers=headers,
                json=recovery_payload,
            )
            recovery_details = await client.get(
                f"/api/research/analysis-runs/{recovery.json()['run_id']}"
            )

        self.assertEqual(backtest.status_code, 201, backtest.text)
        self.assertTrue(repeated.json()["duplicate"])
        self.assertEqual(details.status_code, 200)
        self.assertEqual(details.json()["result"]["trades"], backtest.json()["result"]["trades"])
        self.assertEqual(backtest.json()["result"]["sample_count"], len(backtest.json()["result"]["trades"]))
        self.assertGreater(backtest.json()["result"]["turnover_ratio"], 0)
        self.assertGreater(backtest.json()["result"]["time_in_market_ratio"], 0)
        self.assertIn("not a confidence interval", backtest.json()["result"]["uncertainty_note"])
        self.assertEqual(gap_backtest.status_code, 201, gap_backtest.text)
        self.assertEqual(gap_backtest.json()["kind"], "laggard_gap_backtest_v1")
        self.assertEqual(industry_equal_backtest.status_code, 201, industry_equal_backtest.text)
        self.assertEqual(industry_equal_backtest.json()["kind"], "industry_equal_backtest_v1")
        self.assertEqual(market_backtest.status_code, 201, market_backtest.text)
        self.assertEqual(market_backtest.json()["kind"], "market_index_backtest_v1")
        self.assertTrue(all(trade["symbol"] == "KOSPI" for trade in market_backtest.json()["result"]["trades"]))
        self.assertEqual(quality_backtest.status_code, 201, quality_backtest.text)
        self.assertEqual(quality_backtest.json()["kind"], "laggard_quality_backtest_v1")
        self.assertEqual(quality_backtest.json()["result"]["quality_rejected_candidates"], 0)
        self.assertEqual(volume_backtest.status_code, 201, volume_backtest.text)
        self.assertEqual(volume_backtest.json()["kind"], "leader_volume_limited_backtest_v1")
        self.assertEqual(volume_backtest.json()["result"]["execution_model"], "volume_limited")
        self.assertEqual(volume_backtest.json()["result"]["sample_count"], len(volume_backtest.json()["result"]["trades"]))
        self.assertGreater(volume_backtest.json()["result"]["turnover_ratio"], 0)
        self.assertEqual(recovery.status_code, 201, recovery.text)
        self.assertEqual(recovery.json()["kind"], "laggard_recovery_labels_v1")
        self.assertTrue(recovery.json()["items"])
        self.assertIn("leader_basket_return", recovery.json()["items"][0])
        self.assertIn("industry_excess_return", recovery.json()["items"][0])
        self.assertIn("gap_narrowed", recovery.json()["items"][0])
        self.assertTrue(repeated_recovery.json()["duplicate"])
        self.assertEqual(recovery_details.status_code, 200)

    async def test_price_snapshot_rejects_unconfirmed_rights_and_accepts_late_data_metadata(self):
        from datetime import date

        day = date(2024, 1, 1).isoformat()
        row = {"symbol": "000001", "industry_id": "sector", "day": day, "close": 100, "available_at": day}
        transport = ASGITransport(app=self.app, client=("127.0.0.1", 12345))
        headers = {"origin": "http://127.0.0.1"}
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            no_rights = await client.post("/api/research/datasets/price-snapshots", headers=headers, json={
                "name": "bad", "source_label": "local", "rights_confirmed": False,
                "rights_note": "No rights confirmation.", "bars": [row, {**row, "symbol": "000002"}, {**row, "symbol": "000003"}],
            })
            late = await client.post("/api/research/datasets/price-snapshots", headers=headers, json={
                "name": "bad", "source_label": "local", "rights_confirmed": True,
                "rights_note": "Synthetic test input with clear use rights.",
                "bars": [row, {**row, "symbol": "000002"}, {**row, "symbol": "000003", "available_at": "2024-01-02"}],
            })
        self.assertEqual(no_rights.status_code, 422)
        self.assertEqual(late.status_code, 201, late.text)

    async def test_price_snapshot_rejects_unmatched_financial_symbols(self):
        from datetime import date

        day = date(2024, 1, 1).isoformat()
        bar = {"symbol": "000001", "industry_id": "sector", "day": day, "close": 100, "available_at": day}
        financial = {
            "symbol": "000002", "period_end": day, "available_at": day,
            "net_income": 1, "operating_cash_flow": 1,
            "debt_to_equity": 0.5, "price_to_earnings": 10,
        }
        transport = ASGITransport(app=self.app, client=("127.0.0.1", 12345))
        headers = {"origin": "http://127.0.0.1"}
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            response = await client.post("/api/research/datasets/price-snapshots", headers=headers, json={
                "name": "unmatched-financial-synthetic", "source_label": "synthetic",
                "rights_confirmed": True, "rights_note": "Synthetic local test data.",
                "bars": [bar, {**bar, "symbol": "000003"}, {**bar, "symbol": "000004"}],
                "financials": [financial],
            })
        self.assertEqual(response.status_code, 422, response.text)
        self.assertIn("must match a symbol", response.text)

    async def test_price_snapshot_persists_explicit_delisting_settlement(self):
        from datetime import date, timedelta
        import json

        start = date(2024, 1, 1)
        bars = []
        for offset in range(2):
            day = start + timedelta(days=offset)
            for symbol_index in range(3):
                symbol = f"{symbol_index + 1:06d}"
                if symbol == "000001" and offset > 0:
                    continue
                bars.append({
                    "symbol": symbol, "industry_id": "sector", "day": day.isoformat(),
                    "close": 50 if symbol == "000001" else 100,
                    "available_at": day.isoformat(),
                    "delisted": symbol == "000001" and offset == 0,
                })
        transport = ASGITransport(app=self.app, client=("127.0.0.1", 12345))
        headers = {"origin": "http://127.0.0.1"}
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            response = await client.post("/api/research/datasets/price-snapshots", headers=headers, json={
                "name": "synthetic-delist", "source_label": "synthetic",
                "rights_confirmed": True,
                "rights_note": "Synthetic data generated locally for unit testing.",
                "bars": bars,
            })
        self.assertEqual(response.status_code, 201, response.text)
        stored = await self.repository.get_price_snapshot(
            response.json()["dataset"]["id"], include_payload=True,
        )
        payload = json.loads(stored["payload_json"])
        delisted_row = next(row for row in payload["bars"] if row["symbol"] == "000001")
        self.assertTrue(delisted_row["delisted"])

    async def test_verified_document_claims_create_persisted_point_in_time_assessment(self):
        document, job, _ = await self.repository.register_document(
            sha256="a" * 64, storage_ref=f"{'a' * 64}.pdf", page_count=1, title="Claim source"
        )
        await self.repository.finish_pdf_job(job["id"], document["id"], ["reviewed source"])
        evidence_id = (await self.repository.get_evidence(document["id"]))[0]["id"]
        await self.repository.update_evidence_review(evidence_id, validation_status="verified")
        transport = ASGITransport(app=self.app, client=("127.0.0.1", 12345))
        headers = {"origin": "http://127.0.0.1"}
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            metadata = await client.patch(
                f"/api/research/documents/{document['id']}/metadata", headers=headers, json={
                    "publisher": "Local test publisher", "published_at": "2024-01-01T09:00:00+09:00",
                    "available_at": "2024-01-01T09:00:00+09:00",
                },
            )
            self.assertEqual(metadata.status_code, 200, metadata.text)
            claim = await client.post("/api/research/industry/claims", headers=headers, json={
                "industry_id": "industry-test", "evidence_id": evidence_id,
                "source_group": "report-2024", "dimension": "long_term_demand", "score": 2,
            })
            self.assertEqual(claim.status_code, 201, claim.text)
            assessment = await client.post("/api/research/industry/industry-test/assessments", headers=headers, json={
                "as_of": "2024-02-01T00:00:00+09:00",
            })
            repeat = await client.post("/api/research/industry/industry-test/assessments", headers=headers, json={
                "as_of": "2024-02-01T00:00:00+09:00",
            })
            claims = await client.get("/api/research/industry/industry-test/claims")
        self.assertEqual(assessment.status_code, 201, assessment.text)
        self.assertTrue(repeat.json()["duplicate"])
        self.assertEqual(assessment.json()["assessment"]["dimension_scores"]["long_term_demand"], 2.0)
        self.assertIsNone(assessment.json()["assessment"]["growth_score"])
        self.assertEqual(len(claims.json()["items"]), 1)

        history = await self.repository.get_document_metadata_history(document["id"])
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["publisher"], "Local test publisher")

    async def test_industry_claim_rejects_unreviewed_evidence_and_naive_dates(self):
        document, job, _ = await self.repository.register_document(
            sha256="b" * 64, storage_ref=f"{'b' * 64}.pdf", page_count=1, title="Unreviewed"
        )
        await self.repository.finish_pdf_job(job["id"], document["id"], ["unreviewed"])
        evidence_id = (await self.repository.get_evidence(document["id"]))[0]["id"]
        transport = ASGITransport(app=self.app, client=("127.0.0.1", 12345))
        headers = {"origin": "http://127.0.0.1"}
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            naive = await client.patch(
                f"/api/research/documents/{document['id']}/metadata", headers=headers, json={
                    "publisher": "Test", "published_at": "2024-01-01T09:00:00",
                    "available_at": "2024-01-01T09:00:00",
                },
            )
            claim = await client.post("/api/research/industry/claims", headers=headers, json={
                "industry_id": "industry-test", "evidence_id": evidence_id,
                "source_group": "report", "dimension": "long_term_demand", "score": 1,
            })
        self.assertEqual(naive.status_code, 422)
        self.assertEqual(claim.status_code, 422)

    async def test_verified_mapping_and_universe_snapshot_are_persisted_point_in_time(self):
        document, job, _ = await self.repository.register_document(
            sha256="c" * 64, storage_ref=f"{'c' * 64}.pdf", page_count=1, title="Mapping evidence"
        )
        await self.repository.finish_pdf_job(job["id"], document["id"], ["company exposure evidence"])
        evidence_id = (await self.repository.get_evidence(document["id"]))[0]["id"]
        await self.repository.update_evidence_review(evidence_id, validation_status="verified")
        await self.repository.update_document_metadata(
            document["id"], publisher="Test issuer", published_at="2024-01-01T00:00:00+00:00",
            available_at="2024-01-01T00:00:00+00:00",
        )
        transport = ASGITransport(app=self.app, client=("127.0.0.1", 12345))
        headers = {"origin": "http://127.0.0.1"}
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            mapping = await client.post("/api/research/company-mappings", headers=headers, json={
                "symbol": "000001", "industry_id": "industry-test", "reviewed_status": "verified",
                "evidence_ids": [evidence_id], "as_of": "2024-02-01T00:00:00+00:00",
                "disclosed_exposure_ratio": 0.4, "exposure_evidence_id": evidence_id,
            })
            self.assertEqual(mapping.status_code, 201, mapping.text)
            mapping_id = mapping.json()["mapping_id"]
            universe = await client.post("/api/research/universes/snapshots", headers=headers, json={
                "as_of": "2024-02-02T00:00:00+00:00", "candidates": [{
                    "mapping_id": mapping_id, "investable": True, "liquidity_pass": True,
                    "listing_history_pass": True, "not_suspended": True, "financials_pass": True,
                    "data_available_at": "2024-02-01T00:00:00+00:00",
                }],
            })
            self.assertEqual(universe.status_code, 201, universe.text)
            detail = await client.get(f"/api/research/universes/snapshots/{universe.json()['snapshot_id']}")
        self.assertEqual(universe.json()["snapshot"]["eligible_symbols"], ["000001"])
        self.assertEqual(detail.status_code, 200)

    async def test_future_or_unreviewed_mapping_evidence_is_not_eligible(self):
        document, job, _ = await self.repository.register_document(
            sha256="d" * 64, storage_ref=f"{'d' * 64}.pdf", page_count=1, title="Future mapping evidence"
        )
        await self.repository.finish_pdf_job(job["id"], document["id"], ["evidence"])
        evidence_id = (await self.repository.get_evidence(document["id"]))[0]["id"]
        await self.repository.update_document_metadata(
            document["id"], publisher="Test issuer", published_at="2024-04-01T00:00:00+00:00",
            available_at="2024-04-01T00:00:00+00:00",
        )
        await self.repository.update_evidence_review(evidence_id, validation_status="verified")
        transport = ASGITransport(app=self.app, client=("127.0.0.1", 12345))
        headers = {"origin": "http://127.0.0.1"}
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            mapping = await client.post("/api/research/company-mappings", headers=headers, json={
                "symbol": "000002", "industry_id": "industry-test", "reviewed_status": "verified",
                "evidence_ids": [evidence_id], "as_of": "2024-02-01T00:00:00+00:00",
            })
        self.assertEqual(mapping.status_code, 201, mapping.text)
        self.assertFalse(mapping.json()["decision"]["eligible"])
        self.assertIn("no_verified_point_in_time_evidence", mapping.json()["decision"]["reason_codes"])

    async def test_candidate_training_is_persisted_but_not_activated(self):
        import math
        from datetime import date, timedelta
        from tests.test_research_model_candidate import rotating_recovery_bars

        start = date(2020, 1, 1)
        bars = []
        for offset in range(500):
            day = start + timedelta(days=offset)
            for index in range(8):
                phase = 2 * math.pi * (offset + index * 62) / 100
                close = 100 * math.exp(0.0005 * offset + 0.12 * math.sin(phase))
                bars.append({
                    "symbol": f"{index + 1:06d}", "industry_id": "synthetic-industry",
                    "day": day.isoformat(), "available_at": day.isoformat(), "close": close,
                })
        transport = ASGITransport(app=self.app, client=("127.0.0.1", 12345))
        headers = {"origin": "http://127.0.0.1"}
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            snapshot = await client.post("/api/research/datasets/price-snapshots", headers=headers, json={
                "name": "synthetic-model-data", "source_label": "synthetic",
                "rights_confirmed": True, "rights_note": "Generated in memory for API test only.",
                "bars": bars,
            })
            self.assertEqual(snapshot.status_code, 201, snapshot.text[:500])
            await self.repository.save_industry_assessment(
                industry_id="synthetic-industry", as_of="2019-12-31T00:00:00+00:00",
                rubric_version="synthetic-rubric-v1", input_sha256="a" * 64,
                result_json='{"growth_score":0.75,"coverage":6,"independent_source_count":3}',
            )
            trained = await client.post("/api/research/training-runs", headers=headers, json={
                "dataset_id": snapshot.json()["dataset"]["id"],
                "idempotency_key": "synthetic-training-001", "lookback": 20, "horizon": 60,
            })
            unregistered_review = await client.post(
                "/api/research/models/" + trained.json()["run_id"] + "/review",
                headers=headers,
                json={"reviewer":"Reviewer","note":"No pre-registered plan was provided."},
            )
            pdf_trained = await client.post("/api/research/training-runs", headers=headers, json={
                "dataset_id": snapshot.json()["dataset"]["id"],
                "idempotency_key": "synthetic-training-pdf-001", "lookback": 20, "horizon": 60,
                "include_pdf_features": True,
            })
            recovery_bars = [
                {"symbol": bar.symbol, "industry_id": bar.industry_id, "day": bar.day.isoformat(),
                 "available_at": bar.available_at.isoformat(), "close": bar.close}
                for bar in rotating_recovery_bars()
            ]
            recovery_snapshot = await client.post("/api/research/datasets/price-snapshots", headers=headers, json={
                "name": "synthetic-recovery-model-data", "source_label": "synthetic",
                "rights_confirmed": True, "rights_note": "Generated in memory for API test only.",
                "bars": recovery_bars,
            })
            self.assertEqual(recovery_snapshot.status_code, 201, recovery_snapshot.text[:500])
            recovery = await client.post("/api/research/training-runs", headers=headers, json={
                "dataset_id": recovery_snapshot.json()["dataset"]["id"],
                "idempotency_key": "synthetic-recovery-training-001", "lookback": 20,
                "horizon": 5, "task": "laggard_recovery",
            })
            run = await client.get(f"/api/research/analysis-runs/{trained.json()['run_id']}")
            status = await client.get("/api/research/status")
        self.assertEqual(trained.status_code, 201, trained.text)
        self.assertEqual(unregistered_review.status_code, 422)
        self.assertEqual(pdf_trained.status_code, 201, pdf_trained.text)
        self.assertTrue(pdf_trained.json()["candidate"]["artifact"]["pdf_features_included"])
        self.assertEqual(recovery.status_code, 201, recovery.text)
        self.assertEqual(recovery.json()["candidate"]["status"], "candidate_only")
        self.assertEqual(recovery.json()["candidate"]["model_version"], "logistic-laggard-recovery-candidate-v1")
        self.assertEqual(trained.json()["candidate"]["status"], "candidate_only")
        self.assertFalse(status.json()["approved_model_inference_enabled"])
        self.assertTrue(status.json()["research_model_scoring_enabled"])
        self.assertFalse(status.json()["research_model_output_calibrated"])
        self.assertFalse(status.json()["research_model_trading_connection_enabled"])
        self.assertEqual(run.status_code, 200)
        self.assertEqual(run.json()["result"]["artifact"]["status"], "candidate_only")

    async def test_preregistered_models_pass_review_activation_scoring_and_restore(self):
        from datetime import date, timedelta
        from tests.test_research_model_candidate import rotating_leader_bars

        base = rotating_leader_bars()
        snapshots = []
        start_days = (date(2020, 1, 1), date(2022, 1, 1))
        headers = {"origin": "http://127.0.0.1"}
        transport = ASGITransport(app=self.app, client=("127.0.0.1", 12345))
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            for index, new_start in enumerate(start_days):
                shift = new_start - date(2020, 1, 1)
                rows = [{
                    "symbol": bar.symbol, "industry_id": bar.industry_id,
                    "day": (bar.day + shift).isoformat(),
                    "available_at": (bar.available_at + shift).isoformat(),
                    "close": bar.close,
                } for bar in base]
                created = await client.post("/api/research/datasets/price-snapshots", headers=headers, json={
                    "name": "untouched-period-" + str(index), "source_label": "synthetic",
                    "rights_confirmed": True, "rights_note": "Synthetic API workflow test only.",
                    "bars": rows,
                })
                self.assertEqual(created.status_code, 201, created.text)
                dataset_id = created.json()["dataset"]["id"]
                snapshots.append(dataset_id)
                as_of = new_start - timedelta(days=1)
                await self.repository.save_industry_assessment(
                    industry_id="industry-x", as_of=as_of.isoformat() + "T00:00:00+00:00",
                    rubric_version="test-rubric", input_sha256=str(index + 1) * 64,
                    result_json='{"growth_score":0.5,"coverage":6,"independent_source_count":2}',
                )
            plan_response = await client.post("/api/research/model-experiments", headers=headers, json={
                "name": "synthetic-two-period-preregistered", "task": "leader",
                "dataset_ids": snapshots, "variants": ["baseline", "pdf_industry"],
                "lookback": 20, "horizon": 60, "minimum_test_samples": 10,
                "minimum_test_accuracy": 0, "minimum_test_top_k_precision": 0,
                "minimum_pdf_top_k_precision_lift": 0,
            })
            self.assertEqual(plan_response.status_code, 201, plan_response.text)
            experiment_id = plan_response.json()["experiment"]["id"]
            posthoc = await client.post("/api/research/training-runs", headers=headers, json={
                "dataset_id": snapshots[0], "idempotency_key": "posthoc-after-preregistration",
                "lookback": 20, "horizon": 60, "task": "leader",
            })
            re_gated = await client.post("/api/research/model-experiments", headers=headers, json={
                "name": "attempt-to-relax-after-registration", "task": "leader",
                "dataset_ids": snapshots, "variants": ["baseline"],
                "lookback": 20, "horizon": 60, "minimum_test_accuracy": 0,
            })
            paper_observation = await client.post("/api/research/paper-observations", headers=headers, json={
                "dataset_id": snapshots[0], "as_of": "2020-01-10", "lookback": 5,
            })
            self.assertEqual(posthoc.status_code, 409)
            self.assertEqual(re_gated.status_code, 409)
            self.assertEqual(paper_observation.status_code, 409)
            run_ids = {}
            for dataset_id in snapshots:
                for variant in ("baseline", "pdf_industry"):
                    trained = await client.post("/api/research/training-runs", headers=headers, json={
                        "dataset_id": dataset_id,
                        "idempotency_key": "preregistered-" + dataset_id[:8] + "-" + variant,
                        "lookback": 20, "horizon": 60, "task": "leader",
                        "include_pdf_features": variant == "pdf_industry",
                        "experiment_id": experiment_id,
                    })
                    self.assertEqual(trained.status_code, 201, trained.text)
                    run_ids[(dataset_id, variant)] = trained.json()["run_id"]
            experiment = await client.get("/api/research/model-experiments/" + experiment_id)
            baseline_first = run_ids[(snapshots[0], "baseline")]
            baseline_second = run_ids[(snapshots[1], "baseline")]
            before_review = await client.post(
                "/api/research/models/" + baseline_first + "/activate", headers=headers,
                json={"actor": "reviewer", "note": "Test activation before review"},
            )
            before_score = await client.post(
                "/api/research/models/" + baseline_first + "/score", headers=headers,
                json={"features": {"lookback_return": 0.1}},
            )
            reviewed = await client.post("/api/research/models/" + baseline_first + "/review", headers=headers, json={
                "reviewer": "Research reviewer", "note": "Reviewed two disjoint synthetic holdout periods.",
            })
            activation = await client.post("/api/research/models/" + baseline_first + "/activate", headers=headers, json={
                "actor": "Research reviewer", "note": "Select reviewed local research candidate.",
            })
            prediction_start = date(2024, 1, 1)
            prediction_shift = prediction_start - date(2020, 1, 1)
            prediction_rows = [{
                "symbol": bar.symbol, "industry_id": bar.industry_id,
                "day": (bar.day + prediction_shift).isoformat(),
                "available_at": (bar.available_at + prediction_shift).isoformat(),
                "close": bar.close,
            } for bar in base]
            prediction_snapshot = await client.post("/api/research/datasets/price-snapshots", headers=headers, json={
                "name": "fresh-synthetic-prediction-period", "source_label": "synthetic",
                "rights_confirmed": True, "rights_note": "Synthetic local prediction workflow only.",
                "bars": prediction_rows,
            })
            prediction_day = max(date.fromisoformat(item["day"]) for item in prediction_rows)
            prediction_payload = {
                "dataset_id": prediction_snapshot.json()["dataset"]["id"],
                "idempotency_key": "synthetic-point-in-time-prediction",
                "symbol": base[0].symbol, "as_of": prediction_day.isoformat(),
            }
            prediction = await client.post(
                "/api/research/models/" + baseline_first + "/predict",
                headers=headers, json=prediction_payload,
            )
            repeated_prediction = await client.post(
                "/api/research/models/" + baseline_first + "/predict",
                headers=headers, json=prediction_payload,
            )
            paper_payload = {
                "dataset_id": prediction_snapshot.json()["dataset"]["id"],
                "as_of": prediction_day.isoformat(), "lookback": 20, "top_k": 2,
                "model_run_id": baseline_first, "initial_budget": 2_000_000,
                "allocation_ratio": 0.75,
            }
            paper_prediction = await client.post(
                "/api/research/paper-observations", headers=headers, json=paper_payload,
            )
            repeated_paper_prediction = await client.post(
                "/api/research/paper-observations", headers=headers, json=paper_payload,
            )
            model = await client.get("/api/research/models/" + baseline_first)
            score = await client.post("/api/research/models/" + baseline_first + "/score", headers=headers, json={
                "features": {"lookback_return": 0.1, "volatility": 0.02, "relative_return": 0.03, "industry_gap": -0.03},
            })
            invalid_features = await client.post("/api/research/models/" + baseline_first + "/score", headers=headers, json={
                "features": {"lookback_return": 0.1, "volatility": 0.02, "relative_return": 0.03, "unexpected": -0.03},
            })
            pdf_run = run_ids[(snapshots[0], "pdf_industry")]
            await self.repository.save_industry_assessment(
                industry_id="industry-x", as_of="2024-06-01T00:00:00+00:00",
                rubric_version="prediction-test-rubric", input_sha256="a" * 64,
                result_json='{"growth_score":0.7,"coverage":6,"independent_source_count":3}',
            )
            pdf_review = await client.post("/api/research/models/" + pdf_run + "/review", headers=headers, json={
                "reviewer": "Research reviewer", "note": "Reviewed PDF candidate features against the locked plan.",
            })
            pdf_activation = await client.post("/api/research/models/" + pdf_run + "/activate", headers=headers, json={
                "actor": "Research reviewer", "note": "Select reviewed PDF feature model for isolated test scoring.",
            })
            pdf_paper_payload = {
                **paper_payload, "model_run_id": pdf_run,
                "initial_budget": 3_000_000, "allocation_ratio": 0.5,
            }
            pdf_paper_observation = await client.post(
                "/api/research/paper-observations", headers=headers, json=pdf_paper_payload,
            )
            pdf_prediction = await client.post(
                "/api/research/models/" + pdf_run + "/predict", headers=headers,
                json={**prediction_payload, "idempotency_key": "synthetic-pdf-feature-prediction"},
            )
            from datetime import timedelta
            await self.repository.save_industry_assessment(
                industry_id="industry-x", as_of=(prediction_day + timedelta(days=1)).isoformat() + "T00:00:00+00:00",
                rubric_version="future-prediction-test-rubric", input_sha256="b" * 64,
                result_json='{"growth_score":-0.5,"coverage":6,"independent_source_count":4}',
            )
            pdf_prediction_after_future_evidence = await client.post(
                "/api/research/models/" + pdf_run + "/predict", headers=headers,
                json={**prediction_payload, "idempotency_key": "synthetic-pdf-feature-prediction"},
            )
            restored_baseline = await client.post(
                "/api/research/models/" + baseline_first + "/restore", headers=headers,
                json={"actor": "Research reviewer", "note": "Return to baseline after PDF prediction workflow test."},
            )
            second_review = await client.post("/api/research/models/" + baseline_second + "/review", headers=headers, json={
                "reviewer": "Research reviewer", "note": "Reviewed the other disjoint synthetic holdout period.",
            })
            second_activation = await client.post("/api/research/models/" + baseline_second + "/activate", headers=headers, json={
                "actor": "Research reviewer", "note": "Switch to the reviewed second period candidate.",
            })
            inactive_paper_observation = await client.post(
                "/api/research/paper-observations", headers=headers,
                json={**paper_payload, "model_run_id": baseline_first},
            )
            restore = await client.post("/api/research/models/" + baseline_first + "/restore", headers=headers, json={
                "actor": "Research reviewer", "note": "Restore the previously active research version.",
            })
        self.assertEqual(experiment.status_code, 200)
        self.assertEqual(experiment.json()["experiment"]["status"], "passed")
        self.assertEqual(before_review.status_code, 409)
        self.assertEqual(before_score.status_code, 409)
        self.assertEqual(reviewed.status_code, 200, reviewed.text)
        self.assertEqual(activation.status_code, 200, activation.text)
        self.assertFalse(activation.json()["trading_connected"])
        self.assertEqual(prediction_snapshot.status_code, 201, prediction_snapshot.text)
        self.assertEqual(prediction.status_code, 200, prediction.text)
        self.assertEqual(prediction.json()["status"], "research_only_uncalibrated_score")
        self.assertEqual(prediction.json()["symbol"], base[0].symbol)
        self.assertIn("industry_gap", prediction.json()["features"])
        self.assertFalse(prediction.json()["recommendation_connected"])
        self.assertEqual(repeated_prediction.status_code, 200, repeated_prediction.text)
        self.assertTrue(repeated_prediction.json()["duplicate"])
        self.assertEqual(paper_prediction.status_code, 201, paper_prediction.text)
        paper_result = paper_prediction.json()["observation"]
        self.assertEqual(paper_result["model_run_id"], baseline_first)
        self.assertTrue(paper_result["model_version"])
        self.assertEqual(len(paper_result["selected"]), 2)
        self.assertTrue(all("uncalibrated_score" in item for item in paper_result["selected"]))
        self.assertEqual(paper_result["budget_assumptions"]["allocated_budget"], 1_500_000)
        self.assertEqual(paper_result["budget_assumptions"]["budget_per_selected_symbol"], 750_000)
        self.assertFalse(paper_result["budget_assumptions"]["orders_placed"])
        self.assertEqual(repeated_paper_prediction.status_code, 201, repeated_paper_prediction.text)
        self.assertTrue(repeated_paper_prediction.json()["duplicate"])
        self.assertEqual(pdf_review.status_code, 200, pdf_review.text)
        self.assertEqual(pdf_activation.status_code, 200, pdf_activation.text)
        self.assertEqual(pdf_paper_observation.status_code, 201, pdf_paper_observation.text)
        self.assertTrue(pdf_paper_observation.json()["observation"]["industry_assessments_sha256"])
        self.assertTrue(all(
            "industry_outlook_score" in item["features"]
            for item in pdf_paper_observation.json()["observation"]["selected"]
        ))
        self.assertEqual(pdf_prediction.status_code, 200, pdf_prediction.text)
        self.assertIn("industry_outlook_score", pdf_prediction.json()["features"])
        self.assertTrue(pdf_prediction.json()["industry_assessments_sha256"])
        self.assertEqual(pdf_prediction_after_future_evidence.status_code, 200, pdf_prediction_after_future_evidence.text)
        self.assertTrue(pdf_prediction_after_future_evidence.json()["duplicate"])
        self.assertEqual(restored_baseline.status_code, 200, restored_baseline.text)
        self.assertEqual(model.status_code, 200)
        self.assertEqual(score.status_code, 200, score.text)
        self.assertIn("uncalibrated_score", score.json())
        self.assertEqual(invalid_features.status_code, 422)
        self.assertEqual(second_review.status_code, 200, second_review.text)
        self.assertEqual(second_activation.json()["previous_run_id"], baseline_first)
        self.assertEqual(inactive_paper_observation.status_code, 409)
        self.assertEqual(restore.json()["previous_run_id"], baseline_second)

    async def test_paper_observation_freezes_selection_and_saves_mature_outcomes(self):
        from datetime import date, timedelta

        start = date(2024, 1, 1)
        bars = []
        for offset in range(35):
            day = start + timedelta(days=offset)
            for index, slope in enumerate((2, 1, -0.2)):
                bars.append({
                    "symbol": f"{index + 1:06d}", "industry_id": "synthetic-sector",
                    "day": day.isoformat(), "available_at": day.isoformat(),
                    "close": 100 + slope * offset,
                })
        transport = ASGITransport(app=self.app, client=("127.0.0.1", 12345))
        headers = {"origin": "http://127.0.0.1"}
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            snapshot = await client.post("/api/research/datasets/price-snapshots", headers=headers, json={
                "name": "paper-observation-synthetic", "source_label": "synthetic",
                "rights_confirmed": True, "rights_note": "Synthetic local observations only.", "bars": bars,
            })
            observation_payload = {
                "dataset_id": snapshot.json()["dataset"]["id"],
                "as_of": (start + timedelta(days=20)).isoformat(), "lookback": 5, "top_k": 1,
            }
            observed = await client.post("/api/research/paper-observations", headers=headers, json=observation_payload)
            repeated = await client.post("/api/research/paper-observations", headers=headers, json=observation_payload)
            observation_id = observed.json()["observation_id"]
            outcome_payload = {"horizon": 5}
            outcome = await client.post(
                f"/api/research/paper-observations/{observation_id}/outcomes", headers=headers, json=outcome_payload
            )
            repeat_outcome = await client.post(
                f"/api/research/paper-observations/{observation_id}/outcomes", headers=headers, json=outcome_payload
            )
            details = await client.get(f"/api/research/paper-observations/{observation_id}")
        self.assertEqual(snapshot.status_code, 201, snapshot.text)
        self.assertEqual(observed.status_code, 201, observed.text)
        self.assertTrue(repeated.json()["duplicate"])
        self.assertIn("No order", observed.json()["observation"]["notice"])
        self.assertEqual(outcome.status_code, 201, outcome.text)
        self.assertTrue(repeat_outcome.json()["duplicate"])
        self.assertEqual(details.status_code, 200)
        self.assertEqual(len(details.json()["outcomes"]), 1)

    async def test_evidence_review_api_saves_version_and_returns_history(self):
        document, job, _ = await self.repository.register_document(
            sha256="1" * 64, storage_ref=f"{'1' * 64}.pdf", page_count=1, title="Review API"
        )
        await self.repository.finish_pdf_job(job["id"], document["id"], ["source text"])
        evidence_id = (await self.repository.get_evidence(document["id"]))[0]["id"]
        transport = ASGITransport(app=self.app, client=("127.0.0.1", 12345))
        headers = {"origin": "http://127.0.0.1"}
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            reviewed = await client.patch(
                f"/api/research/evidence/{evidence_id}",
                json={
                    "validation_status": "verified",
                    "corrected_text": "corrected source text",
                    "note": "checked against page",
                },
                headers=headers,
            )
            history = await client.get(
                f"/api/research/evidence/{evidence_id}/history"
            )

        self.assertEqual(reviewed.status_code, 200)
        self.assertEqual(reviewed.json()["item"]["source_text"], "source text")
        self.assertEqual(reviewed.json()["item"]["review_status"], "verified")
        self.assertEqual(history.status_code, 200)
        self.assertEqual(history.json()["items"][0]["corrected_text"], "corrected source text")

    async def test_evidence_review_requires_origin_and_rejection_reason(self):
        document, job, _ = await self.repository.register_document(
            sha256="2" * 64, storage_ref=f"{'2' * 64}.pdf", page_count=1, title="Guard"
        )
        await self.repository.finish_pdf_job(job["id"], document["id"], ["page text"])
        evidence_id = (await self.repository.get_evidence(document["id"]))[0]["id"]
        transport = ASGITransport(app=self.app, client=("127.0.0.1", 12345))
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            no_origin = await client.patch(
                f"/api/research/evidence/{evidence_id}",
                json={"validation_status": "verified"},
            )
            no_reason = await client.patch(
                f"/api/research/evidence/{evidence_id}",
                json={"validation_status": "rejected"},
                headers={"origin": "http://127.0.0.1"},
            )

        self.assertEqual(no_origin.status_code, 403)
        self.assertEqual(no_reason.status_code, 422)

    async def test_pdf_registration_deduplicates_and_extracts_page_evidence(self):
        payload = b"%PDF-1.7\nsynthetic pdf fixture"
        headers = {
            "content-type": "application/pdf",
            "origin": "http://127.0.0.1",
        }
        transport = ASGITransport(app=self.app, client=("127.0.0.1", 12345))
        with patch("app.research.documents._inspect_pdf", return_value=(2, "Industry report")):
            async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
                first = await client.post("/api/research/documents", content=payload, headers=headers)
                duplicate = await client.post("/api/research/documents", content=payload, headers=headers)

        self.assertEqual(first.status_code, 202)
        self.assertFalse(first.json()["duplicate"])
        self.assertTrue(duplicate.json()["duplicate"])
        self.assertEqual(first.json()["document_id"], duplicate.json()["document_id"])
        documents = await self.repository.list_documents()
        self.assertEqual(len(documents), 1)
        self.assertEqual(documents[0]["status"], "queued")

        from app.research.documents import _derive_table_candidates
        candidates = _derive_table_candidates([
            {"text": "Sales", "x": 60, "y": 700, "font_size": 10},
            {"text": "2025", "x": 220, "y": 700, "font_size": 10},
            {"text": "Profit", "x": 60, "y": 680, "font_size": 10},
            {"text": "2026", "x": 220, "y": 680, "font_size": 10},
        ])
        await self.repository.finish_pdf_job(
            first.json()["job_id"], first.json()["document_id"],
            ["산업 전망 10%", ""], page_layouts=[{"table_candidates": candidates}, {"method": "ocr"}],
        )
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            evidence = await client.get(
                f"/api/research/documents/{first.json()['document_id']}/evidence"
            )
        self.assertEqual(evidence.status_code, 200)
        self.assertEqual(evidence.json()["items"][0]["source_text"], "산업 전망 10%")
        self.assertEqual(
            evidence.json()["items"][0]["layout"]["table_candidates"][0]["rows"][1]["cells"][1]["text"],
            "2026",
        )
        self.assertEqual(evidence.json()["items"][1]["validation_status"], "ocr_required")
        processed_job = await self.repository.get_job(first.json()["job_id"])
        processed_document = await self.repository.get_document(first.json()["document_id"])
        self.assertEqual(processed_job["status"], "needs_review")
        self.assertEqual(processed_job["error_code"], "ocr_required")
        self.assertEqual(processed_document["status"], "needs_review")

    async def test_pdf_retry_requires_original_hash_and_is_idempotent(self):
        payload = b"%PDF-1.7\nretry fixture"
        digest = hashlib.sha256(payload).hexdigest()
        storage_ref = f"{digest}.pdf"
        self.storage_path.mkdir(parents=True, exist_ok=True)
        (self.storage_path / storage_ref).write_bytes(payload)
        document, job, _ = await self.repository.register_document(
            sha256=digest, storage_ref=storage_ref, page_count=1, title="Retry"
        )
        await self.repository.fail_pdf_job(job["id"], document["id"], "pdf_processing_failed")
        transport = ASGITransport(app=self.app, client=("127.0.0.1", 12345))
        headers = {"origin": "http://127.0.0.1"}
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            failed = await client.get(f"/api/research/jobs/{job['id']}")
            first = await client.post(
                f"/api/research/jobs/{job['id']}/retry", headers=headers,
                json={"idempotency_key": "api-retry-0001"},
            )
            duplicate = await client.post(
                f"/api/research/jobs/{job['id']}/retry", headers=headers,
                json={"idempotency_key": "api-retry-0001"},
            )
        self.assertTrue(failed.json()["retryable"])
        self.assertEqual(first.status_code, 202)
        self.assertEqual(duplicate.json()["job_id"], first.json()["job_id"])
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            superseded = await client.get(f"/api/research/jobs/{job['id']}")
        self.assertFalse(superseded.json()["retryable"])

        (self.storage_path / storage_ref).write_bytes(payload + b"tampered")
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            blocked = await client.post(
                f"/api/research/jobs/{first.json()['job_id']}/retry", headers=headers,
                json={"idempotency_key": "api-retry-0002"},
            )
        self.assertEqual(blocked.status_code, 409)

    async def test_pdf_job_can_be_cancelled_and_later_retried(self):
        payload = b"%PDF-1.7\ncancel fixture"
        digest = hashlib.sha256(payload).hexdigest()
        storage_ref = f"{digest}.pdf"
        self.storage_path.mkdir(parents=True, exist_ok=True)
        (self.storage_path / storage_ref).write_bytes(payload)
        document, job, _ = await self.repository.register_document(
            sha256=digest, storage_ref=storage_ref, page_count=1, title="Cancel"
        )
        transport = ASGITransport(app=self.app, client=("127.0.0.1", 12345))
        headers = {"origin": "http://127.0.0.1"}
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            cancelled = await client.post(
                f"/api/research/jobs/{job['id']}/cancel", headers=headers
            )
            state = await client.get(f"/api/research/jobs/{job['id']}")
            retried = await client.post(
                f"/api/research/jobs/{job['id']}/retry", headers=headers,
                json={"idempotency_key": "cancel-retry-0001"},
            )
        self.assertEqual(cancelled.status_code, 202)
        self.assertEqual(cancelled.json()["status"], "cancelled")
        self.assertTrue(state.json()["retryable"])
        self.assertEqual(retried.status_code, 202)
        self.assertEqual((await self.repository.get_document(document["id"]))["status"], "queued")

    async def test_non_pdf_signature_is_rejected(self):
        transport = ASGITransport(app=self.app, client=("127.0.0.1", 12345))
        headers = {
            "content-type": "application/pdf",
            "origin": "http://127.0.0.1",
        }
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            response = await client.post(
                "/api/research/documents", content=b"not a pdf", headers=headers
            )
        self.assertEqual(response.status_code, 400)

    async def test_pdf_upload_accepts_files_larger_than_previous_limit(self):
        payload = b"%PDF-1.7\n" + b"x" * (25 * 1024 * 1024)
        headers = {
            "content-type": "application/pdf",
            "origin": "http://127.0.0.1",
        }
        transport = ASGITransport(app=self.app, client=("127.0.0.1", 12345))
        with patch("app.research.documents._inspect_pdf", return_value=(1, "Large report")):
            async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
                response = await client.post(
                    "/api/research/documents", content=payload, headers=headers
                )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["page_count"], 1)

    async def test_document_with_text_on_every_page_is_marked_extracted(self):
        document, job, _ = await self.repository.register_document(
            sha256="c" * 64, storage_ref=f"{'c' * 64}.pdf", page_count=2, title="Complete"
        )
        await self.repository.finish_pdf_job(job["id"], document["id"], ["page one", "page two"])
        self.assertEqual((await self.repository.get_job(job["id"]))["status"], "succeeded")
        self.assertEqual((await self.repository.get_document(document["id"]))["status"], "extracted")

    async def test_ocr_pages_are_saved_with_review_status(self):
        document, job, _ = await self.repository.register_document(
            sha256="d" * 64, storage_ref=f"{'d' * 64}.pdf", page_count=2, title="Scanned"
        )
        await self.repository.finish_pdf_job(
            job["id"], document["id"], ["digital text", "OCR text"], {2}
        )
        processed_job = await self.repository.get_job(job["id"])
        processed_document = await self.repository.get_document(document["id"])
        evidence = await self.repository.get_evidence(document["id"])
        self.assertEqual(processed_job["status"], "needs_review")
        self.assertEqual(processed_job["error_code"], "ocr_review")
        self.assertEqual(processed_document["status"], "needs_review")
        self.assertEqual(
            [row["validation_status"] for row in evidence],
            ["extracted", "ocr_extracted"],
        )

    async def test_ocr_fallback_fills_blank_pages_and_records_page_numbers(self):
        class FakePage:
            def __init__(self, text):
                self.text = text

            def extract_text(self, extraction_mode):
                return self.text

        class FakeReader:
            def __init__(self, path, strict):
                self.is_encrypted = False
                self.pages = [FakePage("embedded text"), FakePage("")]

        fake_pypdf = SimpleNamespace(PdfReader=FakeReader)
        with patch.dict(sys.modules, {"pypdf": fake_pypdf}), patch(
            "app.research.documents._ocr_blank_pages", return_value={1: "recognized scan text"}
        ):
            from app.research.documents import _extract_pdf_pages

            pages, ocr_pages = _extract_pdf_pages(Path("sample.pdf"))

        self.assertEqual(pages, ["embedded text", "recognized scan text"])
        self.assertEqual(ocr_pages, {2})

    async def test_pdf_page_extraction_reports_progress_across_native_and_ocr_pages(self):
        class FakePage:
            def __init__(self, text):
                self.text = text

            def extract_text(self, extraction_mode):
                return self.text

        class FakeReader:
            def __init__(self, path, strict):
                self.is_encrypted = False
                self.pages = [FakePage("native text"), FakePage("")]

        progress = []

        def fake_ocr(_path, page_indexes, progress_callback=None):
            self.assertEqual(page_indexes, [1])
            progress_callback(85)
            return {1: "recognized scan"}

        with patch.dict(sys.modules, {"pypdf": SimpleNamespace(PdfReader=FakeReader)}), patch(
            "app.research.documents._ocr_blank_pages", side_effect=fake_ocr
        ):
            from app.research.documents import _extract_pdf_pages
            pages, ocr_pages = _extract_pdf_pages(Path("progress.pdf"), progress.append)
        self.assertEqual(pages, ["native text", "recognized scan"])
        self.assertEqual(ocr_pages, {2})
        self.assertEqual(progress, [30, 60, 85])

    async def test_pdf_native_text_layout_preserves_coordinates_and_ocr_is_marked_without_them(self):
        class FakePage:
            mediabox = SimpleNamespace(width=612, height=792)

            def extract_text(self, visitor_text):
                visitor_text("Revenue 120", None, [1, 0, 0, 1, 72, 640], {}, 10)

        class FakeReader:
            def __init__(self, path, strict):
                self.pages = [FakePage(), FakePage()]

        class FakeTextPage:
            def get_text_range(self):
                return ""

            def close(self):
                pass

        class FakePdfiumPage:
            def get_textpage(self):
                return FakeTextPage()

            def close(self):
                pass

        class FakePdfiumDocument:
            def __init__(self, path):
                pass

            def __len__(self):
                return 2

            def __getitem__(self, index):
                return FakePdfiumPage()

            def close(self):
                pass

        with patch.dict(sys.modules, {
            "pypdf": SimpleNamespace(PdfReader=FakeReader),
            "pypdfium2": SimpleNamespace(PdfDocument=FakePdfiumDocument),
        }):
            from app.research.documents import _extract_pdf_layouts
            layout_progress = []
            layouts = _extract_pdf_layouts(
                Path("sample.pdf"), {2}, ["native text", ""], layout_progress.append
            )

        self.assertEqual(layouts[0]["method"], "native_pdf_text")
        self.assertEqual(layouts[0]["text_regions"][0]["text"], "Revenue 120")
        self.assertEqual((layouts[0]["text_regions"][0]["x"], layouts[0]["text_regions"][0]["y"]), (72, 640))
        self.assertIsNone(layouts[1]["coordinate_system"])
        self.assertEqual(layouts[1]["method"], "ocr")
        self.assertEqual(layout_progress, [92, 99])
        self.assertEqual(layouts[0]["table_candidates"], [])

    async def test_pdf_layout_groups_repeated_coordinates_as_unverified_table_candidates(self):
        from app.research.documents import _derive_table_candidates

        regions = []
        for row_index, (label, value) in enumerate((("Revenue", "10%"), ("Margin", "12%"), ("Growth", "15%"))):
            y = 700 - row_index * 18
            regions.extend((
                {"text": label, "x": 60, "y": y, "font_size": 10},
                {"text": value, "x": 220, "y": y, "font_size": 10},
            ))
        candidates = _derive_table_candidates(regions)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["method"], "repeated_x_y_alignment_heuristic")
        self.assertEqual(candidates[0]["review_status"], "needs_review")
        self.assertFalse(candidates[0]["verified_cell_grid"])
        self.assertEqual(candidates[0]["rows"][1]["cells"][1]["text"], "12%")

    async def test_pdf_layout_does_not_create_table_candidates_from_single_column_prose(self):
        from app.research.documents import _derive_table_candidates

        regions = [
            {"text": "Long narrative paragraph line one", "x": 60, "y": 700, "font_size": 10},
            {"text": "Line two continues the explanation", "x": 60, "y": 680, "font_size": 10},
            {"text": "Line three closes the narrative", "x": 60, "y": 660, "font_size": 10},
        ]
        self.assertEqual(_derive_table_candidates(regions), [])

    async def test_pdfium_supplement_preserves_table_text_missing_from_native_text(self):
        class FakePage:
            mediabox = SimpleNamespace(width=612, height=792)

            def extract_text(self, visitor_text):
                visitor_text("Demand outlook narrative", None, [1, 0, 0, 1, 72, 640], {}, 10)

        class FakeReader:
            def __init__(self, path, strict):
                self.pages = [FakePage()]

        class FakeTextPage:
            def get_text_range(self):
                return "Demand outlook narrative\nCY25 CY26 PC Smartphone Tablet TV Server Total\nSet growth 10.9% -5.2% 12.5% 2.5% 15.8% -0.2%\nDRAM demand 20.1% 19.7%"

            def close(self):
                pass

        class FakePdfiumPage:
            def get_textpage(self):
                return FakeTextPage()

            def close(self):
                pass

        class FakePdfiumDocument:
            def __init__(self, path):
                pass

            def __len__(self):
                return 1

            def __getitem__(self, index):
                return FakePdfiumPage()

            def close(self):
                pass

        with patch.dict(sys.modules, {
            "pypdf": SimpleNamespace(PdfReader=FakeReader),
            "pypdfium2": SimpleNamespace(PdfDocument=FakePdfiumDocument),
        }):
            from app.research.documents import _extract_pdf_layouts
            layouts = _extract_pdf_layouts(Path("table.pdf"), set(), ["Demand outlook narrative"])

        self.assertEqual(layouts[0]["supplementary_text_method"], "pdfium_textpage")
        self.assertIn("20.1%", layouts[0]["supplementary_text"])
        self.assertIn("Server Total", layouts[0]["supplementary_text"])

    async def test_worker_processes_queued_pdf_and_saves_pages(self):
        source = b"%PDF-1.7\nworker fixture"
        digest = hashlib.sha256(source).hexdigest()
        self.storage_path.mkdir(parents=True, exist_ok=True)
        (self.storage_path / f"{digest}.pdf").write_bytes(source)
        document, job, _ = await self.repository.register_document(
            sha256=digest, storage_ref=f"{digest}.pdf", page_count=2, title="Test"
        )
        worker = ResearchWorker(self.repository, self.storage_path)
        progress_seen = []

        async def fake_extract(_storage_dir, _storage_ref, *, progress_callback=None):
            await asyncio.to_thread(progress_callback, 25)
            progress_seen.append((await self.repository.list_documents())[0]["job_progress"])
            await asyncio.to_thread(progress_callback, 70)
            progress_seen.append((await self.repository.list_documents())[0]["job_progress"])
            return ["page one", ""], set(), []

        with patch("app.research.worker.extract_pdf_job", new=fake_extract):
            worker.start()
            try:
                for _ in range(100):
                    current = await self.repository.get_job(job["id"])
                    if current["status"] in {"succeeded", "failed", "needs_review"}:
                        break
                    await asyncio.sleep(0.01)
            finally:
                await worker.stop()

        self.assertEqual(current["status"], "needs_review")
        self.assertEqual(progress_seen, [25, 70])
        self.assertEqual(current["progress"], 100)
        evidence = await self.repository.get_evidence(document["id"])
        self.assertEqual([item["source_text"] for item in evidence], ["page one", ""])
        transport = ASGITransport(app=self.app, client=("127.0.0.1", 12345))
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            documents = await client.get("/api/research/documents")
        self.assertEqual(documents.status_code, 200)
        self.assertEqual(documents.json()["items"][0]["job_progress"], 100)

    async def test_worker_rejects_tampered_pdf_before_extraction(self):
        source = b"%PDF-1.7\nworker fixture"
        digest = hashlib.sha256(source).hexdigest()
        self.storage_path.mkdir(parents=True, exist_ok=True)
        (self.storage_path / f"{digest}.pdf").write_bytes(source + b"tampered")
        document, job, _ = await self.repository.register_document(
            sha256=digest, storage_ref=f"{digest}.pdf", page_count=1, title="Tampered"
        )
        worker = ResearchWorker(self.repository, self.storage_path)
        extract = AsyncMock(return_value=([] , set()))
        with patch("app.research.worker.extract_pdf_job", new=extract):
            worker.start()
            try:
                for _ in range(100):
                    current = await self.repository.get_job(job["id"])
                    if current["status"] == "failed":
                        break
                    await asyncio.sleep(0.01)
            finally:
                await worker.stop()
        self.assertEqual(current["error_code"], "pdf_integrity_error")
        extract.assert_not_awaited()


class ResearchPdfOcrIntegrationTest(TestCase):
    def test_installed_ocr_reads_a_synthetic_scanned_pdf_page(self):
        from PIL import Image, ImageDraw, ImageFont
        import pypdfium2 as pdfium

        from app.research.documents import _extract_pdf_pages, ocr_is_available

        if not ocr_is_available():
            self.skipTest("Korean/English OCR dependencies and models are not installed")

        prefix = Path.cwd() / f".research-ocr-integration-{uuid4().hex}"
        image_path = Path(f"{prefix}.jpg")
        pdf_path = Path(f"{prefix}.pdf")
        try:
            image = Image.new("RGB", (1800, 500), "white")
            ImageDraw.Draw(image).text(
                (80, 150), "SYNTHETIC OCR 2026", fill="black",
                font=ImageFont.load_default(size=140),
            )
            image.save(image_path, quality=95)
            document = pdfium.PdfDocument.new()
            page = document.new_page(600, 167)
            pdf_image = pdfium.PdfImage.new(document)
            pdf_image.load_jpeg(image_path, inline=True)
            pdf_image.set_matrix(pdfium.PdfMatrix(600, 0, 0, 167, 0, 0))
            page.insert_obj(pdf_image)
            page.gen_content()
            document.save(pdf_path)
            document.close()

            pages, ocr_pages = _extract_pdf_pages(pdf_path)

            self.assertEqual(ocr_pages, {1})
            self.assertIn("SYNTHETIC", pages[0].upper())
            self.assertIn("2026", pages[0])
        finally:
            image_path.unlink(missing_ok=True)
            pdf_path.unlink(missing_ok=True)
