"""Fixed-loopback Ollama connection; no proxy, redirects, tools or cloud models."""
from __future__ import annotations

import json
import hashlib
import asyncio
import httpx
from app.research.semantic_models import SemanticOutput, FactsOutput, InterpretationOutput, SemanticSettings, SYSTEM_PROMPT, PROMPT_VERSION, EXAMPLE_TEXT, EXAMPLE_OUTPUT
from app.research.taxonomy import INDUSTRIES, RUBRIC, TAXONOMY_VERSION

LOCAL_MODEL_URL = "http://127.0.0.1:11434"


def request_body(text,settings,stage):
    schema=FactsOutput if stage=='facts' else InterpretationOutput
    keys=('metadata','numbers') if stage=='facts' else ('companies','claims')
    task='문서의 발행 정보와 수치만 추출한다. metadata와 numbers를 반환한다.' if stage=='facts' else '기업명과 사업 연결을 companies에, 산업의 수요·이익·경쟁·장벽·정책·전망에 관한 판단을 claims에 빠짐없이 추출한다. 수요 증가 전망은 long_term_demand/positive, 공급 과잉 위험은 supply_competition_risk/negative다. 숫자만 따로 추출하는 과제가 아니다.'
    prompt={"taxonomy":[{"id":x["id"],"name":x["name"]} for x in INDUSTRIES],
                "dimensions":[{k:x[k] for k in ("dimension","name","positive","negative")} for x in RUBRIC],"task":task,"text":text}
    body={"model":settings.model,"stream":False,"format":schema.model_json_schema(),
          "messages":[{"role":"system","content":SYSTEM_PROMPT+'\n이번 과제: '+task},
                      {"role":"user","content":json.dumps({"text":EXAMPLE_TEXT},ensure_ascii=False)},
                      {"role":"assistant","content":json.dumps({k:EXAMPLE_OUTPUT[k] for k in keys},ensure_ascii=False)},
                      {"role":"user","content":json.dumps(prompt,ensure_ascii=False)}],
          "options":{"temperature":0,"seed":42,"num_ctx":8192,"num_predict":1800},"keep_alive":"2m"}
    if settings.cpu_only:
        body["options"]["num_gpu"]=0
    return body


def decode_output(payload,model,stage):
    if payload.get('done_reason')=='length':
        raise SemanticProviderError('model_output_truncated')
    if payload.get('model')!=model:
        raise SemanticProviderError('model_response_mismatch')
    schema=FactsOutput if stage=='facts' else InterpretationOutput
    return schema.model_validate_json(payload['message']['content']).model_dump()


class SemanticProviderError(RuntimeError):
    pass


class LocalSemanticProvider:
    def __init__(self, transport=None):
        self.transport=transport

    def models(self):
        try:
            with httpx.Client(base_url=LOCAL_MODEL_URL,trust_env=False,follow_redirects=False,timeout=5,transport=self.transport) as client:
                response=client.get("/api/tags")
                response.raise_for_status()
                payload=response.json()
            return [{"name":x["name"],"digest":x["digest"],"size":x.get("size",0)} for x in payload["models"]
                    if not x.get("remote_host") and not x.get("remote_model") and "cloud" not in x["name"].lower()]
        except (httpx.HTTPError,ValueError,KeyError) as exc:
            raise SemanticProviderError("local_model_unavailable") from exc

    def verify(self,settings: SemanticSettings):
        selected=next((x for x in self.models() if x["name"]==settings.model),None)
        if selected is None:
            raise SemanticProviderError("local_model_missing")
        if settings.model_digest and selected["digest"]!=settings.model_digest:
            raise SemanticProviderError("local_model_digest_changed")
        return selected

    def analyze(self,text: str,settings: SemanticSettings) -> dict:
        self.verify(settings)
        try:
            combined={}
            with httpx.Client(base_url=LOCAL_MODEL_URL,trust_env=False,follow_redirects=False,
                              timeout=settings.timeout_seconds,transport=self.transport) as client:
                for stage in ('facts','interpretation'):
                    response=client.post("/api/chat",json=request_body(text,settings,stage))
                    response.raise_for_status()
                    combined.update(decode_output(response.json(),settings.model,stage))
            return SemanticOutput.model_validate(combined).model_dump()
        except SemanticProviderError:
            raise
        except httpx.TimeoutException as exc:
            raise SemanticProviderError("local_model_timeout") from exc
        except (httpx.HTTPError,ValueError,KeyError) as exc:
            raise SemanticProviderError("invalid_model_output") from exc

    async def analyze_async(self,text: str,settings: SemanticSettings) -> dict:
        await asyncio.to_thread(self.verify,settings)
        try:
            combined={}
            async with httpx.AsyncClient(base_url=LOCAL_MODEL_URL,trust_env=False,follow_redirects=False,
                                         timeout=settings.timeout_seconds,transport=self.transport) as client:
                for stage in ('facts','interpretation'):
                    response=await client.post("/api/chat",json=request_body(text,settings,stage))
                    response.raise_for_status()
                    combined.update(decode_output(response.json(),settings.model,stage))
            return SemanticOutput.model_validate(combined).model_dump()
        except SemanticProviderError:
            raise
        except httpx.TimeoutException as exc:
            raise SemanticProviderError("local_model_timeout") from exc
        except (httpx.HTTPError,ValueError,KeyError) as exc:
            raise SemanticProviderError("invalid_model_output") from exc


def implementation_fingerprint():
    from pathlib import Path
    names=("semantic_models.py","semantic_provider.py","semantic_validation.py","semantic_report.py","taxonomy.py")
    return hashlib.sha256(b"".join((Path(__file__).with_name(name)).read_bytes() for name in names)).hexdigest()


def settings_fingerprint(settings: dict) -> str:
    return hashlib.sha256(json.dumps({"settings":settings,"prompt":PROMPT_VERSION,"taxonomy":TAXONOMY_VERSION,
                                      "implementation":implementation_fingerprint()},sort_keys=True).encode()).hexdigest()
