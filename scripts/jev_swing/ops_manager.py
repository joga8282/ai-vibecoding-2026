"""Unified Dev/Prod Separation, Portable Prod Packager & 1-Click Backup/Restore Manager (PAPER ONLY).

Solves both operational isolation and full exact disaster recovery:
  1. `package`      — Build a self-contained portable Production Bundle (.zip + .tar.gz, ~18 MB)
                      for moving to another Mac / Windows PC / Linux VPS (ZERO secrets included!).
  2. `deploy-local` — Sync tested Dev code to a separate local Production folder (default: ../ai-trading-prod)
                      WITHOUT ever overwriting Production's 60-day PAPER ledger, logs, or `.env`.
  3. `backup`       — Create a SHA-256 verified 1-click snapshot (`--scope full` backs up ALL repo code
                      + docs + active Champion runtime data/models/ledger; `--scope prod` backs up
                      only the lean Champion runtime + ledger). Strictly excludes `.env` & `data/` by default.
  4. `restore`      — Verify every file's SHA-256 checksum against `MANIFEST.sha256`, guard against
                      path traversal, back up any existing target `state.json`, and restore cleanly.

Safety Boundaries (AGENTS.md):
  - PAPER ONLY. Never enables LIVE orders, never prints or reads `.env` secrets, never mutates
    `app/`, `data/`, or existing operational DBs.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple
from zoneinfo import ZoneInfo

THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parents[1]
KST = ZoneInfo("Asia/Seoul")

DEFAULT_RELEASE_DIR = ROOT_DIR / ".tools" / "prod-releases"
DEFAULT_BACKUP_DIR = ROOT_DIR / ".tools" / "prod-backups"
DEFAULT_LOCAL_PROD_DIR = ROOT_DIR.parent / "ai-trading-prod"

# Paths that must NEVER be overwritten in an existing Prod directory during code-only deploy
PROD_STATE_PRESERVE_PREFIXES = (
    ".env",
    ".ai-observer/studies/jev-swing/champion-paper/state.json",
    ".ai-observer/studies/jev-swing/champion-paper/oos_daily_log.csv",
    ".ai-observer/studies/jev-swing/champion-paper/catchup_meta.json",
    ".ai-observer/studies/jev-swing/champion-paper/incoming/",
    ".ai-observer/studies/jev-swing/telegram-cmd/",
)

# Relative files/folders required for a 100% self-contained Champion PAPER Production runtime
PROD_RUNTIME_FILES = [
    ".ai-observer/studies/jev-swing/champion-paper/state.json",
    ".ai-observer/studies/jev-swing/champion-paper/oos_daily_log.csv",
    ".ai-observer/studies/jev-swing/universe-kr-ext/panel_kr_ext.npz",
    ".ai-observer/studies/jev-swing/universe-kr-ext/collection_summary.json",
    ".ai-observer/studies/jev-swing/universe-kr-ext/manifest.json",
    ".ai-observer/studies/jev-swing/universe-us-ext/panel_us_ext.npz",
    ".ai-observer/studies/jev-swing/universe-us-ext/collection_summary.json",
    ".ai-observer/studies/jev-swing/universe-us-ext/manifest.json",
    ".ai-observer/studies/jev-swing/fundamentals/kr_fundamentals.json",
    ".ai-observer/studies/jev-swing/fundamentals/us_fundamentals.json",
    ".ai-observer/studies/jev-swing/macro-v3/macro_daily.json",
    ".ai-observer/studies/jev-swing/macro-v3/kr_bad_disclosures.json",
    ".ai-observer/studies/jev-swing/macro-v3/us_earnings_dates.json",
    ".ai-observer/studies/jev-swing/20261220-theme-v1/theme_study.json",
    "docs/jev-handoff.md",
    "docs/integrated-development.md",
    "docs/reports/2026-12-20-jev-final-master-summary.md",
    "docs/reports/2026-12-20-jev-champion/paper-dashboard.html",
    "docs/reports/2026-12-20-jev-champion/paper-plan.md",
    "AGENTS.md",
    "requirements.txt",
    "requirements-jev-ml.txt",
]

PROD_RUNTIME_DIRS = [
    "scripts/jev_swing",
    ".ai-observer/studies/jev-swing/champion-paper/models",
    ".ai-observer/studies/jev-swing/champion-paper/incoming",
    ".ai-observer/studies/jev-swing/telegram-cmd",
]

# Additional code/doc directories included in `--scope full` backups for 100% repo restoration
FULL_BACKUP_EXTRA_DIRS = [
    "app",
    "scripts",
    "tests",
    "docs",
    "pattern_engine",
]

FULL_BACKUP_EXTRA_FILES = [
    "README.md",
    ".env.example",
    ".gitignore",
    "issue.md",
]

SKIP_DIR_NAMES = {"__pycache__", ".git", ".venv", "venv", ".tools", "node_modules", ".pytest_cache", "raw_cache", "yahoo_cache"}
SKIP_SUFFIXES = {".pyc", ".pyo", ".DS_Store", ".tmp", ".lock"}
FORBIDDEN_BASENAMES = {".env", "private.json"}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_safe_rel(rel: str) -> bool:
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts:
        return False
    if any(part in SKIP_DIR_NAMES for part in p.parts):
        return False
    if p.name in FORBIDDEN_BASENAMES or p.suffix in SKIP_SUFFIXES or p.name.startswith(".env.") and p.name != ".env.example" and p.name != ".env.prod.example":
        return False
    return True


def collect_file_entries(root_dir: Path, scope: str = "prod") -> List[Tuple[str, Path]]:
    """Return sorted deduplicated list of (posix_rel_path, abs_path) strictly excluding secrets."""
    found: Dict[str, Path] = {}

    def _add_file(rel_str: str) -> None:
        if not _is_safe_rel(rel_str):
            return
        fp = root_dir / rel_str
        if fp.is_file() and not fp.is_symlink():
            found[fp.relative_to(root_dir).as_posix()] = fp

    def _add_dir(rel_dir: str) -> None:
        dp = root_dir / rel_dir
        if not dp.is_dir():
            return
        for p in sorted(dp.rglob("*")):
            if not p.is_file() or p.is_symlink():
                continue
            rel = p.relative_to(root_dir).as_posix()
            if _is_safe_rel(rel):
                found[rel] = p

    for f in PROD_RUNTIME_FILES:
        _add_file(f)
    for d in PROD_RUNTIME_DIRS:
        _add_dir(d)

    if scope == "full":
        for f in FULL_BACKUP_EXTRA_FILES:
            _add_file(f)
        for d in FULL_BACKUP_EXTRA_DIRS:
            _add_dir(d)

    return sorted(found.items(), key=lambda x: x[0])


def generate_prod_helper_files() -> Dict[str, bytes]:
    """Generate zero-secret helper files bundled into every Production Package & Local Prod."""
    requirements_prod = (
        "# Minimal runtime dependencies for JEV Champion PAPER Swing (PAPER ONLY)\n"
        "numpy>=1.26,<3\n"
        "lightgbm>=4.3,<5\n"
        "tzdata>=2024.1\n"
    )
    env_example = (
        "# JEV 운영(PAPER 전용) 환경 설정 예시 — 이 파일을 `.env`로 복사해 본인 키를 입력하세요.\n"
        "# 절대 Git·클라우드·외부에 실제 `.env`를 공유하지 마세요.\n"
        "TRADER_MODE=PAPER\n"
        "\n"
        "# 텔레그램 작업지시·매수권 브리핑 봇 (2번째 봇)\n"
        "TELEGRAM_CMD_BOT_TOKEN=YOUR_BOT_TOKEN_HERE\n"
        "TELEGRAM_CMD_ALLOWED_CHAT_ID=YOUR_NUMERIC_CHAT_ID_HERE\n"
        "\n"
        "# 선택: 국내 재무제표·악재공시 갱신 시에만 필요 (일봉·매수권 운영 자체는 키 없이 동작)\n"
        "DART_API_KEY=\n"
    )
    setup_sh = """#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

echo "[1/3] Python 가상환경(.venv) 생성 및 최소 패키지 설치..."
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements-prod.txt

echo "[2/3] 오프라인 단위 테스트 및 챔피언 장부 점검..."
.venv/bin/python -B -m unittest scripts/jev_swing/test_swing_study.py
.venv/bin/python -B scripts/jev_swing/champion_paper.py --status

echo "[3/3] 완료!"
echo "다음 단계:"
echo "  1) cp .env.prod.example .env  후 텔레그램 토큰과 Chat ID를 입력하세요."
echo "  2) 연결 확인: .venv/bin/python -B scripts/jev_swing/telegram_cmd_bot.py --test"
echo "  3) 수동 보완 실행: .venv/bin/python -B scripts/jev_swing/run_daily_catchup.py --market ALL --notify"
echo "  4) macOS 30분 자동 실행 plist 출력: .venv/bin/python -B scripts/jev_swing/run_daily_catchup.py --print-launchd"
"""
    setup_ps1 = """$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "[1/3] Python 가상환경(.venv) 생성 및 최소 패키지 설치..."
python -m venv .venv
.\\.venv\\Scripts\\python.exe -m pip install --upgrade pip
.\\.venv\\Scripts\\python.exe -m pip install -r requirements-prod.txt

Write-Host "[2/3] 오프라인 단위 테스트 및 챔피언 장부 점검..."
.\\.venv\\Scripts\\python.exe -B -m unittest scripts\\jev_swing\\test_swing_study.py
.\\.venv\\Scripts\\python.exe -B scripts\\jev_swing\\champion_paper.py --status

Write-Host "[3/3] 완료!"
Write-Host "다음 단계:"
Write-Host "  1) Copy-Item .env.prod.example .env 후 메모장으로 텔레그램 토큰과 Chat ID를 입력하세요."
Write-Host "  2) 연결 확인: .\\.venv\\Scripts\\python.exe -B scripts\\jev_swing\\telegram_cmd_bot.py --test"
Write-Host "  3) 수동 보완 실행: .\\.venv\\Scripts\\python.exe -B scripts\\jev_swing\\run_daily_catchup.py --market ALL --notify"
Write-Host "  4) Windows 30분 자동 스케줄 등록 명령 출력: .\\.venv\\Scripts\\python.exe -B scripts\\jev_swing\\run_daily_catchup.py --print-windows-task"
"""
    readme_prod = """# JEV 한·미 스윙 챔피언 운영(PAPER 전용) 이전·백업 가이드

> **안전 원칙:** 이 패키지는 **PAPER(모의투자) 전용**입니다. 실주문 경로는 포함되어 있지 않으며, 비밀키(`.env`)는 보안상 번들에서 제외되어 있습니다.

## 1. 다른 Mac / Linux 서버에서 3분 설치

```bash
bash setup_mac_linux.sh
cp .env.prod.example .env   # 텔레그램 토큰·Chat ID 입력
.venv/bin/python -B scripts/jev_swing/telegram_cmd_bot.py --test
```

### 맥북 잠자기/와이파이 끊김 자동 복구 등록 (30분마다 + 절전 해제 시 자동 보완)
```bash
.venv/bin/python -B scripts/jev_swing/run_daily_catchup.py --print-launchd > ~/Library/LaunchAgents/com.jev.swing.paper.catchup.plist
launchctl load -w ~/Library/LaunchAgents/com.jev.swing.paper.catchup.plist
```

## 2. 다른 Windows PC에서 3분 설치

PowerShell에서 폴더로 이동한 뒤 실행:
```powershell
powershell -ExecutionPolicy Bypass -File .\\setup_windows.ps1
Copy-Item .env.prod.example .env   # 메모장으로 텔레그램 토큰·Chat ID 입력
.\\.venv\\Scripts\\python.exe -B scripts\\jev_swing\\telegram_cmd_bot.py --test
```

### Windows 작업 스케줄러 등록 (30분마다 자동 확인·보완)
```powershell
.\\.venv\\Scripts\\python.exe -B scripts\\jev_swing\\run_daily_catchup.py --print-windows-task
```
출력된 `schtasks` 명령을 그대로 실행하면 됩니다.

## 3. 인터넷이 끊겼다가 다시 연결되면 어떻게 되나요?
- `run_daily_catchup.py`는 **인터넷이 끊겨 있으면 오류 없이 조용히 종료**하고, 다시 연결된 다음 30분 주기(또는 로그인/절전 해제 시)에 **밀린 거래일(최대 14일)을 날짜 순서대로 자동 수집·반영**합니다.
- 락파일(`.catchup.lock`)과 `catchup_meta.json`으로 **중복 실행과 텔레그램 중복 알림을 자동 차단**합니다.
- 국내(`15:40 KST` 이후)와 미국(`16:20 ET` 이후 — 서머타임 자동 반영) 마감 시각을 각각 판단합니다.

## 4. 1클릭 백업 및 복원

```bash
# 전체 코드 + 데이터 + 60일 장부 백업
.venv/bin/python -B scripts/jev_swing/ops_manager.py backup

# 새 폴더로 무결성(SHA-256) 검증 후 복원
.venv/bin/python -B scripts/jev_swing/ops_manager.py restore --archive <백업파일.tar.gz> --target <복원폴더>
```

## 5. 중요 보존 파일 (반드시 따로 챙길 것)
1. `.env` — 텔레그램 토큰·Chat ID (이 파일만 USB/비밀번호 관리자에 별도 안전 보관)
2. `.ai-observer/studies/jev-swing/champion-paper/state.json` & `oos_daily_log.csv` — 60거래일 누적 성적 장부
"""
    return {
        "requirements-prod.txt": requirements_prod.encode("utf-8"),
        ".env.prod.example": env_example.encode("utf-8"),
        "setup_mac_linux.sh": setup_sh.encode("utf-8"),
        "setup_windows.ps1": setup_ps1.encode("utf-8"),
        "README-PROD.md": readme_prod.encode("utf-8"),
    }


def build_archive(
    root_dir: Path,
    out_dir: Path,
    prefix: str,
    scope: str = "prod",
    formats: Tuple[str, ...] = ("tar.gz",),
) -> dict:
    """Create SHA-256 verified archive(s) strictly excluding `.env` and `data/`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(KST).strftime("%Y%m%d-%H%M%S")
    base_name = f"{prefix}-{ts}"

    file_entries = collect_file_entries(root_dir, scope=scope)
    generated = generate_prod_helper_files()

    manifest_lines: List[str] = []
    # Compute SHA-256 for every included file (deterministic sorted order)
    all_items: List[Tuple[str, Optional[Path], Optional[bytes]]] = []
    seen = set()
    for rel, fp in file_entries:
        seen.add(rel)
        all_items.append((rel, fp, None))
    for rel, raw in sorted(generated.items()):
        if rel not in seen:
            all_items.append((rel, None, raw))
    all_items.sort(key=lambda x: x[0])

    for rel, fp, raw in all_items:
        digest = sha256_file(fp) if fp is not None else sha256_bytes(raw or b"")
        manifest_lines.append(f"{digest}  {rel}")
    manifest_bytes = ("\n".join(manifest_lines) + "\n").encode("utf-8")

    meta_bytes = json.dumps(
        {
            "created_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
            "scope": scope,
            "mode": "PAPER_ONLY",
            "secrets_included": False,
            "file_count": len(all_items),
        },
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")

    outputs: Dict[str, str] = {}
    if "tar.gz" in formats:
        tar_path = out_dir / f"{base_name}.tar.gz"
        with tarfile.open(tar_path, "w:gz") as tf:
            for rel, fp, raw in all_items:
                if fp is not None:
                    tf.add(fp, arcname=rel, recursive=False)
                else:
                    ti = tarfile.TarInfo(name=rel)
                    ti.size = len(raw or b"")
                    ti.mode = 0o755 if rel.endswith(".sh") else 0o644
                    tf.addfile(ti, io.BytesIO(raw or b""))
            for special_name, special_bytes in (("MANIFEST.sha256", manifest_bytes), ("BUNDLE_META.json", meta_bytes)):
                ti = tarfile.TarInfo(name=special_name)
                ti.size = len(special_bytes)
                ti.mode = 0o644
                tf.addfile(ti, io.BytesIO(special_bytes))
        tar_sha = sha256_file(tar_path)
        (out_dir / f"{base_name}.tar.gz.sha256").write_text(f"{tar_sha}  {tar_path.name}\n", encoding="utf-8")
        outputs["tar.gz"] = str(tar_path)
        outputs["tar.gz_mb"] = round(tar_path.stat().st_size / (1024 * 1024), 2)

    if "zip" in formats:
        zip_path = out_dir / f"{base_name}.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for rel, fp, raw in all_items:
                if fp is not None:
                    zf.write(fp, arcname=rel)
                else:
                    zf.writestr(rel, raw or b"")
            zf.writestr("MANIFEST.sha256", manifest_bytes)
            zf.writestr("BUNDLE_META.json", meta_bytes)
        zip_sha = sha256_file(zip_path)
        (out_dir / f"{base_name}.zip.sha256").write_text(f"{zip_sha}  {zip_path.name}\n", encoding="utf-8")
        outputs["zip"] = str(zip_path)
        outputs["zip_mb"] = round(zip_path.stat().st_size / (1024 * 1024), 2)

    return {
        "ok": True,
        "scope": scope,
        "file_count": len(all_items),
        "outputs": outputs,
    }


def _safe_extract_member_path(target_dir: Path, member_name: str) -> Path:
    rel = Path(member_name)
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError(f"안전하지 않은 아카이브 경로 차단: {member_name}")
    dest = (target_dir / rel).resolve()
    root_resolved = target_dir.resolve()
    if root_resolved != dest and root_resolved not in dest.parents:
        raise ValueError(f"대상 폴더 외부 쓰기 차단: {member_name}")
    return dest


def restore_archive(archive_path: Path, target_dir: Path) -> dict:
    """Safely extract archive into target_dir and verify every file against MANIFEST.sha256."""
    if not archive_path.exists():
        raise FileNotFoundError(f"아카이브 파일을 찾을 수 없습니다: {archive_path}")

    # Backup existing state.json if present so restore never silently destroys a live ledger
    existing_state = target_dir / ".ai-observer" / "studies" / "jev-swing" / "champion-paper" / "state.json"
    pre_backup = ""
    if existing_state.exists():
        ts = datetime.now(KST).strftime("%Y%m%d-%H%M%S")
        bkp = target_dir / ".pre-restore-backups" / f"state-{ts}.json"
        bkp.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(existing_state, bkp)
        pre_backup = str(bkp)

    target_dir.mkdir(parents=True, exist_ok=True)
    extracted = 0

    if archive_path.name.endswith(".zip"):
        with zipfile.ZipFile(archive_path, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                dest = _safe_extract_member_path(target_dir, info.filename)
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, dest.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                extracted += 1
    else:
        with tarfile.open(archive_path, "r:*") as tf:
            for member in tf.getmembers():
                if member.issym() or member.islnk():
                    raise ValueError(f"보안상 심볼릭 링크 포함 아카이브 차단: {member.name}")
                if member.isdir():
                    continue
                if not member.isfile():
                    continue
                dest = _safe_extract_member_path(target_dir, member.name)
                dest.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(member)
                if src is None:
                    continue
                with src, dest.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                if member.name.endswith(".sh"):
                    dest.chmod(0o755)
                extracted += 1

    # Strict SHA-256 verification against MANIFEST.sha256
    manifest_path = target_dir / "MANIFEST.sha256"
    if not manifest_path.exists():
        raise ValueError("MANIFEST.sha256 파일이 없어 무결성을 확인할 수 없습니다.")

    verified = 0
    mismatches: List[str] = []
    for raw_line in manifest_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        expected_hash, rel_path = line.split("  ", 1)
        fp = _safe_extract_member_path(target_dir, rel_path)
        if not fp.exists():
            mismatches.append(f"MISSING: {rel_path}")
            continue
        actual_hash = sha256_file(fp)
        if actual_hash != expected_hash:
            mismatches.append(f"HASH_MISMATCH: {rel_path}")
            continue
        verified += 1

    if mismatches:
        raise ValueError(f"무결성 검증 실패 ({len(mismatches)}건): {mismatches[:5]}")

    return {
        "ok": True,
        "archive": str(archive_path),
        "target_dir": str(target_dir),
        "extracted_files": extracted,
        "verified_sha256": verified,
        "pre_restore_state_backup": pre_backup,
    }


def _is_preserved_prod_path(rel_posix: str) -> bool:
    for prefix in PROD_STATE_PRESERVE_PREFIXES:
        if prefix.endswith("/"):
            if rel_posix.startswith(prefix):
                return True
        elif rel_posix == prefix:
            return True
    return False


def deploy_local_prod(
    root_dir: Path,
    target_dir: Path,
    skip_tests: bool = False,
) -> dict:
    """Safely deploy Dev code to an isolated local Prod directory without touching Prod ledger or `.env`."""
    if target_dir.resolve() == root_dir.resolve():
        raise ValueError("운영 폴더는 개발 폴더와 달라야 합니다.")

    if not skip_tests:
        cmd = [sys.executable, "-B", "-m", "unittest", str(root_dir / "scripts" / "jev_swing" / "test_swing_study.py")]
        proc = subprocess.run(cmd, cwd=str(root_dir), capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"단위 테스트 실패로 운영 배포 중단:\n{proc.stderr[-600:]}")

    target_dir.mkdir(parents=True, exist_ok=True)
    is_initialized = (target_dir / ".ai-observer" / "studies" / "jev-swing" / "champion-paper" / "state.json").exists()

    # Back up existing Prod ledger before syncing anything
    state_backup = ""
    if is_initialized:
        ts = datetime.now(KST).strftime("%Y%m%d-%H%M%S")
        src_st = target_dir / ".ai-observer" / "studies" / "jev-swing" / "champion-paper" / "state.json"
        dst_st = target_dir / ".prod-state-backups" / f"state-{ts}.json"
        dst_st.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_st, dst_st)
        state_backup = str(dst_st)

    entries = collect_file_entries(root_dir, scope="prod")
    copied = 0
    preserved = 0
    for rel, src_fp in entries:
        dst_fp = target_dir / rel
        if is_initialized and _is_preserved_prod_path(rel) and dst_fp.exists():
            preserved += 1
            continue
        dst_fp.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_fp, dst_fp)
        copied += 1

    for rel, raw in generate_prod_helper_files().items():
        dst_fp = target_dir / rel
        dst_fp.parent.mkdir(parents=True, exist_ok=True)
        dst_fp.write_bytes(raw)
        if rel.endswith(".sh"):
            dst_fp.chmod(0o755)

    return {
        "ok": True,
        "target_dir": str(target_dir),
        "first_init": not is_initialized,
        "copied_files": copied,
        "preserved_prod_files": preserved,
        "state_backup": state_backup,
        "env_exists_in_prod": (target_dir / ".env").exists(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="JEV Dev/Prod Separation, Portable Packager & 1-Click Backup/Restore (PAPER ONLY)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_pkg = sub.add_parser("package", help="Build portable Production Bundle (.zip + .tar.gz) for another PC/server")
    p_pkg.add_argument("--out-dir", default=str(DEFAULT_RELEASE_DIR))

    p_bkp = sub.add_parser("backup", help="Create SHA-256 verified 1-click backup snapshot")
    p_bkp.add_argument("--scope", choices=["full", "prod"], default="full", help="full=entire repo code+docs+prod runtime (default); prod=runtime+ledger only")
    p_bkp.add_argument("--out-dir", default=str(DEFAULT_BACKUP_DIR))

    p_rst = sub.add_parser("restore", help="Verify SHA-256 and restore a backup/package archive to target folder")
    p_rst.add_argument("--archive", required=True)
    p_rst.add_argument("--target", required=True)

    p_dep = sub.add_parser("deploy-local", help="Safely deploy tested Dev code to separate local Prod folder")
    p_dep.add_argument("--target", default=str(DEFAULT_LOCAL_PROD_DIR))
    p_dep.add_argument("--skip-tests", action="store_true")

    args = parser.parse_args()

    if args.cmd == "package":
        res = build_archive(ROOT_DIR, Path(args.out_dir), prefix="jev-swing-prod", scope="prod", formats=("zip", "tar.gz"))
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd == "backup":
        res = build_archive(ROOT_DIR, Path(args.out_dir), prefix=f"jev-swing-backup-{args.scope}", scope=args.scope, formats=("tar.gz",))
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd == "restore":
        res = restore_archive(Path(args.archive), Path(args.target))
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd == "deploy-local":
        res = deploy_local_prod(ROOT_DIR, Path(args.target), skip_tests=args.skip_tests)
        print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
