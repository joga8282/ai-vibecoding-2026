import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from httpx import ASGITransport, AsyncClient

from app.research.standalone import create_research_app


class ResearchStandaloneAppTests(unittest.IsolatedAsyncioTestCase):
    async def test_standalone_serves_research_workspace_assets_without_trading_api(self):
        root = Path.cwd() / f".research-standalone-web-{uuid4().hex}"
        root.mkdir()
        try:
            app = create_research_app(root / "research.db", root / "documents")
            async with app.router.lifespan_context(app):
                transport = ASGITransport(app=app, client=("127.0.0.1", 12345))
                async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
                    home = await client.get("/")
                    script = await client.get("/research-assets/research.js")
                    semantic_script = await client.get("/research-assets/semantic-analysis.js")
                    styles = await client.get("/research-assets/research.css")
                    trading = await client.get("/api/v1/orders")
            self.assertEqual(home.status_code, 200)
            self.assertIn("PDF · 시계열 연구실".encode(), home.content)
            self.assertIn(b"training-runs", script.content)
            self.assertIn(b"evidence", script.content)
            self.assertIn(b"pdf-page-preview", script.content)
            self.assertIn(b"/preview", script.content)
            self.assertIn(b"semantic-settings-form",home.content)
            self.assertEqual(semantic_script.status_code,200)
            self.assertIn(b"report.html",semantic_script.content)
            self.assertEqual(styles.status_code, 200)
            self.assertEqual(trading.status_code, 404)
        finally:
            for suffix in ("", "-journal", "-wal", "-shm"):
                (root / f"research.db{suffix}").unlink(missing_ok=True)
            if (root / "documents").exists():
                (root / "documents").rmdir()
            if root.exists() and root.resolve().parent == Path.cwd().resolve():
                root.rmdir()

    async def test_isolated_app_starts_worker_and_has_no_trading_routes(self):
        root = Path.cwd() / f".research-standalone-test-{uuid4().hex}"
        root.mkdir()
        try:
            app = create_research_app(root / "research.db", root / "documents")
            route_paths = set(app.openapi()["paths"])
            self.assertIn("/api/research/status", route_paths)
            self.assertNotIn("/api/v1/live/status", route_paths)
            self.assertNotIn("/api/v1/orders", route_paths)
            async with app.router.lifespan_context(app):
                self.assertTrue((root / "research.db").exists())
                self.assertTrue(app.state.research_worker.running)
                self.assertEqual(app.state.research_repository.path, (root / "research.db").resolve())
            self.assertFalse(app.state.research_worker.running)
        finally:
            for suffix in ("", "-journal", "-wal", "-shm"):
                (root / f"research.db{suffix}").unlink(missing_ok=True)
            if (root / "documents").exists():
                (root / "documents").rmdir()
            if root.exists() and root.resolve().parent == Path.cwd().resolve():
                root.rmdir()

    async def test_refuses_standard_or_environment_configured_trading_database_paths(self):
        standard = Path("data/auto_trader.db").resolve()
        with self.assertRaisesRegex(RuntimeError, "trading database"):
            create_research_app(standard)
        custom_trading = Path("custom-user-trading.db").resolve()
        with patch.dict(os.environ, {"LIVE_DATABASE_PATH": str(custom_trading)}):
            with self.assertRaisesRegex(RuntimeError, "trading database"):
                create_research_app(custom_trading)


if __name__ == "__main__":
    unittest.main()
