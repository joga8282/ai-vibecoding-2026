"""Versioned research vocabulary; these are research categories, not exchange codes."""
TAXONOMY_VERSION = "research-industries-v1"
RUBRIC_VERSION = "evidence-direction-v1"

INDUSTRIES = (
    {"id": "semiconductors", "name": "반도체", "aliases": ["반도체", "semiconductor", "semiconductors", "HBM", "DRAM", "NAND"]},
    {"id": "batteries", "name": "이차전지", "aliases": ["이차전지", "2차전지", "리튬이온", "lithium-ion"]},
    {"id": "automotive", "name": "자동차", "aliases": ["자동차", "전기차", "automotive"]},
    {"id": "biopharma", "name": "바이오·제약", "aliases": ["바이오", "제약", "신약", "biopharma"]},
    {"id": "robotics", "name": "로봇", "aliases": ["로봇", "robotics", "휴머노이드"]},
    {"id": "defense", "name": "방산", "aliases": ["방산", "방위산업", "방위 산업"]},
    {"id": "power_equipment", "name": "전력기기", "aliases": ["전력기기", "전력 기기", "변압기", "전력망"]},
    {"id": "shipbuilding", "name": "조선", "aliases": ["조선업", "조선 산업", "조선산업", "선박", "조선소"]},
)

RUBRIC = (
    {"dimension": "long_term_demand", "name": "장기 수요", "terms": ["수요", "demand"],
     "positive": "지속 가능한 수요 확대를 직접 뒷받침하는 근거", "negative": "구조적 수요 감소를 직접 뒷받침하는 근거"},
    {"dimension": "profit_conversion", "name": "이익 전환", "terms": ["이익", "수익성", "마진", "profit"],
     "positive": "매출이 이익·현금흐름으로 전환되는 개선 근거", "negative": "적자·원가 상승·현금흐름 악화 근거"},
    {"dimension": "supply_competition_risk", "name": "공급·경쟁", "terms": ["공급", "경쟁", "증설", "supply"],
     "positive": "공급 규율·경쟁 완화 근거", "negative": "공급 과잉·가격 경쟁 심화 근거"},
    {"dimension": "entry_barriers", "name": "진입 장벽", "terms": ["진입", "특허", "기술 장벽"],
     "positive": "지속 가능한 기술·인증·전환비용 장벽 근거", "negative": "장벽 약화·대체 기술 침투 근거"},
    {"dimension": "policy_dependence", "name": "정책 의존", "terms": ["정책", "보조금", "규제"],
     "positive": "정책 의존 감소·안정적 제도 근거", "negative": "보조금 의존·정책 불확실성 확대 근거"},
    {"dimension": "outlook_revision", "name": "전망 변경", "terms": ["전망", "상향", "하향", "outlook"],
     "positive": "동일 지표·기간의 이전 전망 대비 상향 근거", "negative": "동일 지표·기간의 이전 전망 대비 하향 근거"},
)

SCORE_ANCHORS = {
    "-2": "직접 근거와 강도·기간이 명시된 강한 부정",
    "-1": "직접 근거가 있는 부정", "0": "명시적 중립·혼재",
    "1": "직접 근거가 있는 긍정", "2": "직접 근거와 강도·기간이 명시된 강한 긍정",
    "missing": "근거 없음. 중립 0점으로 대체하지 않음",
}
