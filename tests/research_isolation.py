"""Construct trading test apps with private research storage and no dotenv load."""
from __future__ import annotations

import atexit
from dataclasses import replace
import os
from pathlib import Path
import shutil
from unittest.mock import patch
from uuid import uuid4

# app.main creates a default app at import time. Do not read local credentials.
with patch.dict(os.environ, {"TRADER_MODE":"paper"}, clear=True), patch("app.config.load_dotenv"):
    from app.main import create_app as _create_app, LiveLimitOrderTestInput

_workspace = Path.cwd().resolve()
_roots: list[Path] = []


def create_app(settings):
    root = _workspace / f".research-app-test-{uuid4().hex}"
    root.mkdir()
    _roots.append(root)
    return _create_app(replace(settings, research_database_path=root/"research.db",
                               research_documents_path=root/"documents"))


def _cleanup():
    for root in _roots:
        target = root.resolve()
        if target.parent == _workspace and target.name.startswith(".research-app-test-") and target.exists():
            shutil.rmtree(target)


atexit.register(_cleanup)
