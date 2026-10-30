"""Install the pinned portable Ollama runtime and a local research model.

Official runtime SHA-256 is from the GitHub release asset metadata. No .env,
account database, system environment settings or remote document API is used.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
import urllib.request
from urllib.error import URLError
import zipfile

VERSION = "v0.40.13"
ARCHIVE_SHA256 = "7afa38624fa62ee5d8293422d0ab084c1bb4603134c7f4dafce11a033b57cc19"
DOWNLOAD_URL = f"https://github.com/ollama/ollama/releases/download/{VERSION}/ollama-windows-amd64.zip"
ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / ".tools" / "research-ollama"
INSTALL = TOOLS / VERSION
LOCAL = "http://127.0.0.1:11434"


def local_request(path, payload=None, timeout=10):
    request = urllib.request.Request(LOCAL+path, data=None if payload is None else json.dumps(payload).encode(),
                                     headers={"Content-Type":"application/json"})
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request,timeout=timeout)


def install_runtime():
    manifest=INSTALL/"install-manifest.json"
    if manifest.exists() and (INSTALL/"ollama.exe").is_file():
        metadata=json.loads(manifest.read_text(encoding="utf-8"))
        if metadata.get("archive_sha256") != ARCHIVE_SHA256:
            raise RuntimeError("Existing runtime manifest differs; left unchanged.")
        return
    if INSTALL.exists():
        raise RuntimeError("Incomplete runtime directory exists; inspect it before retrying.")
    TOOLS.mkdir(parents=True,exist_ok=True)
    archive=TOOLS/f"ollama-{VERSION}.zip"
    if not archive.exists():
        temporary=archive.with_suffix(".zip.part")
        request=urllib.request.Request(DOWNLOAD_URL,headers={"User-Agent":"local-research-setup"})
        digest=hashlib.sha256()
        downloaded=0
        report_at=0
        with urllib.request.urlopen(request,timeout=60) as incoming,temporary.open("wb") as outgoing:
            while chunk:=incoming.read(4*1024*1024):
                outgoing.write(chunk);digest.update(chunk);downloaded+=len(chunk)
                if downloaded-report_at>=128*1024*1024:
                    print(f"Runtime download: {downloaded//(1024*1024)} MiB",flush=True);report_at=downloaded
        if digest.hexdigest()!=ARCHIVE_SHA256:
            raise RuntimeError("Runtime archive checksum mismatch; not installed.")
        temporary.replace(archive)
    if hashlib.file_digest(archive.open("rb"),"sha256").hexdigest()!=ARCHIVE_SHA256:
        raise RuntimeError("Stored runtime archive checksum mismatch.")
    with zipfile.ZipFile(archive) as bundle:
        for member in bundle.infolist():
            if not (INSTALL/member.filename).resolve().is_relative_to(INSTALL.resolve()):
                raise RuntimeError("Unsafe archive member.")
        INSTALL.mkdir()
        bundle.extractall(INSTALL)
    manifest.write_text(json.dumps({"version":VERSION,"archive_sha256":ARCHIVE_SHA256,"source":DOWNLOAD_URL},indent=2)+"\n",encoding="utf-8")
    print("Portable runtime checksum verified and installed.",flush=True)


def serve():
    try:
        with local_request("/api/version") as response:
            json.load(response)
        return
    except URLError:
        pass
    executable=INSTALL/"ollama.exe"
    if not executable.is_file():
        raise RuntimeError("Portable Ollama is missing. Run setup without --serve-only first.")
    env=dict(os.environ,OLLAMA_HOST="127.0.0.1:11434",OLLAMA_MODELS=str(TOOLS/"models"),
             OLLAMA_NO_CLOUD="1",OLLAMA_NUM_PARALLEL="1",OLLAMA_MAX_LOADED_MODELS="1",OLLAMA_CONTEXT_LENGTH="4096")
    with (TOOLS/"server.log").open("ab") as log:
        child=subprocess.Popen([str(executable),"serve"],cwd=INSTALL,env=env,stdout=log,stderr=log,
                               creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    for _ in range(30):
        try:
            with local_request("/api/version") as response:
                json.load(response)
            print(f"Local-only model server ready (PID {child.pid}).",flush=True)
            return
        except URLError:
            if child.poll() is not None:
                raise RuntimeError("Local model server exited; inspect .tools/research-ollama/server.log")
            time.sleep(0.5)
    raise RuntimeError("Local model server did not become ready.")


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--model",default="qwen3:4b-instruct-2507-q4_K_M")
    parser.add_argument("--serve-only",action="store_true")
    args=parser.parse_args()
    if not args.serve_only:
        if args.model.endswith(":cloud"):
            raise RuntimeError("Cloud models are not permitted.")
        install_runtime()
    serve()
    if not args.serve_only:
        with local_request("/api/pull",{"model":args.model,"stream":True},timeout=3600) as response:
            previous=None
            for line in response:
                item=json.loads(line)
                if "error" in item:
                    raise RuntimeError(item["error"])
                status=item.get("status","")
                if "total" in item and item["total"]:
                    status+=f" {int(item.get('completed',0)*100/item['total'])//10*10}%"
                if status!=previous:
                    print(status,flush=True);previous=status
        with local_request("/api/tags") as response:
            models=json.load(response)["models"]
        selected=next(x for x in models if x["name"]==args.model)
        if selected.get("remote_host") or selected.get("remote_model"):
            raise RuntimeError("The selected model is remote, not local.")
        (TOOLS/"model-manifest.json").write_text(json.dumps({"model":selected["name"],"digest":selected["digest"],"runtime_version":VERSION},indent=2)+"\n",encoding="utf-8")
        print(json.dumps({"ready":True,"model":selected["name"],"digest":selected["digest"]}),flush=True)


if __name__=="__main__":
    main()
