"""Chunking and deterministic source checks; no claim of semantic truth."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
from app.research.semantic_models import SemanticOutput
from app.research.taxonomy import INDUSTRIES


def normalize(text):
    chars, offsets=[],[]
    for index,char in enumerate(text):
        if char.isspace():
            if chars and chars[-1]!=" ":
                chars.append(" ");offsets.append(index)
        else:
            chars.append(char);offsets.append(index)
    if chars and chars[-1]==" ":
        chars.pop();offsets.pop()
    return "".join(chars),offsets


def make_chunks(document: dict,evidence: list[dict],limit: int) -> tuple[list[dict],dict]:
    chunks=[]
    stats={"empty_pages":0,"rejected_pages":0,"ocr_unreviewed_pages":0}
    for page in evidence:
        if page["review_status"]=="rejected":
            stats["rejected_pages"]+=1
            continue
        ocr=page["validation_status"] in {"ocr_extracted","ocr_required"} and page["review_status"]!="verified"
        stats["ocr_unreviewed_pages"]+=int(ocr)
        layers=[("reviewed_text" if page["review_version"] else "native_or_ocr",page["current_text"])]
        layout=json.loads(page.get("layout_json") or "{}")
        if layout.get("supplementary_text") and not page["review_version"]:
            layers.append(("pdfium_supplement",layout["supplementary_text"]))
        if not any(text.strip() for _,text in layers):
            stats["empty_pages"]+=1
        for layer,raw in layers:
            normalized,offsets=normalize(raw)
            start=0
            while start<len(normalized):
                end=min(start+limit,len(normalized))
                if end<len(normalized):
                    boundary=normalized.rfind(" ",start+limit//2,end)
                    if boundary>start:
                        end=boundary
                chunks.append({"document_id":document["id"],"evidence_id":page["id"],"page":page["page"],"layer":layer,
                               "text":normalized[start:end],"raw":raw,"offsets":offsets[start:end],"ocr_unreviewed":ocr})
                if len(chunks)>2000:
                    raise ValueError("document_chunk_limit_exceeded")
                if end==len(normalized):
                    break
                start=max(start+1,end-150)
    return chunks,stats


def _citation(quote,chunk):
    needle,_=normalize(quote)
    if not needle or chunk["text"].count(needle)!=1:
        raise ValueError("quote_missing_or_ambiguous")
    index=chunk["text"].index(needle)
    start=chunk["offsets"][index]
    end=chunk["offsets"][index+len(needle)-1]+1
    return {"document_id":chunk["document_id"],"evidence_id":chunk["evidence_id"],"page":chunk["page"],"layer":chunk["layer"],
            "start":start,"end":end,"quote":chunk["raw"][start:end],"human_verified":False,
            "check":"source_matched","ocr_unreviewed":chunk["ocr_unreviewed"]}


def _contains(value,quote):
    return normalize(value)[0] in normalize(quote)[0]


def _date_supported(value,quote):
    try:
        day=date.fromisoformat(value)
    except ValueError:
        return False
    patterns=[rf"{day.year}[-./]\s*0?{day.month}[-./]\s*0?{day.day}(?!\d)",
              rf"{day.year}\s*년\s*0?{day.month}\s*월\s*0?{day.day}\s*일"]
    return any(re.search(pattern,quote) for pattern in patterns)


def validate_output(output: dict,chunk: dict) -> dict:
    parsed=SemanticOutput.model_validate(output)
    accepted={key:[] for key in ("metadata","companies","numbers","claims")}
    rejected=[]
    industries={x["id"] for x in INDUSTRIES}
    for kind in accepted:
        for model in getattr(parsed,kind):
            item=model.model_dump()
            try:
                citation=_citation(item["quote"],chunk)
                if kind=="metadata":
                    if item["field"]=="published_date":
                        if not _date_supported(item["value"],item["quote"]):
                            raise ValueError("date_not_supported_by_quote")
                    elif not _contains(item["value"],item["quote"]):
                        raise ValueError("metadata_not_in_quote")
                elif kind=="companies":
                    if not _contains(item["name"],item["quote"]):
                        raise ValueError("company_not_in_quote")
                    if item["symbol"] and not re.search(r"(?<!\d)"+item["symbol"]+r"(?!\d)",item["quote"]):
                        raise ValueError("symbol_not_in_quote")
                    if not set(item["industry_ids"])<=industries:
                        raise ValueError("unknown_industry")
                elif kind=="numbers":
                    raw=item["raw_value"].strip()
                    if raw.endswith(item["unit"]):
                        raw=raw[:-len(item["unit"])].strip()
                    elif item["unit"] in {"$","USD","KRW","₩"} and raw.startswith(item["unit"]):
                        raw=raw[len(item["unit"]):].strip()
                    if not re.fullmatch(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?",raw):
                        raise ValueError("unsupported_number_format")
                    item["raw_value"]=raw
                    if not re.search(r"(?<![\d.,])"+re.escape(raw)+r"(?![\d.,])",item["quote"]):
                        raise ValueError("number_not_in_quote")
                    if not _contains(item["unit"],item["quote"]):
                        raise ValueError("unit_not_in_quote")
                    value_unit=re.escape(item["raw_value"])+r"\s*"+re.escape(item["unit"])
                    prefix_unit=re.escape(item["unit"])+r"\s*"+re.escape(item["raw_value"])
                    if not re.search(value_unit,item["quote"]) and not (item["unit"] in {"$","USD","KRW","₩"} and re.search(prefix_unit,item["quote"])):
                        raise ValueError("number_unit_not_linked")
                    if item["period"] and not _contains(item["period"],item["quote"]):
                        raise ValueError("period_not_in_quote")
                    item["value"]=str(Decimal(item["raw_value"].replace(",","")))
                elif item["industry_id"] not in industries:
                    raise ValueError("unknown_industry")
                if kind=="claims" and item["period"] and not _contains(item["period"],item["quote"]):
                    raise ValueError("period_not_in_quote")
                item["citation"]=citation
                item["score_eligible"]=kind=="claims" and not chunk["ocr_unreviewed"]
                accepted[kind].append(item)
            except (ValueError,InvalidOperation) as exc:
                rejected.append({"kind":kind,"reason":str(exc),"page":chunk["page"]})
    return {"accepted":accepted,"rejected":rejected}


def chunk_key(chunk,config_hash):
    return hashlib.sha256(json.dumps({"text":chunk["text"],"config":config_hash},sort_keys=True,ensure_ascii=False).encode()).hexdigest()
