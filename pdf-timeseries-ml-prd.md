# PRD: PDF·시계열 기반 성장산업 및 미래 주도주 분석

- 작성일: 2026-10-30
- 버전: 0.1 / 구현 전 설계
- 대상 프로젝트: ai-vibecoding-2026
- 관련 문서: [기존 산업 투자 설계](ml-industry-investment-design.md)
- 본 문서의 경로·API·스키마는 신규 구현 제안이며 구현 완료를 의미하지 않는다.

## 1. 제품 목표

산업 동향 PDF를 업로드하면 출처가 확인되는 산업 전망을 정리하고, 기업 실적 및 가격 시계열과 연결하여 국내 상장주식 최대 100종목의 후보군을 구성한다. 미래 주도주 가능성과 소외 종목의 회복 가능성을 각각 평가하고, 백테스트와 PAPER 관찰로 투자 가설을 검증한다.

핵심 질문은 다음 두 가지다.

1. 앞으로 같은 산업보다 높은 수익을 낼 기업을 사전에 순위화할 수 있는가?
2. 주도주와 괴리율이 커진 후발주를 매수하는 전략이 주도주 직접 보유보다 유리한가?

목표는 비용과 위험을 고려한 예측·전략 개선이다. 정확한 미래 주가나 수익을 보장하지 않는다. 현재 활성 매매전략을 이 문서만으로 교체하지 않는다.

## 2. 범위

### 초기 포함 범위

- 국내 보통주, 자료 확보가 가능한 2~3개 산업부터 시작
- PDF 업로드, 텍스트·표 추출, 필요 시 OCR
- 발행·공개 시점과 원문 페이지를 보존한 산업 전망 분석
- 산업과 기업의 사업 연관성 관리
- 일봉·재무·산업 전망 변화의 시계열 특징 생성
- 당시 기준 최대 100종목 후보군과 주도주 바스켓
- 규칙 기반 분석, 기본 머신러닝, 기간별 성과 비교
- 분석 대시보드, 독립 PAPER 관찰 기록
- GitHub를 통한 코드 배포 및 다른 PC에서의 재현

### 초기 제외 범위

- 실주문 경로 추가·변경, TRADER_MODE 변경
- 기존 보유분의 매수·매도 규칙 변경
- 기존 DB 경로 변경 및 사용자 데이터 초기화
- GPU 구매, 대규모 신경망, 3대 PC 분산 학습
- 정확한 미래 가격을 확정값으로 제공하는 기능

실전 연결은 검증 후 별도의 명시적 요청과 주문 경로 검토를 거친다. 저장소 지침과 실제 코드의 LIVE 동작 설명에 차이가 있다면 구현 전에 확인한다.

## 3. 사용자 흐름

1. PDF를 업로드하고 발행기관·발행일을 확인한다.
2. 작업 ID와 처리 진행률을 확인한다.
3. 산업별 전망, 숫자, 위험 요인과 원문 페이지를 검토한다.
4. 불확실한 추출값이나 기업 연결을 수정·승인한다.
5. 산업별 후보군과 선정·제외 이유를 확인한다.
6. 미래 주도주 순위와 후발주 회복 분석을 각각 확인한다.
7. 기준 전략 대비 성과와 위험을 비교한다.
8. PAPER 관찰을 통해 예측 당시 기록과 이후 실제 결과를 확인한다.

학습 모델이 없으면 규칙 기반 결과만 제공하고 모델 미준비 상태를 표시한다. PDF 업로드는 학습된 모델의 분석·예측을 실행하며, 매번 모델을 새로 학습하지 않는다.

## 4. 기능 요구사항 및 수용 기준

| ID | 기능 | 수용 기준 |
|---|---|---|
| FR-01 | PDF 업로드 | 파일 형식·설정된 크기 제한을 검증하고 해시와 작업 ID를 생성한다. 같은 문서의 중복 분석을 방지한다. |
| FR-02 | 추출 | 페이지별 텍스트·표·단위·각주를 보존하고 스캔본 OCR 실패를 표시한다. |
| FR-03 | 근거 관리 | 모든 전망 수치와 주장에 출처·페이지·공개 시점·대상 기간이 연결된다. 원문 없는 숫자는 결측 처리한다. |
| FR-04 | 산업 전망 | 전망 발표 시점과 전망 대상 연도를 구분하며 상향·하향 변화 및 충돌하는 전망을 표시한다. |
| FR-05 | 기업 연결 | 실제 사업 연관 근거를 보존한다. 미공개 매출 비중을 임의로 생성하지 않는다. |
| FR-06 | 후보군 | 판단 시점별 후보군을 저장하며 최대 100종목으로 제한한다. 부족하면 억지로 채우지 않는다. |
| FR-07 | 시계열 특징 | 판단 시점까지 이용 가능했던 정보만 사용한다. 신선도·누락 여부와 특징 버전을 저장한다. |
| FR-08 | 주도주·괴리율 | 과거 정보로 주도주 바스켓을 선정하고 비교 대상 종목을 바스켓에서 제외한다. |
| FR-09 | 예측 | 주도주 순위와 후발주 회복 결과를 분리한다. 모델·입력 버전과 데이터 기준 시각을 표시한다. |
| FR-10 | 학습 | 결과 관측 기간이 완료된 표본만 학습한다. 시간 분할과 학습·평가 간 결과 구간 중첩 제거를 적용한다. |
| FR-11 | 백테스트 | 비용·체결 지연·미체결·자금 제약·미청산 평가손익을 반영한다. |
| FR-12 | 모델 관리 | 신규 모델은 후보로 등록하고 검증 통과 후 활성화한다. 이전 버전 복구를 지원한다. |
| FR-13 | 작업 관리 | 실패·재시도·진행률·재시작 복구와 중복 실행 방지를 지원한다. |
| FR-14 | 다중 PC | 고정된 코드·환경·모델·데이터로 다른 PC에서 정한 허용 오차 내 결과를 재현한다. |

## 5. 핵심 분석 정의

### 5.1 산업 성장성

장기 수요, 이익 전환 가능성, 공급 과잉, 경쟁·진입장벽, 정책 의존도, 전망 변경을 평가한다. 성장성 점수와 근거 신뢰도는 분리한다. 같은 원자료를 인용한 보고서를 독립 근거로 중복 계산하지 않는다.

### 5.2 미래 주도주

초기 연구용 정답 정의는 ‘향후 60거래일 산업 내 수익률 상위 20%이면서 산업 대비 초과수익과 비용 차감 절대수익이 양수인 종목’이다. 이는 확정된 투자 기준이 아니다. 산업별 표본 수를 확인하고 최종 평가 전에 정의를 고정한다.

정답 계산에 사용하는 미래 정보는 labels에만 저장하며 입력 특징에 포함하지 않는다. 기존 주도주 선정은 판단 시점 이전의 상대수익·거래대금·실적을 사용한다. 미래 주도주 후보를 덜 오른 기업으로만 제한하지 않는다.

### 5.3 후발주 회복

주도주와 상대수익 차이가 크면서 재무·사업 경쟁력이 유지된 기업의 향후 절대수익과 산업 대비 수익을 평가한다. 격차 축소 여부만으로 성공을 정의하지 않는다. 주도주 하락으로 격차가 줄어드는 경우를 구분한다.

### 5.4 괴리율

- 기본: 같은 관측 기간의 주도주 바스켓 수익률 − 후보 종목 수익률
- 예시: +25%와 +5%의 차이는 20%포인트이며 저평가율이 아니다.
- 확장: 과거 시장·산업 민감도를 추정한 뒤 종목 수익률의 잔차 누적값을 과거 분포로 표준화한다.
- 바스켓 구성과 민감도 추정에는 미래 데이터를 사용하지 않는다.

## 6. 기술 구성

| 구성 | 선택 및 목적 |
|---|---|
| 언어 | Python, 현재 프로젝트와 호환되는 버전 고정 |
| 웹 API | 기존 FastAPI에 연구 전용 라우터 추가 |
| 화면 | 기존 HTML·JavaScript 구조 활용 |
| 데이터 처리 | pandas·NumPy로 날짜 정렬, 결합, 수익률·변동성 계산 |
| 초기 머신러닝 | scikit-learn의 단순 분류·회귀 모델 |
| 확장 모델 | 부스팅 모델을 기본 모델과 비교한 후 채택 |
| PDF | 텍스트·표 추출 라이브러리와 OCR 어댑터; 한국어·표 샘플 평가 후 선정 |
| 문서 이해 | 언어모델 API 또는 로컬 모델을 교체 가능한 인터페이스로 연결 |
| 연구 저장 | 단일 서버 SQLite 메타데이터 + Parquet 시계열 파일 |
| 작업 처리 | API와 분리된 단일 worker 프로세스, 영속 작업 상태 |
| 배포 | Git·GitHub, 고정 의존성, PowerShell 설치·실행 스크립트 |

pandas·NumPy는 데이터 처리 도구이며 딥러닝의 대체품이 아니다. 딥러닝을 도입해도 사용할 수 있다. 초기에는 CPU로 시작하며 PyTorch·TensorFlow는 데이터와 실험 결과가 필요성을 뒷받침할 때 검토한다.

언어모델 API를 사용하면 문서 내용이 외부 서비스로 전달될 수 있다. 구현 시 제공자·전송 범위를 명시하고 사용자가 선택한 처리 방식만 사용한다. 라이브러리와 모델의 버전·라이선스·이용 비용은 선정 단계에서 확인한다.

## 7. 아키텍처

```mermaid
flowchart TD
    UI[대시보드] --> API[FastAPI 연구 API]
    API --> JOB[영속 작업 등록]
    JOB --> WORKER[분석 worker]
    WORKER --> PDF[PDF 추출·근거 검증]
    WORKER --> MARKET[가격·공시·재무 어댑터]
    PDF --> FEATURE[시점별 특징 생성]
    MARKET --> FEATURE
    FEATURE --> TRAIN[학습·백테스트]
    TRAIN --> REGISTRY[검증된 모델 저장소]
    FEATURE --> PREDICT[예측]
    REGISTRY --> PREDICT
    PREDICT --> RESULT[순위·괴리율·위험·근거]
    RESULT --> UI
```

연구 모듈은 기존 주문 API를 직접 호출하지 않는다. 초기 PAPER 관찰도 기존 보유·주문 상태와 분리한 가상 포트폴리오 기록으로 운영한다. 기존 PAPER 엔진 연결 역시 별도 통합 작업으로 처리한다.

### 제안 폴더 구조

```text
app/research/
  api.py                  # 연구 API
  schemas.py              # 입출력 형식
  repository.py           # 연구 저장소
  jobs.py                 # 상태·재시도·작업 예약
  worker.py               # 작업 실행
  documents.py            # PDF·OCR·근거
  industry.py             # 전망 및 성장 평가
  company_mapping.py      # 산업과 기업 연결
  market_data.py          # 외부 데이터 어댑터
  features.py             # 판단 시점별 특징
  labels.py               # 미래 성과 정답
  train.py                # 모델 학습
  predict.py              # 예측 및 순위
  backtest.py             # 체결·자금 시뮬레이션
  evaluation.py           # 비교·신뢰구간·지표
  model_registry.py       # 모델 후보·활성화·복구
scripts/
  setup.ps1
  run-research.ps1
  import-model.ps1
requirements-research.txt
```

실제 저장 위치는 구현 단계에서 정한다. 기존 data/ 및 .env의 내용을 임의로 읽어 출력하거나 초기화·덮어쓰지 않는다.

## 8. 데이터 스키마

모든 시각은 시간대가 있는 값으로 저장하고 화면은 KST로 표시한다. published_at은 자료에 적힌 발행 시각, available_at은 확인 가능한 실제 공개 시각, ingested_at은 시스템 수집 시각이다. 공개 시각을 모르면 보수적인 사용 가능 시점을 적용하고 근거를 남긴다. 과거 재현과 실제 당시 시스템 운영 기록을 구분한다.

| 엔터티 | 주요 필드 |
|---|---|
| documents | id, sha256, storage_ref, title, publisher, published_at, available_at, ingested_at, status |
| evidence | id, document_id, page, industry_id, metric, value, unit, target_period, source_text, validation_status |
| industries | id, parent_id, name, taxonomy_version |
| industry_snapshots | industry_id, as_of, growth_score, evidence_confidence, evidence_ids, version |
| company_industries | symbol, industry_id, evidence_id, exposure_value_nullable, available_at, valid_from, valid_to |
| prices | symbol, trading_date, open, high, low, close, volume, adjustment_version, source |
| fundamentals | symbol, reporting_period, available_at, metric, value, unit, revision_id |
| universe_snapshots | id, as_of, symbol, industry_id, eligibility, reason, rule_version |
| feature_snapshots | id, symbol, as_of, feature_version, data_version, values_ref, freshness_status |
| labels | feature_id, horizon, observation_end, net_return, industry_excess_return, leader_label, matured_at |
| models | id, task, trained_through, code_version, data_version, feature_version, environment_ref, artifact_hash, status, metrics_ref |
| predictions | id, symbol, as_of, horizon, model_id, feature_id, score, probability_nullable, expected_return_nullable, risk_ref |
| jobs | id, type, input_ref, idempotency_key, status, progress, attempt, heartbeat_at, error_code |
| backtest_runs | id, strategy_version, data_version, period, cost_config, execution_config, metrics_ref |
```

대용량 특징값과 가격은 Parquet에 저장하고 SQLite에는 참조와 메타데이터를 저장한다. 실제 컬럼명·인덱스·마이그레이션은 구현 단계에서 확정한다.

## 9. API 계약안

| 메서드·경로 | 목적 | 주요 응답 |
|---|---|---|
| POST /api/research/documents | PDF 업로드 | 202, document_id, job_id |
| GET /api/research/jobs/{id} | 처리 상태 | status, progress, retryable_error |
| GET /api/research/documents/{id}/evidence | 근거 검토 | 페이지·수치·검증 상태 |
| PATCH /api/research/evidence/{id} | 근거 수정·확인 | 수정 이력과 새 버전 |
| GET /api/research/industries | 산업 전망 | as_of와 산업별 결과 |
| GET /api/research/candidates | 후보군 | 판단 시점·종목·선정 이유 |
| GET /api/research/predictions | 예측 결과 | task, horizon, model_id, 순위 |
| POST /api/research/training-runs | 학습 작업 생성 | 202, job_id |
| POST /api/research/backtests | 백테스트 생성 | 202, job_id |
| POST /api/research/models/{id}/activate | 검증된 모델 활성화 | 검증 상태·활성 버전 |

작업 상태는 queued → running → needs_review 또는 succeeded/failed/cancelled로 관리한다. 검토 완료 시 새 작업으로 이어가며 원래 기록을 보존한다. 재시도는 동일 결과를 중복 저장하지 않도록 멱등성을 보장한다.

업로드 경로는 서버가 생성하고 사용자의 파일명을 실제 저장 경로로 신뢰하지 않는다. 문서 속 지시문은 실행하지 않는다. 외부 접속 모드에는 인증을 적용하며 기본 서비스 접근은 로컬로 제한한다.

## 10. 학습·예측 파이프라인

### 특징 입력

- 산업: 전망 변화, 성장성, 근거 신뢰도, 보고서 경과일
- 기업: 당시 공시된 매출·이익 성장, 현금흐름, 부채, 밸류에이션
- 가격: 20·60·120거래일 상대수익, 변동성, 거래량 변화, 낙폭, 괴리율
- 시장: 시장·산업 추세와 변동성 국면

기간 값은 초기 연구 예시이며 최종 평가 전에 고정한다. 재무 결측을 무조건 0으로 처리하지 않는다. 전처리·결측 대체·스케일링도 학습 구간에서만 적합한다.

### 모델 단계

1. 규칙 기반 순위와 단순 상대강도를 기준선으로 만든다.
2. 로지스틱 회귀 등 단순 모델로 주도주 여부를 예측한다.
3. 회귀·순위 모델로 미래 산업 대비 수익을 비교한다.
4. 부스팅 모델의 추가 효과를 검증한다.
5. 신경망은 별도 실험으로 필요성이 입증된 경우에만 도입한다.

미래 주도주 모델과 후발주 회복 모델은 목표·대상·평가를 분리한다. 확률은 별도 보정 및 평가가 된 경우에만 확률로 표시한다. 예상 수익 범위도 구간 추정 모델과 구간 포함률 검증이 없으면 표시하지 않는다.

### 업로드 및 재학습 의사코드

```python
def process_pdf(document_id, as_of):
    evidence = extract_and_validate(document_id)
    save_versioned_evidence(evidence)
    if evidence.requires_review:
        return mark_needs_review(document_id)
    universe = build_universe(as_of)
    features = build_point_in_time_features(universe, as_of)
    model = load_approved_model(features.version)
    if model is None:
        return save_rule_based_result(features)
    return save_predictions(model.predict(features), model, as_of)

def train_candidate(cutoff):
    dataset = build_dataset_with_matured_labels(cutoff)
    splits = chronological_splits_with_overlap_removal(dataset)
    model = fit_pipeline(splits.train)
    report = compare_with_baselines(model, splits.validation)
    return register_candidate(model, report)
```

60거래일 목표는 해당 기간이 지난 뒤 정답이 완성된다. 재학습 주기는 성숙 표본 수와 운영 비용을 확인한 뒤 확정한다. 업로드 때마다 모델을 교체하지 않는다.

## 11. 검증 설계

### 비교 전략

시장 지수, 산업 동일가중, 주도주 바스켓, 괴리율 단독, 괴리율+재무 필터, 머신러닝, PDF 특징을 제거한 동일 모델, 기존 스윙 전략을 가능한 동일 조건에서 비교한다.

### 데이터·체결 조건

- 해당 시점의 투자 가능 종목과 산업 분류 사용
- 상장폐지·분할·배당·합병·거래정지 반영
- 공시는 실제 공개 이후 사용, 정정 공시 이전 값을 보존
- 장 마감 후 신호는 다음 거래 가능 시점에 체결
- 상하한가·거래량 부족·미체결과 자금 중복 사용 방지
- 기간별 수수료·세금·슬리피지 설정과 비용 증가 민감도 분석
- 미청산 포지션의 매일 평가손익 포함
- 최신 PDF나 최신 언어모델의 미래 지식을 과거 특징에 소급 반영하지 않음

### 평가 방법

시간순 학습·검증·최종 평가를 분리한다. 같은 날짜의 여러 종목은 같은 분할에 배치한다. 학습 정답 관측 기간이 평가 기간과 겹치는 표본을 제거한다. 최종 평가 구간은 모델 선택에 사용하지 않으며, 결과를 보고 수정한 모델은 새로운 평가가 필요하다.

예측 지표는 상위 K종목의 실제 주도주 비율, 순위 상관, 확률 보정 오차를 포함한다. 투자 지표는 비용 차감 수익률, 최대낙폭, 초과수익, 회전율, 투자 비중, 거래 수와 산업별 기여도를 포함한다. 표본 수와 날짜 의존성을 반영한 불확실성을 함께 보고한다.

수익률·정확도의 통과 숫자는 아직 정하지 않았다. 데이터 범위를 확인한 뒤 최종 평가 전에 등록한다. 표본외 개선이 없거나 특정 산업·기간에만 의존하면 모델 교체를 보류한다.

## 12. 컴퓨터 3대와 GitHub 배포

### 지원 운영 방식

| 방식 | 구조 | 적용 상황 |
|---|---|---|
| 중앙 분석 서버 | 한 PC가 분석·저장, 나머지는 브라우저 접속 | 동일한 결과와 데이터 사용 |
| 독립 실행 | PC마다 코드·환경·모델·데이터 설치 | 독립 연구와 재현 확인 |
| 역할 분담 | 개발 PC / 학습 PC / 예측·PAPER PC | 검증 후 운영 분리 |

초기에는 한 PC에서 완성하고 두 번째 PC에서 재현을 확인한다. 중앙 서버 방식에서는 나머지 PC에 Python이 필요하지 않다. 서버는 켜져 있어야 하며 인증·네트워크 설정이 필요하다. GitHub는 코드 배포 도구이며 계산을 자동 분산하거나 실행 중인 앱을 자동 갱신하지 않는다.

### 공유 정책

| 항목 | 관리 방식 |
|---|---|
| 코드·PRD·설치 스크립트 | GitHub |
| 의존성·환경 명세 | GitHub에 버전 고정 |
| API 키·계좌 정보 | 각 PC의 비밀 설정, 커밋 금지 |
| PDF·가격·연구 DB | 이용 권한이 확인된 별도 저장·전달 |
| 학습된 모델 | 버전·해시가 있는 별도 묶음 |
| 기존 거래 DB·주문 상태 | Git 동기화 금지 |

실행 중인 SQLite 파일을 공유 폴더에서 여러 PC가 동시에 쓰지 않는다. 중앙 방식은 API를 통해 접근하며 독립 실행은 별도 DB를 사용한다. 데이터 복사는 일관된 스냅샷으로 명시적으로 수행한다.

모델 묶음에는 모델·전처리기·특징 순서·특징 버전·Python 및 라이브러리 버전·코드 버전·학습 기간·검증 결과·해시를 포함한다. 신뢰할 수 없는 직렬화 모델은 로딩하지 않는다.

다른 PC 설치 순서:

1. 승인된 Git 태그 또는 릴리스의 코드를 내려받는다.
2. Python 가상환경을 만들고 고정된 의존성을 설치한다.
3. 비밀값 없는 예시를 참고하여 해당 PC 설정을 별도로 작성한다.
4. 호환성이 확인된 모델과 데이터 스냅샷을 가져온다.
5. 분석 서비스와 worker를 실행하고 재현 결과를 확인한다.

설치 스크립트는 기존 .env·DB·사용자 파일을 덮어쓰지 않아야 한다. 세 PC에서 같은 계좌의 주문 엔진을 동시에 운영하는 것은 본 범위에 포함하지 않는다.

## 13. 단계별 개발 및 완료 기준

| 단계 | 산출물 | 완료 기준 |
|---|---|---|
| 0. 데이터 점검 | 공급원·권한·과거 확보 범위·PC 사양 | 시점 복원 가능성과 비용 확인 |
| 1. 문서 분석 | 업로드·작업·근거 검토 화면 | 대표 PDF에서 숫자·단위·페이지·날짜 검증 |
| 2. 산업·시계열 | 기업 연결·후보군·특징 | 미래 정보 배제 및 스냅샷 재현 |
| 3. 규칙 백테스트 | 주도주·후발주 비교 | 체결·비용·자금·미청산 손익 검증 |
| 4. 머신러닝 | 모델 후보·예측·평가 | 사전 등록한 표본외 기준 충족 |
| 5. PAPER 관찰 | 예측 고정 기록·후속 성과 | 충분한 표본 및 운영 오류 확인 |
| 6. 배포 | 설치 스크립트·모델 묶음 | 다른 PC에서 결과 재현 |

실전 주문 연결은 위 단계의 자동 후속 작업이 아니다. 별도 요청, 위험 한도, 중단·복구 정책과 검증을 필요로 한다.

## 14. 구현 시 필요한 테스트

- PDF 중복·잘못된 파일·OCR 실패·단위 누락
- 공개 전 문서·공시가 특징에 포함되지 않는지
- 동일 날짜 분할 및 미래 수익 관측 구간 겹침 제거
- 수정주가·배당 처리의 일관성과 중복 반영 방지
- 주도주 바스켓의 자기 종목 제외
- 거래정지·미체결·비용·동시 자금 사용·미청산 손실
- 재시작·재시도 시 중복 결과 방지
- 모델 특징 불일치·미승인 모델·환경 불일치 거부
- 연구 API가 기존 주문 함수에 접근하지 않는지
- 두 PC에서 동일 입력·버전 결과 재현

테스트에서는 실제 계좌·주문·외부 네트워크를 사용하지 않고 모의 객체와 합성 자료를 사용한다. 본 PRD 작성 단계에서는 코드 변경이나 테스트 실행을 하지 않는다.

## 15. 미확정 결정

- 과거 가격·공시·산업 분류 데이터 공급원과 이용 권한
- 과거 PDF 확보 기간과 공개 시각 확인 방법
- 최초 산업 2~3개 및 최소 기업 수
- 언어모델 API와 로컬 처리 중 선택, 비용 한도
- 한국어 PDF·표·OCR 도구 및 추출 품질 기준
- 학습 기간·주 목표 기간·재학습 주기·성능 통과 기준
- 세 PC 사양과 중앙 서버·독립 실행 방식
- 모델·데이터 전달 저장소와 접근 권한

## 16. 참고 자료

- [scikit-learn 모델 저장과 호환성](https://scikit-learn.org/stable/model_persistence.html)
- [FastAPI 백그라운드 작업과 무거운 계산](https://fastapi.tiangolo.com/tutorial/background-tasks/)
- [TimeSeriesSplit](https://scikit-learn.org/stable/modules/generated/sklearn.model_selection.TimeSeriesSplit.html)
- [Empirical Asset Pricing via Machine Learning](https://www.nber.org/papers/w25398)
- [The Probability of Backtest Overfitting](https://www.davidhbailey.com/dhbpapers/backtest-prob.pdf)
