"""Portable, offline manifests for comparing approved research reruns.

This module hashes inputs and code; it never loads model serialization files.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import platform
from importlib import metadata
from pathlib import Path
from typing import Any


MANIFEST_VERSION = 1
PACKAGE_NAMES = ("fastapi", "pydantic", "uvicorn", "pypdf", "pypdfium2", "tesserocr", "Pillow", "scikit-learn")
CODE_ROOTS = ("app/research", "scripts")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _code_fingerprint(root: Path) -> dict[str, str]:
    files = [root / "requirements.txt"]
    for relative in CODE_ROOTS:
        directory = root / relative
        if directory.exists():
            files.extend(path for path in directory.rglob("*") if path.is_file() and "__pycache__" not in path.parts)
    return {path.relative_to(root).as_posix(): sha256_file(path) for path in sorted(set(files)) if path.is_file()}


def build_manifest(root: Path, inputs: dict[str, Path], metrics: dict[str, Any] | None = None) -> dict[str, Any]:
    normalized_inputs = {}
    for name, path in sorted(inputs.items()):
        if not name or Path(name).name != name:
            raise ValueError(f"Input names must be simple portable labels: {name!r}")
        if not path.is_file():
            raise FileNotFoundError(path)
        normalized_inputs[name] = {"sha256": sha256_file(path), "size_bytes": path.stat().st_size}
    try:
        versions = {name: metadata.version(name) for name in PACKAGE_NAMES}
    except metadata.PackageNotFoundError as exc:
        versions = {name: _package_version(name) for name in PACKAGE_NAMES}
    tessdata = root / ".tools" / "tesseract" / "tessdata"
    ocr_models = {
        path.name: sha256_file(path)
        for path in sorted(tessdata.glob("*.traineddata"))
        if path.is_file()
    } if tessdata.exists() else {}
    return {
        "manifest_version": MANIFEST_VERSION,
        "runtime": {
            "python": platform.python_version(),
            "implementation": platform.python_implementation(),
            "platform": platform.system().lower(),
            "architecture": platform.machine().lower(),
        },
        "dependencies": versions,
        "ocr_models": ocr_models,
        "code_files": _code_fingerprint(root.resolve()),
        "inputs": normalized_inputs,
        "metrics": metrics or {},
    }


def _package_version(name: str) -> str | None:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def compare_manifests(left: dict[str, Any], right: dict[str, Any], tolerance: float = 0.0) -> list[str]:
    if not math.isfinite(tolerance) or tolerance < 0:
        raise ValueError("tolerance must be non-negative")
    differences: list[str] = []
    for section in ("manifest_version", "runtime", "dependencies", "ocr_models", "code_files", "inputs"):
        if left.get(section) != right.get(section):
            differences.append(f"{section} differs")
    left_metrics, right_metrics = left.get("metrics", {}), right.get("metrics", {})
    if set(left_metrics) != set(right_metrics):
        differences.append("metrics keys differ")
    for key in sorted(set(left_metrics) & set(right_metrics)):
        a, b = left_metrics[key], right_metrics[key]
        if isinstance(a, (int, float)) and not isinstance(a, bool) and isinstance(b, (int, float)) and not isinstance(b, bool):
            if not math.isfinite(float(a)) or not math.isfinite(float(b)):
                differences.append(f"metric {key!r} must be finite")
            elif abs(float(a) - float(b)) > tolerance:
                differences.append(f"metric {key!r} differs: {a!r} vs {b!r} (tolerance {tolerance})")
        elif a != b:
            differences.append(f"metric {key!r} differs")
    return differences


def _read_metrics(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("metrics JSON must contain an object")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create or compare portable research reproducibility manifests (offline).")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create")
    create.add_argument("--output", type=Path, required=True)
    create.add_argument("--input", action="append", default=[], metavar="LABEL=PATH")
    create.add_argument("--metrics", type=Path)
    compare = commands.add_parser("compare")
    compare.add_argument("left", type=Path)
    compare.add_argument("right", type=Path)
    compare.add_argument("--tolerance", type=float, default=0.0)
    args = parser.parse_args(argv)
    if args.command == "create":
        if args.output.exists():
            parser.error(f"refusing to overwrite existing file: {args.output}")
        inputs: dict[str, Path] = {}
        for item in args.input:
            if "=" not in item:
                parser.error("--input must use LABEL=PATH")
            label, filename = item.split("=", 1)
            if label in inputs:
                parser.error(f"duplicate input label: {label}")
            inputs[label] = Path(filename)
        manifest = build_manifest(Path(__file__).resolve().parents[2], inputs, _read_metrics(args.metrics))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Manifest written: {args.output}")
        return 0
    differences = compare_manifests(json.loads(args.left.read_text(encoding="utf-8")), json.loads(args.right.read_text(encoding="utf-8")), args.tolerance)
    if differences:
        print("REPRODUCIBILITY CHECK FAILED")
        for difference in differences:
            print(f"- {difference}")
        return 1
    print("REPRODUCIBILITY CHECK PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
