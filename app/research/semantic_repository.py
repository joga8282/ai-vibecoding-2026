"""Append-only automatic analysis runs, per-file progress and model-output cache."""
from __future__ import annotations
import asyncio
from contextlib import closing
import json
import sqlite3
import time
from uuid import uuid4
from app.research.folder_repository import _now


def initialize_semantic_schema(connection):
    connection.execute("CREATE TABLE IF NOT EXISTS research_semantic_runs (id TEXT PRIMARY KEY,batch_id TEXT NOT NULL,"
                       "request_key TEXT NOT NULL UNIQUE,config_json TEXT NOT NULL,config_hash TEXT NOT NULL,status TEXT NOT NULL,"
                       "ready_after REAL NOT NULL DEFAULT 0,error_code TEXT,report_json TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL)")
    connection.execute("CREATE TABLE IF NOT EXISTS research_semantic_files (run_id TEXT NOT NULL,file_id TEXT NOT NULL,"
                       "status TEXT NOT NULL,document_id TEXT,input_hash TEXT,completed_chunks INTEGER NOT NULL DEFAULT 0,"
                       "total_chunks INTEGER NOT NULL DEFAULT 0,result_json TEXT,error_code TEXT,PRIMARY KEY(run_id,file_id))")
    connection.execute("CREATE TABLE IF NOT EXISTS research_semantic_chunk_cache (cache_key TEXT PRIMARY KEY,output_json TEXT NOT NULL,created_at TEXT NOT NULL)")
    connection.execute("CREATE INDEX IF NOT EXISTS idx_semantic_work ON research_semantic_files(status,run_id)")
    connection.execute("UPDATE research_semantic_files SET status='waiting' WHERE status='running'")
    connection.execute("UPDATE research_semantic_runs SET status='queued' WHERE status='running'")
    connection.execute("INSERT OR IGNORE INTO research_schema_meta(key,value) VALUES('semantic_paused','0')")


class SemanticRepositoryMixin:
    async def semantic_settings(self,value=None):
        def access():
            with closing(sqlite3.connect(self.path,timeout=10)) as connection:
                with connection:
                    if value is not None:
                        connection.execute("INSERT INTO research_schema_meta(key,value) VALUES('semantic_settings',?) "
                                           "ON CONFLICT(key) DO UPDATE SET value=excluded.value",(json.dumps(value),))
                        connection.execute("INSERT INTO research_schema_meta(key,value) VALUES('semantic_settings_since',?) "
                                           "ON CONFLICT(key) DO UPDATE SET value=excluded.value",(_now(),))
                    row=connection.execute("SELECT value FROM research_schema_meta WHERE key='semantic_settings'").fetchone()
                return json.loads(row[0]) if row else None
        return await asyncio.to_thread(access)

    async def semantic_control(self,paused=None):
        def access():
            with closing(sqlite3.connect(self.path,timeout=10)) as connection:
                with connection:
                    if paused is not None:
                        connection.execute("INSERT INTO research_schema_meta(key,value) VALUES('semantic_paused',?) "
                                           "ON CONFLICT(key) DO UPDATE SET value=excluded.value",('1' if paused else '0',))
                    row=connection.execute("SELECT value FROM research_schema_meta WHERE key='semantic_paused'").fetchone()
                return {"paused":bool(row and row[0]=='1')}
        return await asyncio.to_thread(access)

    async def create_semantic_run(self,batch_id,key,config,config_hash):
        def create():
            with closing(sqlite3.connect(self.path,timeout=10)) as connection:
                connection.row_factory=sqlite3.Row
                with connection:
                    connection.execute("BEGIN IMMEDIATE")
                    old=connection.execute("SELECT * FROM research_semantic_runs WHERE request_key=?",(key,)).fetchone()
                    if old:
                        if old["batch_id"]!=batch_id or old["config_hash"]!=config_hash:
                            raise ValueError("semantic_request_conflict")
                        return old["id"],True
                    if not connection.execute("SELECT 1 FROM research_folder_batches WHERE id=?",(batch_id,)).fetchone():
                        raise ValueError("folder_batch_missing")
                    run_id=str(uuid4())
                    connection.execute("INSERT INTO research_semantic_runs (id,batch_id,request_key,config_json,config_hash,status,created_at,updated_at) "
                                       "VALUES (?,?,?,?,?,'queued',?,?)",(run_id,batch_id,key,json.dumps(config),config_hash,_now(),_now()))
                    connection.execute("INSERT INTO research_semantic_files(run_id,file_id,status) SELECT ?,id,'waiting' FROM research_folder_files WHERE batch_id=?",(run_id,batch_id))
                    return run_id,False
        return await asyncio.to_thread(create)

    async def list_semantic_runs(self,batch_id):
        return await self._folder_read("SELECT id,batch_id,status,error_code,created_at,updated_at FROM research_semantic_runs WHERE batch_id=? ORDER BY created_at DESC LIMIT 30",(batch_id,))

    async def get_semantic_run(self,run_id,include_results=True):
        def read():
            with closing(sqlite3.connect(self.path,timeout=10)) as connection:
                connection.row_factory=sqlite3.Row
                row=connection.execute("SELECT * FROM research_semantic_runs WHERE id=?",(run_id,)).fetchone()
                if row is None:
                    return None
                result=dict(row)
                result.pop("request_key")
                result["config"]=json.loads(result.pop("config_json"))
                raw_report=result.pop("report_json")
                result["report_ready"]=raw_report is not None
                result["report"]=json.loads(raw_report) if raw_report and include_results else None
                result["files"]=[dict(x) for x in connection.execute(
                    "SELECT s.*,f.relative_path FROM research_semantic_files s JOIN research_folder_files f ON f.id=s.file_id WHERE s.run_id=? ORDER BY f.relative_path",(run_id,))]
                for file in result["files"]:
                    raw=file.pop("result_json")
                    file["result"]=json.loads(raw) if raw and include_results else None
                paused=connection.execute("SELECT value FROM research_schema_meta WHERE key='semantic_paused'").fetchone()
                result["paused"]=bool(paused and paused[0]=='1')
                return result
        return await asyncio.to_thread(read)

    async def unscheduled_semantic_batches(self):
        saved=await self.semantic_settings()
        if not saved or not saved.get("enabled"):
            return []
        return await self._folder_read("SELECT b.id FROM research_folder_batches b WHERE b.created_at >= "
                                       "(SELECT value FROM research_schema_meta WHERE key='semantic_settings_since') "
                                       "AND b.status!='cancelled' AND NOT EXISTS (SELECT 1 FROM research_semantic_runs r WHERE r.batch_id=b.id) LIMIT 20")

    async def claim_semantic_file(self):
        def claim():
            with closing(sqlite3.connect(self.path,timeout=10)) as connection:
                connection.row_factory=sqlite3.Row
                with connection:
                    connection.execute("BEGIN IMMEDIATE")
                    paused=connection.execute("SELECT value FROM research_schema_meta WHERE key='semantic_paused'").fetchone()
                    if paused and paused[0]=='1':
                        return None
                    # Ingestion/extraction failures become per-file terminal results.
                    connection.execute("UPDATE research_semantic_files SET status='failed',error_code='source_extraction_failed' "
                                       "WHERE status='waiting' AND file_id IN (SELECT f.id FROM research_folder_files f LEFT JOIN research_documents d ON d.id=f.document_id "
                                       "WHERE f.status IN ('failed','cancelled') OR d.status IN ('failed','cancelled'))")
                    row=connection.execute("SELECT s.run_id,s.file_id,f.document_id,r.config_json,r.config_hash FROM research_semantic_files s "
                                           "JOIN research_semantic_runs r ON r.id=s.run_id JOIN research_folder_files f ON f.id=s.file_id "
                                           "JOIN research_documents d ON d.id=f.document_id WHERE s.status='waiting' "
                                           "AND r.status IN ('queued','running','waiting_model') AND r.ready_after<=? "
                                           "AND d.status IN ('extracted','needs_review') ORDER BY r.created_at,f.relative_path LIMIT 1",(time.time(),)).fetchone()
                    if not row:
                        return None
                    connection.execute("UPDATE research_semantic_files SET status='running',document_id=? WHERE run_id=? AND file_id=?",(row['document_id'],row['run_id'],row['file_id']))
                    connection.execute("UPDATE research_semantic_runs SET status='running',error_code=NULL,updated_at=? WHERE id=?",(_now(),row['run_id']))
                    return dict(row)
        return await asyncio.to_thread(claim)

    async def semantic_progress(self,run_id,file_id,done,total,input_hash):
        def save():
            with closing(sqlite3.connect(self.path,timeout=10)) as connection:
                with connection:
                    connection.execute("UPDATE research_semantic_files SET completed_chunks=?,total_chunks=?,input_hash=? WHERE run_id=? AND file_id=? AND status='running'",(done,total,input_hash,run_id,file_id))
                    connection.execute("UPDATE research_semantic_runs SET updated_at=? WHERE id=?",(_now(),run_id))
        await asyncio.to_thread(save)

    async def semantic_cached_output(self,key,value=None):
        def access():
            with closing(sqlite3.connect(self.path,timeout=10)) as connection:
                with connection:
                    if value is not None:
                        connection.execute("INSERT OR IGNORE INTO research_semantic_chunk_cache VALUES (?,?,?)",(key,json.dumps(value,ensure_ascii=False),_now()))
                    row=connection.execute("SELECT output_json FROM research_semantic_chunk_cache WHERE cache_key=?",(key,)).fetchone()
                return json.loads(row[0]) if row else None
        return await asyncio.to_thread(access)

    async def finish_semantic_file(self,run_id,file_id,status,result=None,error=None,wait_model=False):
        def finish():
            with closing(sqlite3.connect(self.path,timeout=10)) as connection:
                with connection:
                    connection.execute("BEGIN IMMEDIATE")
                    connection.execute("UPDATE research_semantic_files SET status=?,result_json=?,error_code=? WHERE run_id=? AND file_id=?",
                                       (status,json.dumps(result,ensure_ascii=False) if result is not None else None,error,run_id,file_id))
                    connection.execute("UPDATE research_semantic_runs SET status=?,error_code=?,ready_after=?,updated_at=? WHERE id=? AND report_json IS NULL",
                                       ('waiting_model' if wait_model else 'running',error,time.time()+30 if wait_model else 0,_now(),run_id))
        await asyncio.to_thread(finish)

    async def semantic_runs_to_finalize(self):
        return await self._folder_read("SELECT r.id FROM research_semantic_runs r WHERE r.report_json IS NULL "
                                       "AND NOT EXISTS (SELECT 1 FROM research_semantic_files s WHERE s.run_id=r.id AND s.status IN ('waiting','running'))")

    async def save_semantic_report(self,run_id,report,status):
        def save():
            with closing(sqlite3.connect(self.path,timeout=10)) as connection:
                with connection:
                    connection.execute("UPDATE research_semantic_runs SET report_json=?,status=?,error_code=NULL,updated_at=? WHERE id=? AND report_json IS NULL",
                                       (json.dumps(report,ensure_ascii=False),status,_now(),run_id))
        await asyncio.to_thread(save)
