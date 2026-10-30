# PRD 구현 계획: PDF·시계열 기반 성장산업 및 주도주 연구

- 작성일: 2026-10-30
- 상태: 로컬 연구 기능과 합성 검증 경로 구현 완료; 실제 데이터·권리·두 번째 PC 수용 증거는 미완료
- 대상 저장소: `ai-vibecoding-2026`
- 근거 문서: [산업 투자 설계](ml-industry-investment-design.md), [PDF·시계열 ML PRD](pdf-timeseries-ml-prd.md), [ML 예측 성과 추적·연구용 추천 PRD](research-ml-performance-prd.md)
- 목적: 문서 분석·시계열 연구·ML 예측 성과 추적 요구사항을 단계별 계획으로 통합하고, 현재 자동매매 프로젝트와의 안전 경계를 정한다.
- 추가 개발 계획: [ML 예측 성과 추적·연구용 추천 M1~M5](research-ml-performance-implementation-plan.md). 계획 반영 완료, 신규 기능은 구현 전이다.

이 문서는 연구 기능의 구현 계획이다. 구현 완료를 뜻하지 않으며, 기존 매매 전략이나 실주문 동작을 승인·변경하지 않는다. 투자 성과나 예측 정확도를 보장하지 않는다.

## 추가 범위: ML 예측 성과 추적·연구용 추천 (2026-10-30)

사용자가 제공한 PRD 전체를 [별도 요구사항 문서](research-ml-performance-prd.md)에 보존하고 [세부 구현 계획](research-ml-performance-implementation-plan.md)에 통합했다. 문서 의미 분석용 로컬 모델과 주도주·회복 분류 모델은 구분한다. 현재 진행 중인 폴더 자동화 3~5단계의 검증을 먼저 수행하고, 6단계의 시점별 가격·재무·후보군·거래일·기업행동 자료 계약과 7단계의 자동 평가·복구를 토대로 8단계에서 다음을 구현한다.

| 순서 | 추가 구현 | 핵심 검증 |
|---|---|---|
| M1 | 후보군 전체 예측·기준 가격·모델 정보 시점·버전 고정 | 미래 정보 차단, 불변 기록, 중복 방지, 기존 기록 보존 |
| M2 | 목표 거래일 이후 실제 결과 자동 대조 | 자료 대기, 기업행동, 체결 시점, 평가 이력·복구 |
| M3 | 날짜별 성과·예측 이력 화면 | 일별 Precision@K와 기존 전체 표본 상위 20% 구분, 분모·기준선·위험·비용 검증 |
| M4 | 주도주·후발주 회복 연구 후보 | 사전 선정 규칙, 모델 검증, 신선도·편중 제한, 기존 추천과 구분 |
| M5 | 독립 PAPER 관찰 | 동일 자금·비용 비교, 실제 관측 기간, 계좌·주문 경로 격리 |

예측 원점수를 상승 확률이나 목표 주가로 표시하지 않는다. 과거 재현과 실제 사전 예측은 구분하며, 모델 선택까지 포함한 정보 마감 시점을 증명할 수 없으면 평가 제한을 표시한다. 원예측과 이전 평가를 덮어쓰지 않는다. 기능 수용과 투자 성능 판정은 별도다. 가격 회귀·MAE/RMSE·확률 보정·성능 악화 감지는 후속 확장이다.

## 1. 제품 목표와 성공 기준

산업 동향 PDF의 전망과 근거를 시점 정보와 함께 관리하고, 기업의 실제 사업 연결 및 당시 공개된 재무·가격 데이터와 결합해 국내 상장주 후보를 최대 100개까지 구성한다. 주도주와 후발주 전략을 별도로 분석하고, 거래 비용과 위험을 반영한 규칙 기반 연구·백테스트·PAPER 관찰로 가설을 검증한다.

핵심 가설은 성장산업에서 주도주를 직접 보유하는 것과 주도주 대비 소외된 기업을 매수하는 것 중 어느 방식이 표본외 기간에 더 나은 위험조정 결과를 내는지다. 괴리 축소만으로 성공을 판단하지 않는다. 절대수익, 산업 초과수익, 하락 위험, 비용을 함께 평가한다.

성공은 특정 수익률 달성이 아니라 다음을 만족하는 연구 체계를 갖추는 것이다.

- 모든 주장·수치·예측에 원문 또는 데이터 출처, 기준 시각, 버전이 연결된다.
- 당시 이용 가능했던 정보만으로 후보군·특징·예측을 재현할 수 있다.
- 기준 전략과 같은 비용·체결 가정으로 비교하고 불확실성과 표본 수를 표시한다.
- 연구 작업이 기존 주문·포지션·거래 데이터에 영향을 주지 않는다.
- 자료가 부족하거나 검증 기준을 통과하지 못하면 결과를 미확정으로 표시하고 다음 단계 진입을 보류한다.

## 2. 현재 프로젝트와 통합 원칙

현재 프로젝트는 Python·FastAPI와 정적 HTML·JavaScript 대시보드, SQLite 저장소를 사용한다. `app/main.py`에 API와 앱 수명 주기가 있고 `app/repository.py`는 주문, 포지션, 계좌, 위험 및 감사 데이터를 저장한다. 현재 활성 전략은 README 기준 대형주 테마 스윙이다. 연구 전용 API·저장소·화면은 `app/research/`에 구현되어 있다. 아래 설계의 초기 계획 문구와 실제 구현 현황은 후반 구현 기록 및 별도 단계별 상태 문서를 함께 확인한다.

README와 코드에는 LIVE 계좌 동기화와 실주문 경로가 기술되어 있지만 저장소 작업 지침은 LIVE를 읽기 전용으로 설명한다. 이 불일치는 본 연구 기능 구현 범위 밖이다. 별도 검토 전까지 연구 기능은 LIVE 주문 경로를 호출하지 않으며 LIVE 설정, 무장, 주문 API를 변경하지 않는다.

통합 규칙:

- 연구 데이터는 기존 PAPER/LIVE 거래 테이블과 별도 저장소·별도 작업 흐름으로 관리한다.
- 현재 DB 경로, `.env`, 거래 모드, 주문 한도, 포지션 및 기존 보유분을 바꾸거나 초기화하지 않는다.
- 연구 API는 브로커 인터페이스, 주문 API 및 자동매매 엔진에 의존하지 않는다.
- PAPER 관찰은 독립 가상 포트폴리오 기록으로 시작하며 기존 PAPER 계좌와 합치지 않는다.
- 검증된 결과의 기존 추천 서비스 노출은 별도 설계·검토 단계로 둔다. 주문 자동화는 이 계획에 포함하지 않는다.
- 사용자별 PDF·가격·연구 데이터와 모델 파일은 Git에 커밋하지 않는다. 비밀 값은 `.env.example`에도 넣지 않는다.

## 3. 사용자 흐름과 제품 범위

1. 사용자가 PDF를 등록하고 발행기관·발행일·대상 기간을 확인한다.
2. 비동기 작업의 진행률과 오류를 확인한다.
3. 페이지·표·단위·각주가 연결된 추출 근거와 산업 전망을 검토한다.
4. 불확실한 수치나 기업-산업 연결을 수정 또는 승인한다.
5. 기준 시점의 산업별 후보군과 종목별 선정·제외 이유를 확인한다.
6. 주도주 바스켓, 상대수익 격차, 후발주 회복 결과를 따로 살펴본다.
7. 규칙 전략과 기준선의 백테스트·위험·비용을 비교한다.
8. 예측 입력과 출력을 고정한 독립 PAPER 관찰에서 이후 실제 결과를 추적한다.

모델이 없거나 준비되지 않았으면 규칙 기반 분석만 보여주고 상태를 분명히 표시한다. PDF 등록 때마다 모델을 재학습하거나 교체하지 않는다.

초기 범위는 데이터 접근이 확인된 국내 보통주 2~3개 산업, 일봉 중심의 규칙 기반 후보군 및 성과 분석이다. PDF OCR, 기업 연결, 포인트인타임 데이터, 비용 반영 백테스트가 검증되기 전에 머신러닝을 필수 기능으로 만들지 않는다.

초기 제외 범위는 실주문 추가·변경, 현재 매매 신호 변경, 기존 보유분의 관리 변경, 기존 DB 이전·초기화, 대규모 신경망·GPU·분산 학습이다.

## 4. 요구사항 및 수용 기준

| ID | 요구사항 | 수용 기준 |
|---|---|---|
| R-01 | PDF 등록과 중복 방지 | MIME·확장자·크기·페이지 수 제한을 검사하고 서버 생성 ID와 SHA-256을 사용한다. 동일 문서는 중복 작업을 막거나 기존 기록으로 연결한다. 원본 파일명은 저장 경로로 사용하지 않는다. |
| R-02 | 추출과 근거 검토 | 페이지별 텍스트·표·단위·각주·문서 좌표 또는 표 식별자를 보존한다. OCR 실패·저품질 추출은 검토 대기로 표시한다. 원문에 없는 수치는 생성하지 않는다. |
| R-03 | 시점 및 근거 이력 | 발행 시각, 확인 가능한 공개 시각, 시스템 수집 시각, 대상 기간을 분리한다. 공개 시각이 불명확하면 보수적 사용 가능 시점과 사유를 기록한다. 수정 전 근거도 버전으로 보존한다. |
| R-04 | 산업 전망 | 장기 수요, 이익 전환, 공급·경쟁, 진입장벽, 정책 의존도, 전망 변경을 평가한다. 성장성 점수와 근거 신뢰도를 분리하고 상충 전망을 감추지 않는다. |
| R-05 | 기업 연결 | 제품·고객·사업 근거와 출처를 저장한다. 공개되지 않은 매출 노출 비중을 추정값처럼 만들지 않는다. 미확인 연결은 승인 전 모델 특징에서 제외한다. |
| R-06 | 후보군 스냅샷 | 투자 가능성·유동성·자료 신선도·사업 연결·재무 조건과 규칙 버전을 기준 시점별로 저장한다. 최대 100종목이며 부족한 수를 억지로 채우지 않는다. |
| R-07 | 주도주·괴리율 | 주도주 선정에 과거 기준 시점 이전 정보만 사용한다. 바스켓에서 비교 종목을 제외한다. 단순 상대수익 차이를 저평가율로 부르지 않는다. |
| R-08 | 포인트인타임 특징·라벨 | 특징은 해당 시점에 공개·이용 가능했던 데이터만 사용한다. 미래 성과 라벨은 특징과 분리 저장하고 관측 기간 성숙 후에만 학습에 포함한다. |
| R-09 | 전략 평가 | 시장·산업 동일가중·주도주·괴리율·괴리율+재무 필터를 같은 기간·비용·자금 가정으로 비교한다. 비용 차감 수익, 최대낙폭, 회전율, 투자 비중, 거래 수, 표본 수와 불확실성을 표시한다. |
| R-10 | 작업·API | 작업은 queued/running/needs_review/succeeded/failed/cancelled 상태, 진행률, 재시도 가능 여부를 가진다. 재시작·재시도 시 멱등성을 보장하며 실패 기록을 보존한다. |
| R-11 | 모델 관리 | 초기에는 규칙 기준선만 지원한다. 이후 모델은 후보로 등록하고 검증 통과 후 활성화한다. 특징·데이터·코드·환경 버전과 해시를 고정하고 이전 활성 버전 복구를 지원한다. |
| R-12 | 독립 PAPER 관찰 | 예측 당시 입력·예산 가정·점수·버전과 이후 가격 결과를 고정 기록한다. 기존 계좌·주문·보유 포지션을 생성하거나 수정하지 않는다. |
| R-13 | 다중 PC 재현 | 승인된 코드·환경·데이터 스냅샷으로 재현 오차를 비교한다. 모델 직렬화 파일은 출처·해시·환경을 확인하지 않고 로드하지 않는다. |
| R-14 | 인증·격리 | 업로드와 연구 API 접근에 기존 인증 경계를 적용한다. 외부 서비스 전송은 명시된 공급자·범위·처리 방식에 한정한다. 문서 내 지시문을 실행하지 않는다. |

## 5. 분석 정의와 잠정 결정

### 산업 성장

성장 전망의 방향과 근거 신뢰도는 별도 값으로 관리한다. 동일 원자료를 인용한 보고서는 서로 독립된 증거로 중복 계산하지 않는다. 발표 시점과 전망 대상 연도를 구별해 연도별 전망 변경을 비교한다.

### 주도주와 후발주

초기 연구 기준으로 과거 3~6개월 상대수익, 거래대금, 당시 공개된 실적 및 사업 근거를 이용해 산업 내 상위 종목 바스켓을 선정한다. 미래 수익률로 과거 주도주를 지정하지 않는다. 바스켓 크기와 기간은 데이터 점검 단계에서 사전 등록한다.

단순 괴리율은 동일 기간 주도주 바스켓 수익률에서 후보 종목 수익률을 뺀 퍼센트포인트 차이다. 확장 지표는 과거 구간에서 시장·산업 민감도를 추정한 잔차 누적값으로 하되, 기준선이 검증된 뒤 추가한다.

후발주 회복은 향후 절대수익과 산업 초과수익으로 각각 평가한다. 격차 축소만으로 성공 처리하지 않는다. 주도주 하락으로 발생한 격차 축소도 구별한다.

### 예측 정답 및 기간

두 원문은 20·60일 또는 60일 상위 20% 등의 연구 예시를 제시하지만 최종 기준은 확정하지 않는다. 구현 전 데이터 범위와 표본 수를 조사하고, 목표·기간·비용·통과 기준을 최종 평가 구간을 보기 전에 버전 관리되는 실험 계획으로 등록한다. 각 시점의 동일 날짜 표본은 같은 분할에 두고, 미래 수익 관측 기간이 겹치는 학습 표본은 제거한다.

확률은 보정·평가된 경우에만 확률로 표시한다. 예측 수익 범위는 구간 추정과 포함률 검증이 있을 때만 표시한다. 결측 재무값을 0으로 대체하지 않는다.

## 6. 데이터와 기술 설계

### 데이터 의존성 게이트

코드 구현보다 먼저 공급원·이용 권한·비용·과거 보존 범위를 조사한다. 가격 조정, 배당·분할·합병·상장폐지, 실제 공시 공개 시각, 과거 산업 분류, PDF 공개 시각을 복원할 수 없는 구간은 역사적 성과 주장에 사용하지 않는다. 자료 접근이 불가능한 항목은 미확정으로 남기고 범위를 축소한다.

### 제안 모듈 구조

```text
app/research/
  api.py                 # 연구 전용 라우터
  schemas.py             # 요청·응답 및 검증 모델
  repository.py          # 거래 DB와 분리된 연구 메타데이터 저장소
  jobs.py                # 영속 작업 상태, 멱등성, 재시도
  worker.py              # 단일 연구 작업 실행기
  documents.py           # PDF 등록, 추출 어댑터, 근거 검증
  industry.py            # 전망과 성장 평가
  company_mapping.py     # 기업-산업 연결 근거
  universe.py            # 시점별 후보군
  market_data.py         # 가격·공시·재무 공급원 어댑터
  features.py            # 포인트인타임 특징
  labels.py              # 미래 성과 라벨
  divergence.py          # 주도주 바스켓과 괴리율
  backtest.py            # 체결·비용·자금 시뮬레이션
  evaluation.py          # 기준선 비교와 불확실성
  model_registry.py      # 후보·승인·복구
  paper_observation.py   # 연구 전용 PAPER 추적
```

기존 `create_app`에는 연구 라우터와 수명 주기 연결만 최소 변경한다. 연구 worker는 단일 프로세스로 먼저 운영하고 웹 요청에서 무거운 OCR·학습을 동기로 실행하지 않는다. API가 worker 생명 주기와 같은 프로세스인지 별도 프로세스인지는 SQLite 잠금·재시작 동작을 검증한 뒤 확정한다.

### 저장 구조

- 연구 메타데이터: 기존 거래 DB와 분리된 SQLite 저장소. 기본 경로·생성 정책은 `.env`의 거래 설정을 덮어쓰지 않는 별도 연구 설정으로 정한다.
- 원본 PDF·추출 산출물·가격 시계열: 접근 통제된 연구 저장 위치. 대용량 시계열은 Parquet 후보를 평가한다.
- 저장 경로는 구현 단계에서 확정한다. 기존 `data/`, `.env`, PAPER/LIVE DB를 자동 이동·초기화·덮어쓰기하지 않는다.
- 각 레코드는 문서 해시, 공급원, 기준 시각, 수집 시각, 데이터·특징·규칙·모델·코드 버전을 추적한다.

핵심 엔터티: documents, evidence, industries, industry_snapshots, company_industries, prices, fundamentals, universe_snapshots, feature_snapshots, labels, models, predictions, jobs, backtest_runs, paper_observations.

### 잠정 API 계약

| 메서드·경로 | 목적 |
|---|---|
| `POST /api/research/documents` | PDF 등록 및 작업 접수, 202와 ID 반환 |
| `GET /api/research/jobs/{id}` | 진행률·상태·재시도 가능 오류 조회 |
| `GET /api/research/documents/{id}/evidence` | 페이지 근거 및 검토 상태 조회 |
| `PATCH /api/research/evidence/{id}` | 근거 확인·수정, 이력 버전 추가 |
| `GET /api/research/industries` | 기준 시점 산업 전망 조회 |
| `GET /api/research/candidates` | 후보군 및 선정·제외 이유 조회 |
| `GET /api/research/predictions` | 모델·기준 시점이 명시된 예측 조회 |
| `POST /api/research/backtests` | 백테스트 작업 등록 |
| `POST /api/research/training-runs` | 후속 단계의 모델 학습 작업 등록 |
| `POST /api/research/models/{id}/activate` | 검증된 모델 활성화 |

연구 API 경로와 JSON 스키마는 제안안이며 기존 API 호환성을 깨지 않는 방식으로 확정한다. 연구 API는 기존 주문 API를 내부 호출하지 않는다.

## 7. 단계별 구현 계획과 통과 조건

| 단계 | 구현 결과 | 통과 조건 |
|---|---|---|
| 0. 데이터·안전 점검 | 공급원/권한/비용 목록, 시점 복원 가능 범위, 연구 저장소 격리 설계, 현재 거래 경로 영향 분석 | 대표 기간에 공개 시점·기업 이력·가격 조정을 검증할 수 있고, 기존 거래 데이터 변경 없이 격리 가능한 계획이 승인됨 |
| 1. 연구 기반 | 연구 설정, 별도 저장소·스키마, 작업 상태·멱등성, 연구 라우터 뼈대, 빈 상태 대시보드 | 거래 DB·설정·주문 호출과 독립됨. 작업 재시작·실패 기록·중복 등록 정책이 확인됨 |
| 2. PDF 근거 처리 | 파일 검증·해시·중복 확인, 텍스트/표 추출 어댑터, 필요 시 OCR, 페이지 근거 검토 UI | 대표 PDF 표본에서 발행일·페이지·수치·단위·각주를 검토할 수 있고 오류와 낮은 신뢰도가 숨겨지지 않음 |
| 3. 산업·기업·후보군 | 산업 분류, 근거 신뢰도와 성장 점수, 기업 연결 검토, 시점별 최대 100 후보 스냅샷 | 미확인 연결과 비공개 노출 비중이 특징에 들어가지 않으며 같은 기준 시점 결과를 재생성할 수 있음 |
| 4. 시계열·규칙 분석 | 포인트인타임 가격·재무 특징, 주도주 바스켓, 단순 괴리율, 전략 기준선 | 미래 데이터 누수, 생존 편향, 자기 종목 포함, 비용/미체결/미청산 누락 여부를 합성 자료와 고정 사례로 확인 |
| 5. 백테스트·PAPER | 수수료·세금·슬리피지·지연·미체결·현금 제약 시뮬레이션, 독립 예측 기록 | 모든 전략이 동일 가정으로 비교되고 PAPER가 기존 주문 원장·계좌와 분리되며 예측 당시 기록이 불변으로 남음 |
| 6. 머신러닝 후보 | 규칙 기준선, 로지스틱 회귀 등 단순 모델, 시간 분할 평가 및 모델 후보 관리 | 사전 등록된 표본외 기준에서 여러 기간 안정적인 추가 효과가 확인될 때만 후보 활성화를 제안. 개선이 없으면 규칙 결과 유지 |
| 7. 배포·재현 | 설치·실행 스크립트, 환경 고정, 데이터/모델 묶음, 다른 PC 재현 절차 | 비밀정보·연구 데이터가 Git에 포함되지 않고 승인된 스냅샷으로 결과와 허용 오차를 재현 |

각 단계는 산출물과 근거를 검토한 뒤 다음으로 진행한다. 데이터가 부족하거나 품질 게이트에 실패하면 모델 단계로 넘어가지 않고 데이터 범위 또는 기능 범위를 조정한다.

## 8. 검증 계획

구현 시 최소한 다음을 모의·합성 자료로 확인한다.

- 잘못된 형식, 초과 크기, 중복 문서, OCR 오류, 누락 단위, 상충 수치
- 문서·공시의 공개 전 데이터가 특징에 섞이지 않는지
- 같은 날짜 종목의 시간 분할 일관성 및 겹치는 결과 관측 구간 제거
- 수정주가, 배당, 분할, 상장폐지, 거래정지, 유동성 부족, 미체결, 현금 중복 사용
- 주도주 바스켓 자기 종목 제외와 하락으로 인한 괴리 축소 구분
- 재시작·재시도·동일 요청에서 중복 작업 또는 결과를 만들지 않는지
- 특징 순서·모델 해시·환경 버전 불일치 및 미승인 모델 거부
- 연구 API에서 기존 주문·포지션·거래 초기화 코드로 접근하지 않는지
- 기존 거래 테스트 및 핵심 API 계약의 회귀 여부

실제 계좌, 실제 주문, 실제 외부 네트워크를 쓰지 않고 테스트 더블과 고정 표본을 사용한다. 금융 전략을 구현하는 단계에서는 신호 조건, 데이터 신선도, 보유분 영향과 관련 테스트를 별도로 검토한다.

## 9. 미확정 사항과 결정 시점

| 미확정 사항 | 결정 단계 |
|---|---|
| 가격·재무·공시·산업 분류 공급원, 이용 권한, 비용 및 역사적 보존 범위 | 단계 0 이전 |
| 최초 산업 2~3개와 최소 기업 수 | 단계 0 데이터 표본 확인 후 |
| 과거 PDF 확보 범위와 발행/공개 시각의 증거 기준 | 단계 0~2 |
| PDF 표/OCR 라이브러리 및 추출 품질 수용 기준 | 단계 2 표본 평가 후 |
| 라벨 정의, 20일/60일 등 평가 기간, 비용 가정, 최소 표본·통과 기준 | 단계 4 설계 고정 전, 최종 평가 결과 보기 전 |
| 연구 DB·원본 파일·Parquet 백업·보존 정책 | 단계 1 서버 운영 및 단계 2 파일 저장 전 |
| API 인증 적용과 외부 언어모델 사용 여부·전송 범위 | 단계 1~2 구현 전 |
| 단일 worker 프로세스 운영 방식 및 PC/서버 역할 | 단계 1 운영 검토 후 |
| 모델·데이터 스냅샷 배포 저장소와 접근 권한 | 단계 7 이전 |
| 기존 추천 서비스에 연구 결과를 노출할지 여부 | 단계 6 이후 별도 검토 |

## 10. 단계 0 데이터·안전 점검 결과 (2026-10-30)

이번 점검은 로컬 코드와 공개된 공식 문서만 사용했다. `.env`, 계정 데이터베이스, 사용자 PDF를 열지 않았고 인증 키를 이용한 API 호출도 하지 않았다. 따라서 데이터 공급원 후보와 주요 제약은 확인했으나, 계정별 접근 권한·실제 조회 범위·계약 비용까지 검증한 것은 아니다.

### 공급원 후보 및 적합성

| 데이터 | 후보 | 단계 0 확인 결과 | 남은 확인 |
|---|---|---|---|
| 일봉 가격 | 기존 토스 Open API | 현 저장소의 `app/toss.py`에 캔들 페이지 조회가 있다. 공식 스펙은 1분·1일 봉, 페이지당 최대 200개, `before` 페이지 커서, 수정주가 선택을 명시한다. 연구 과거 데이터 수집 후보로 검토할 수 있다. | 공식 문서는 장기 이력의 최초 제공일이나 연구·보관·재사용 권리를 확정하지 않는다. 실제 종목별 조회 시작일, 누락·상장폐지 종목 범위, 과거 시점별 수정주가 재현을 별도 승인된 표본 점검으로 확인해야 한다. |
| 기업 공시·재무 | 금융감독원 Open DART | 공시 원문 XML, 주요 공시·재무 항목 및 상장법인의 정기보고서 재무정보를 제공한다. 공시 접수 정보를 이용해 공개 이후 사용 원칙을 구현할 후보가 있다. | 인증키 발급, API별 호출량, 정정·재무 버전과 공개 시각을 데이터 모델에 반영해야 한다. 이용 약관은 원칙적으로 무료라고 설명하지만 허용량 제한이 있고 일부 서비스는 유료가 될 수 있다고 한다. |
| 상장 종목·시장 분류·기업 이벤트 | KRX 정보데이터시스템 및 공식 데이터 상품 | KRX는 시장 데이터와 과거 시장정보를 사업 범위로 제공한다. 가격 조정, 상장폐지·합병·분할을 다루려면 공식 기준 데이터가 유용한 후보이다. | 공개 조회 가능 범위와 연구용 일괄 다운로드, 재배포·보관 권리, 수수료를 구분해 확인해야 한다. 실시간 및 기타 데이터 상품은 정보 이용 계약이 적용될 수 있으므로 이용 조건과 견적을 확인하기 전 무료 사용을 가정하지 않는다. |
| 산업 전망 PDF | 사용자 보유 자료 및 발행기관 원문 | 출처·발행일·페이지를 보존하는 사용자 제공 자료부터 소규모 표본으로 평가할 수 있다. | 자료별 저작권·이용허락, 과거 공개 시각, 원본 확보 기간을 문서별로 기록한다. PDF 확보 전에는 과거 PDF 특징을 사용하는 백테스트를 완료한 것으로 간주하지 않는다. |

### 로컬 구현과 격리 확인

- `app/toss.py`의 `TossMarketClient.candles`는 200개 제한을 기준으로 `before` 커서를 따라 페이지를 넘기고 중복 시각을 제거한다. 요청에는 `adjusted=true`를 지정한다. 현재 시세 연동은 있으나 연구용 영속 가격 이력·공급원 라이선스 원장·과거 시점 재현 저장소는 없다.
- `app/main.py`는 기존 앱 수명 주기와 주문·계좌·시장 API를 함께 구성하고, `app/repository.py`는 기존 거래 데이터를 SQLite에 저장한다. 연구 저장소는 새 파일과 별도 repository로 추가하고 기존 `Repository`에 연구 테이블을 넣지 않는 편이 안전하다.
- 저장소 지침의 LIVE 읽기 전용 설명과 README 및 `app/brokers/toss_real.py`의 주문 구현이 일치하지 않는다. 연구 범위에서는 이를 변경하지 않으며 기존 주문 어댑터를 import하거나 주입하지 않는 구조를 요구한다.
- 인증된 API 호출을 하지 않았으므로 토스 키 유효성, 호출 계정 권한, 호출 비용 및 종목별 제공 이력을 확인했다고 볼 수 없다. 비밀정보가 없는 별도 연구 공급원 설정과 모의 데이터 테스트가 선행되어야 한다.

### 단계 0 통과 판정 및 후속 작업

**판정: 부분 통과.** 독립 연구 저장소와 기존 주문 흐름을 분리할 설계 방향은 확인했다. 공개 데이터 후보도 확보했다. 다만 과거 가격의 제공 범위·이용 권리, KRX 데이터 비용, 최초 산업 및 표본 PDF는 미확정이므로 백테스트와 학습 단계로 넘어가는 데이터 게이트는 아직 통과하지 못했다.

단계 1 연구 기반은 별도 `RESEARCH_DATABASE_PATH`(기본 `data/research/research.db`)로 구현했다. 운영 서버를 시작하면 연구 SQLite 저장소가 초기화되므로, 기존 경로와의 충돌 검사 및 연구 DB 마커 확인을 적용한다. 원본 PDF 저장 위치와 백업·보존 정책은 단계 2 파일 저장 전에 확정한다. 외부 데이터 수집 작업은 공급원 권한과 호출 방식이 확인될 때까지 시작하지 않는다.

단계 2 이후 외부 가격을 넣기 전에는 별도 승인된 자격증명·데이터로 소량의 표본을 확인해 최소 이력 길이, 수정주가 동작, 거래정지·상장폐지 종목 포함 여부, 수정 공시 시점, 약관상 로컬 보관·연구 이용 범위를 기록한다. 데이터가 확보되지 않는 항목은 범위를 축소하거나 역사적 성과 검증에서 제외한다.

### 공식 참고 자료

- [토스증권 Open API 캔들 명세](https://openapi.tossinvest.com/openapi-docs/latest/openapi.json) 및 [시세 API 안내](https://developers.tossinvest.com/docs/market-data)
- [Open DART API 소개](https://opendart.fss.or.kr/intro/main.do), [개발 가이드](https://opendart.fss.or.kr/guide/main.do), [이용 약관](https://opendart.fss.or.kr/intro/terms.do)
- [KRX 정보데이터시스템](https://data.krx.co.kr/), [KRX 정보이용정책](https://data.krx.co.kr/inc/datasale/Market%20Data%20Usage%20Polices_ko.pdf), [KRX 시장 데이터 사업 안내](https://global.krx.co.kr/contents/GLB/01/0103/0103020800/GLB0103020800.jsp)

## 11. 진행 기록

- **단계 0:** 공개 문서와 로컬 코드 확인을 마쳤다. 판정은 부분 통과이며, 과거 이력 범위·이용 권리·KRX 비용과 표본 PDF 확인은 미완료다.
- **단계 1:** 별도 연구 DB 설정, 연구 전용 SQLite 저장소·작업 상태 기반, localhost 전용 상태/작업 조회 API, 대시보드 연구 공간 안내를 추가하고 격리·멱등성·API 접근 검증 6건을 통과했다. 이 단계의 완료 조건은 충족했다.
- **검증 명령:** `python -m unittest tests.test_research_foundation -v` — 6 tests, OK.
- **보호 범위:** `.env`와 기존 데이터베이스는 읽거나 변경하지 않았다. 테스트는 임시 DB만 사용했으며 인증된 외부 시세 요청, 실계좌, 주문, 앱 서버 실행은 하지 않았다.

## 12. 구현 착수 지시

단계 2 PDF 등록·근거 추출을 구현하고 사용자 제공 문서로 검증했다. 일부 문서는 OCR 및 회전 텍스트 검토가 필요하므로 페이지가 누락된 문서를 자동 완료 처리하지 않는다. 단계 3 이후 외부 가격 데이터 수집·백테스트는 공급원 권한과 과거 이력 범위가 확인될 때까지 보류한다.

구현 착수 시 현재 활성 스윙 전략과 주문 경로를 변경하지 않고, 새 연구 데이터 경로를 기존 사용자 데이터와 겹치지 않게 명시한다. `.env` 및 로컬 데이터베이스를 출력·커밋·초기화하지 않는다. 구현 단계의 테스트는 외부 주문·실계좌·네트워크 없이 수행한다.

### Stage 2 progress record (2026-10-30)

- Added localhost-only PDF registration with MIME/signature checks, a 32 MB size limit, a 300-page limit, SHA-256 content-addressed storage, and duplicate detection.
- Added a single background worker using `pypdf` for page text extraction, persistent page evidence, job recovery after restart, document/job/evidence APIs, and dashboard upload/status/evidence preview. OCR and external data ingestion are not included.
- Validation: `python -m unittest tests.test_research_foundation -v` - 12 tests passed after the corpus-driven fixes. `node --check app/static/app.js` and `git diff --check` passed.
- Automated tests mock the PDF parser. For corpus verification, `pypdf` was installed temporarily in a workspace folder, used with the production extraction function, then removed. Full text parsing was checked across the supplied PDFs; extraction fidelity for scanned pages, tables, and rotated text remains limited.
- Stage 0 data rights/history coverage remain unresolved; price ingestion, backtesting, and model training stay behind that gate.

### 사용자 제공 PDF 검증 기록 (2026-10-30)

- `pdf/`에서 하위 폴더를 포함해 PDF 129개, 총 431.4MB를 확인했다. 파일명 기준 보고서 범주는 산업 32개, 시장·전략 67개, 기업·기타 30개이며 파일 날짜 범위는 2026-01-29~2026-02-23이다.
- 임시 설치한 `pypdf 6.21.4`와 서비스 코드의 `layout` 추출 함수로 전체 4,987페이지를 처리했다. 파싱 오류와 암호화 파일은 없었고, 4,813페이지(96.5%)에서 텍스트가 나왔다. 37개 문서에는 빈 페이지가 일부 있고 한 문서는 텍스트가 없어 OCR 검토가 필요하다. 일부 PDF는 회전 텍스트 경고가 있어 표·차트 수치의 완전성은 확인되지 않았다.
- 서비스의 실제 `_inspect_pdf` 및 `extract_pdf_job`로 45·71·85페이지 산업 보고서 3개를 추가 검증했고 추출이 완료됐다. 보고서 본문 표본은 반도체 사이클과 AI 수요·설비투자 리스크, AI 데이터센터의 BESS·전력망 수요, 조선 수주·미국 협력 기대, 바이오 R&D 일정의 불확실성 등을 함께 다룬다. 이는 2026년 1~2월 발행 자료의 주장 요약이며 현재 시황이나 투자 판단으로 간주하지 않는다.
- 최대 파일은 24.2MB로, 업로드 한도를 32MB로 조정해 크기 제한 안에 들어오게 했다. 전체 129개 모두 300페이지 이내(최대 197페이지)다.
- 빈 페이지가 하나라도 있는 문서는 작업과 문서 상태를 `needs_review`로 표시하고 OCR 검토 오류를 남기도록 수정했다. 모든 페이지에서 텍스트가 확인된 경우에만 `extracted`로 처리한다.
- PDF는 로컬에서 읽기 전용으로 분석했다. 연구 DB에 등록하거나 원본 파일을 이동하지 않았고, 임시 `pypdf` 설치 폴더를 삭제했다. OCR, 수치·표 검증, 데이터 이용 권리·과거 가격 범위 확인은 미완료다.


### OCR 보완 구현 및 검증 기록 (2026-10-30)

- PDF 페이지에 텍스트가 없는 경우에만 Tesseract의 `kor+eng` OCR을 호출하도록 연결했다. PDFium으로 페이지를 이미지화하고 페이지별 45초 제한을 둔다. OCR 결과가 포함된 문서는 자동 완료하지 않고 원문 대조가 필요한 상태로 표시한다.
- OCR 상태 표시, 32MB 업로드 안내, `pypdfium2==5.14.0`, `pytesseract==0.3.13`, `Pillow==13.0.0` 의존성을 추가했다. `pypdfium2`는 제공된 PDF의 실제 페이지 렌더링으로 동작을 확인했다.
- 검증: `python -m unittest tests.test_research_foundation -v` 14개 통과; `node --check app/static/app.js`, `git diff --check` 통과.
- 설치 상태: Python 의존성은 설치되어 있지만 Tesseract Windows 실행 파일과 `kor`/`eng` 언어 데이터는 설치되지 않았다. 공식 Windows 설치 프로그램은 일반 실행에서 오류가 났고, Windows가 권한 상승 실행을 취소했다. 취소 후 설치 프로그램을 재시도하지 않았다. 따라서 OCR 경로는 모의 테스트와 PDF 렌더링까지 검증됐으며, 실제 한글 OCR 표본 검증은 엔진 설치 후 남아 있다.
- 보호 범위: 기존 거래 모드·거래 DB·주문 동작은 변경하지 않았고, `.env`, 거래 데이터, 연구 DB 및 원본 PDF를 읽거나 수정하지 않았다.


### OCR 엔진 설치 및 실제 스캔 PDF 검증 업데이트 (2026-10-30)

- Windows Tesseract 설치 프로그램은 실행 오류가 반복되어 사용하지 않았다. 대신 Windows용 Tesseract 런타임을 포함하는 `tesserocr==2.12.0` Python 휠을 설치했다. Tesseract 공식 저장소의 `tessdata_fast`에서 영어·한국어 모델을 내려받아 프로젝트 로컬 `.tools/tesseract/tessdata`에 두었다.
- OCR 호출을 `tesserocr` API 기반 작업 프로세스로 변경해 페이지별 45초 제한을 유지했다. `pytesseract` 의존성은 제거했다.
- 실제 이미지 전용 PDF를 임시 생성해 전체 추출 경로를 확인했다. OCR 상태가 활성이고 페이지 1이 OCR 대상에 기록됐으며, 한국어 문구 인식을 통과했다. 임시 PDF는 검증 뒤 삭제했다.
- 재검증: `python -m unittest tests.test_research_foundation -v` 14개 통과; `node --check app/static/app.js`, `git diff --check` 통과.
- 설치 프로그램은 이 환경에서 직접 실행되지 않지만, 애플리케이션이 사용하는 Tesseract 엔진은 Python 휠로 설치되어 실제 OCR까지 확인됐다. 로컬 언어 모델은 Git 제외 경로에 저장되어 있다.


### 단계 3 오프라인 규칙 기반 착수 기록 (2026-10-30)

- `industry.py`에 버전이 고정된 수동 산업 평가 규칙을 추가했다. 검토 완료된 시점 내 근거만 사용하고 동일 원자료 그룹은 중복 계산하지 않는다. 여섯 차원 중 하나라도 빠지면 종합 점수를 만들지 않으며, 상충 근거와 독립 출처 수를 별도 반환한다.
- `company_mapping.py`는 검토 완료·시점 내 근거가 있는 기업 연결만 적격으로 판정한다. 공개된 매출 노출 비중도 해당 근거가 연결된 경우에만 보존한다.
- `universe.py`는 투자 가능성·유동성·상장 이력·거래정지·재무 조건이 모두 확인된 종목만 후보로 포함한다. 알 수 없는 조건은 사유와 함께 제외하고, 100개 초과 시 임의로 자르지 않고 오류로 중단한다. 기준 시점 이후의 연결 또는 데이터도 제외한다.
- 이번 산출물은 순수 오프라인 규칙과 합성 입력 테스트다. 아직 연구 DB 저장·API·검토 UI와 실제 PDF 근거 연결이 없고, 데이터 공급원 권리 및 최초 산업 범위도 확정되지 않았다. 따라서 단계 3은 기반 코드 착수 상태이며 완료/투자 후보 생성으로 판정하지 않는다. 수동 점수 척도는 버전이 붙은 잠정 연구 규칙이며 기존 추천·주문에 연결되지 않는다.
- 검증: `python -m unittest tests.test_research_industry tests.test_research_foundation -v` 24개 통과; `node --check app/static/app.js`, `git diff --check` 통과.
- 다음 선행 작업: 페이지 근거의 사용자 검토·수정 이력 API/UI를 구현한 뒤, 승인된 표본 산업과 자료 권리를 정해 산업 평가·기업 연결·후보 스냅샷을 별도 연구 저장소에 영속화한다.


### 단계 2 페이지 근거 수동 검토 및 수정 이력 (2026-10-30)

- 페이지별 추출 원문을 보존하면서 검토 텍스트·검토 상태(확인/제외/재검토)·메모를 append-only 버전 이력에 저장하도록 연구 DB 스키마를 v3로 확장했다.
- localhost 전용 `PATCH /api/research/evidence/{id}` 검토 API와 `GET /api/research/evidence/{id}/history` 이력 API를 추가했다. 제외 사유 누락, 빈 페이지 확인 처리, 크기 초과 입력을 거부한다.
- 대시보드에서 페이지별 원문과 검토 텍스트를 대조·수정하고, 확인/제외/재검토 처리 및 수정 이력을 볼 수 있다. 검토 화면이 열린 동안 5초 문서 목록 갱신이 편집 내용을 덮어쓰지 않도록 했다.
- 검증: `python -m unittest tests.test_research_foundation -v` 18개 통과; `node --check app/static/app.js`, `node tests/test_dashboard_ui.cjs`, `git diff --check` 통과. 기존 연구 DB나 앱 서버를 열지 않았으며 테스트는 임시 DB를 사용했다.
- 다음 검증 범위는 사용자가 실제 PDF의 수치·단위·각주를 검토하는 절차와 문서 공개 시점 확인이다. 산업별 점수·기업 연결·후보군 저장은 해당 근거와 데이터 이용 권한이 확인된 후 진행한다.


### 실제 사용자 PDF OCR 표본 대조 및 안전 실행 점검 (2026-10-30)

- `.env`를 읽지 않고 설정 코드와 `.env.example`만 확인했다. 예시 설정은 PAPER 기본값이며, 실제 실행 모드는 확인하지 않았다. 기본 연구 DB 경로는 `data/research/research.db`이고 현재 파일이 존재하지 않아 기존 연구 자료를 변경하지 않았다. 안전 경로를 보장하기 위해 애플리케이션 서버는 시작하지 않았다.
- 반도체 보고서 표본은 29페이지이며 기본 텍스트 추출에서 26페이지가 비어 있어 OCR 대상이다. 원본을 변경하지 않고 첫 3페이지를 OCR했고 세 페이지 모두 인식 텍스트를 반환했다.
- 페이지 2를 렌더링 원문과 대조했다. 본문은 대체로 읽혔지만 약어, 숫자, 그래프 표기에서 오인식이 확인됐다. 표·차트 숫자를 자동으로 근거 확정할 수 없으므로 이 표본은 `needs_review`로 남긴다. 연구 DB에 등록하거나 검토 완료 상태를 저장하지 않았다.
- 다음 실제 검토에는 안전한 PAPER 실행 환경과 별도 테스트 연구 저장소가 필요하다. 사용자가 문서의 수치·단위·각주를 확인하기 전까지 이 자료를 산업 점수나 종목 연결에 사용하지 않는다.


### 단계 4~5 로컬 분석 코어 구현 및 회귀 검증 (2026-10-30)

- `app/research/timeseries.py`에 로컬 가격 스냅샷 검증, 기준일 이전만 사용하는 가격 특징, 별도 전방수익률 라벨, 겹치는 라벨 구간 제거, 거래비용 포함 롱온리 산업 상대강도 기준선 백테스트를 추가했다.
- 분석 코어는 외부 네트워크·브로커·거래 원장 의존성이 없다. 과거 산업 분류와 가격 조정 여부는 입력 자료 제공자가 시점별로 보장해야 하며, 코드는 이를 복원해 주지 않는다.
- 백테스트는 종가 진입·종가 청산, 동일가중, 수수료·슬리피지를 가정한 연구 기준선이다. 거래정지·상장폐지·배당/분할 조정가격, 주문 미체결, 실제 체결 지연, 현금 흐름 및 세금 기간별 변화는 아직 완전 모델링하지 않았으므로 투자 성과 근거로 사용할 수 없다.
- 첫 테스트에서 상승만 하는 합성 자료에 양의 최대낙폭을 기대한 오류를 수정했다. 이어 보유 구간 중 매일 평가하여 구간 내부 낙폭도 계산하도록 고쳤다.
- 검증: 전체 `python -m unittest discover -v` 419개 통과. 연구 시계열·산업·PDF 근거 단위 테스트도 전체 실행에 포함됐다. 외부 계좌·주문·데이터 API는 테스트에 사용하지 않았다.
- 남은 완료 조건: 시계열/산업 스냅샷의 연구 DB/API/UI 영속 연결, 권한 확인된 공급원과 역사 시점자료, 공시/재무 입력, 거래정지·기업행사 및 체결 가정 검증, 독립 PAPER 예측 원장, 모델 후보 관리/시간순 표본외 평가, 새 PC에서의 재현 설치 절차. 따라서 전체 PRD 프로젝트는 아직 완료가 아니다.


### 로컬 시계열 스냅샷·분석 API 및 대시보드 연결 (2026-10-30)

- 연구 저장소 스키마를 v7로 확장해 가격 스냅샷, 분석 실행, 산업·기업·후보군 결과와 문서 메타데이터 수정 이력을 별도 연구 SQLite에 보존한다. 기존 스키마는 초기화 시 비파괴적으로 보강하며, 연구 DB 식별 검사는 그대로 둔다.
- localhost 전용 API에 CSV 가격 스냅샷 생성/조회, 포인트인타임 특징 실행, 기준선 백테스트, 실행 이력 목록/상세 조회를 추가했다. 내용 해시와 파라미터 해시를 보존하고, 동일 키·입력은 같은 결과를 반환하며 키를 다른 입력에 재사용하면 409로 거부한다.
- 대시보드에서 로컬 CSV를 선택해 출처·권리 확인 정보를 기록하고, 시점 특징/백테스트를 실행하고, 결과 이력을 열 수 있다. CSV 기본 열은 `symbol,industry_id,day,close,available_at,suspended`이며 총수익 조정 종가 `adjusted_close`는 선택 열이다.
- API에서 권리 확인 표시는 사용자의 확인 기록일 뿐 라이선스 진위 검증을 대신하지 않는다. 외부 데이터 자동 수집은 구현하지 않았고, 로컬에서 적법하게 확보한 자료만 사용해야 한다.
- 당시 추가 검증: 연구 기초·산업·시계열 단위/API 테스트 34개 통과, `node --check app/static/app.js`, `node tests/test_dashboard_ui.cjs`, `git diff --check` 통과. 합성 자료만 썼다.
- 후속 작업에서 산업 점수·기업 연결·후보 스냅샷 저장/API/UI와 sklearn 기반 로지스틱 후보의 시간순·기간 겹침 제거 평가를 연결했다. 실제 자료로 모델을 승인·활성화하지 않는다.
- 남은 항목: 공개시각이 확인된 재무·공시 특징, 기업행사/거래정지/미체결 및 실제 체결 제약이 반영된 백테스트, 독립 PAPER 예측 원장, 사전 등록된 표본외 승인 기준, 설치·재현 배포 절차. 제공원 권리와 역사 데이터 게이트도 미통과다.


### 단계 3 산업 근거·기업 연결·후보 스냅샷 저장/API (2026-10-30)

- 연구 스키마 v8에 산업 주장, 고정된 산업 평가 결과, 시점별 기업 연결, 후보군 스냅샷, 문서 메타데이터 수정 이력과 독립 연구 PAPER 관측/성과 테이블을 추가했다.
- PDF 발행기관·발행/이용 가능 시각 입력을 localhost API/화면에 연결했고 수정 이력을 보존한다. 검토 완료 페이지에 한해 여섯 평가 차원 중 하나의 점수와 원자료 그룹을 등록할 수 있다. 같은 원자료 그룹은 중복 계산하지 않으며 불완전 근거는 종합 점수로 확장하지 않는다.
- 산업 평가·기업 연결·후보군 생성 결과를 해시와 함께 저장/조회하는 API를 추가했다. 미래 공개 근거와 확인되지 않은 연결·후보 조건은 적격으로 통과하지 않는다. 데이터가 부족한 차원은 비워 둔다.
- 추가 검증: 근거 날짜 수정 이력, 미검토 근거 거부, 시점 이전 평가, 미래 증거 배제, 검증된 연결로 후보 스냅샷 저장을 합성 API 테스트로 확인했다. 연구 API 테스트 18개와 산업/시계열 테스트 8개 포함 총 연구 단위/API 38개가 통과했다.
- 남은 점: 실제 PDF 수치 대조, 재무·공시 시계열 특징, 가격 백테스트의 기업행사·상장폐지·거래정지·체결 제약, 독립 PAPER 기록과 사전 등록된 모델 통과 기준, 설치 재현 절차. 화면은 단일 기업 연결을 실행하고 API는 다중 후보를 지원한다.


### 단계 6 머신러닝 후보·시간순 평가 (2026-10-30)

- `scikit-learn==1.9.1`을 고정하고 룩백 수익률·변동성·산업 상대수익·괴리율로 로지스틱 분류 후보를 학습한다. 라벨은 PRD의 미래 기간 주도주 정의(산업 내 상위 20%, 비용 차감 절대·상대수익 양수)를 따른다.
- 날짜 기준 train/validation/test 분할 경계에서 결과관측 기간이 다음 분할과 겹치는 표본을 제거한다. StandardScaler는 학습 분할에만 적합하고 각 분할의 정확도·상위 20% 정밀도를 따로 저장한다.
- 후보는 `candidate_only`로 해시·특징 순서·스케일러·계수와 함께 저장한다. 승인·활성화·추론·추천·거래에는 연결하지 않았다. 표본 부족이나 한 클래스뿐인 학습 구간은 실패 처리한다.
- 합성 자료에서 시간순 분할, 기간 purge, 표본 부족 차단 및 후보 비활성 상태를 검증한다. 실데이터 기반의 통과 성능 기준은 아직 정하지 않았다.


### 단계 5 격리 연구 관측/PAPER 성과 추적 및 단계 7 로컬 배포 (2026-10-30)

- 상대강도 기준선 관측을 기준일 특징만으로 생성하고 종목·점수·방법·자료 해시를 불변 저장하는 별도 연구 PAPER 관측 기능을 추가했다. 실제 주문·거래 원장과 독립되어 있고 성숙하지 않은 전방 결과는 거부한다. 결과가 성숙한 뒤 지정 horizon의 비용 차감 절대/산업 초과수익·주도주 여부를 별도 append-only 결과로 저장한다.
- `app/research/standalone.py`는 거래 앱과 계좌/주문 라우터를 포함하지 않는 루프백 전용 서버다. 기존 `.env`를 읽지 않고 표준/환경 지정 PAPER·LIVE DB 경로와 충돌하는 연구 DB를 거부한다.
- `scripts/install-research.ps1`는 `.venv`에 고정 의존성을 설치하고 OCR 영어/한국어 모델 SHA-256을 확인해 설치한다. 기존 모델이 불일치하면 덮어쓰지 않고 중단한다. `scripts/run-research.ps1`은 localhost에서 연구 전용 서버만 실행한다. `docs/research-quickstart.md`에 CSV 계약, 권리 확인, 실행 및 범위를 기록했다.
- 추가 검증: 연구 전용 앱 시작/종료와 거래 경로 부재, 연구 DB 분리, PAPER 관측 중복방지·성숙 성과를 임시 로컬 DB/합성 자료 테스트로 확인했다. PowerShell 스크립트 파서 검증도 통과했다.
- 미완료 인수 항목은 실제 데이터 권리와 역사 제공 범위 확인, 기업행사/상장폐지/거래정지/주문 체결의 충실한 백테스트, 고정 평가 기준을 둔 권리 확인 데이터의 OOS 검증, 2번째 PC 재현이다. 따라서 기능의 오프라인 경로는 구현됐지만 프로젝트 완료를 선언할 수는 없다.
- 최종 자동 검증: `python -m unittest discover -v` 433개 통과. `node --check app/static/app.js`, `node tests/test_dashboard_ui.cjs`, 연구 Python 컴파일, `python -m pip check`, PowerShell AST 파싱, `git diff --check` 통과. 테스트 데이터와 DB는 임시 로컬 자료만 사용했다.
- 후속 보완: `adjusted_close`를 선택 입력으로 추가해 특징·전방 라벨·백테스트 수익을 같은 총수익 조정 가격으로 계산한다. 원 종가만 올린 경우 기업행사 조정은 보장하지 않으며, 조정 데이터는 기준 시점 이용 가능 버전이어야 한다. 이 추가 보완은 별도 단위 테스트 중이다.


### Final verification and remaining PRD conditions (2026-10-30)

- Full suite `python -m unittest discover -v`: **433 tests passed** (287.53 seconds, exit code 0), including the new split-adjusted price regression test.
- Frontend `node --check app/static/app.js` and `node tests/test_dashboard_ui.cjs` passed. `python -m pip check` passed. `git diff --check` reported no errors (only CRLF conversion notices for `.gitignore` and `requirements.txt`).
- Verified the separate research-only standalone app against a temporary database: home and status endpoints returned 200; the LIVE status route returned 404; temporary runtime data was removed. No real Toss account or order submission was used.
- PRD acceptance conditions still needing external evidence: confirm data licensing and point-in-time provider; realistic treatment of suspensions, delistings, fills, missed fills, liquidity and transaction taxes; pre-register performance thresholds and evaluate on an independent out-of-sample period; reproduce installation on a second PC.
- Therefore, the local research implementation and its current tests are complete for the implemented scope, but full PRD / investment-evidence completion is not claimed. Model outputs remain research candidates and are not connected to recommendations or trading.



### 시계열 검증 보강 (2026-10-30)

- 미래 수익 라벨 기간을 종목별 행 수가 아닌 스냅샷의 공통 거래일 축으로 고정했다. 기간 중 누락·정지 구간을 건너뛰지 않으며, 정산 자료가 없는 상장폐지·자료 종료 표본은 라벨에서 제외한다.
- 가격 스냅샷에 `delisted` 표시를 추가했다. 상장폐지 정산 가격을 넣으면 라벨은 정산 시점에 끝나고 남은 목표 기간은 현금으로 보유한 것으로 처리한다. 정산 뒤 추가 가격 행은 거부한다.
- 기준 백테스트는 거래정지 중 마지막 거래 가능 가격으로 평가하고, 거래 재개 후 첫 거래 가능 종가에 청산한다. 거래일에 사용 불가능했던 가격과 명시적 정산 없이 끝난 종목이 있으면 실행을 거부한다.
- 진입 비용을 자금 한도 안에서 차감하고, 청산 비용을 포함한 순수익률을 계산한다. 주식 수 단위·거래량에 따른 부분체결·미체결, 가격제한폭, 배당 현금흐름은 아직 구현하지 않았다.
- 검증: `python -m unittest discover -v` **443개 통과**. 추가로 연구 전용 44개 테스트, UI CSV 검사, `pip check`, PowerShell AST, `git diff --check`를 통과했다.
- 남은 PRD 수용 조건: 자료 이용권과 point-in-time 공급원 확정, 산업별 후발주 회복 전략·비교 기준 구현, 실제 체결·유동성·세금 시뮬레이션 보강, 모델 활성화 기준 사전 등록, 두 번째 PC 재현이다.



### Follow-up: point-in-time quality and execution scenarios (2026-10-30)

- Added a separate `laggard_recovery` training task using point-in-time recovery labels. It uses chronological purged splits and persists hashed artifacts as `candidate_only`.
- Added `industry_equal` and `market_index` baselines. Marked benchmark rows are stored in the same hash-addressed snapshot but excluded from stock features, labels, and equity strategies; industry allocations are equalized before stock weights are assigned. API tests verify the baseline routes and benchmark isolation.
- Added an optional point-in-time fundamentals CSV to price snapshots and a separate `laggard_quality` strategy. It filters gap-ranked laggards by positive net income/cash flow, debt/equity and P/E limits, and freshness. Same-day publication dates are excluded until the next session. Missing, stale, future, invalid, or unmatched observations fail closed. Thresholds remain provisional research parameters.
- Added a `volume_limited` execution model. It uses whole-share quantities, daily volume participation caps, limit-up buy blocks, sell retries after limit-down/suspension/insufficient volume, configurable entry delay, dividend cashflows, and sell tax. Results include shares, partial fills, unfilled attempts, dividends, and taxes. Optional validated OHLC supports intraday-low drawdown marking without inventing an intraday execution path. Synthetic checks cover cash accounting, delayed exits, and intraday drawdown.
- Final automated verification: `python -m unittest discover -v`: **455 tests passed** (157.702 seconds). `node --check app/static/app.js`, `node tests/test_dashboard_ui.cjs`, Python compilation, and `python -m pip check` passed. `git diff --check` has only CRLF conversion notices.
- Remaining requirements for full PRD completion: confirm a licensed point-in-time provider and data-version rights; compare on independently sourced data; validate rather than assume financial/fee/tax thresholds; model intraday execution paths, order-book queues and market-specific price-limit rules; preregister independent out-of-sample acceptance criteria; reproduce setup on a second PC. Research candidates do not activate and no research route sends orders.


### Follow-up: PDF industry assessment features and regression verification (2026-10-30)

- Connected persisted, reviewed industry assessments to optional time-series model inputs. The additional inputs are the complete six-dimension growth score and independent-source count. Same-day/future assessments are unavailable, stale or missing scores are omitted, and incomplete assessments cannot provide a growth score.
- Kept the original four-feature candidate unchanged by default. PDF-feature runs use a distinct model version, record the added feature list and input/implementation hashes, and remain candidate_only. Added a dashboard checkbox to request this comparison explicitly.
- Added point-in-time, fail-closed model, and API integration coverage. The targeted research API/model/time-series suite passed: 63 tests. Full regression: python -m unittest discover -v passed **462 tests** in 172.610 seconds. node --check app/static/app.js, node tests/test_dashboard_ui.cjs, Python compilation, python -m pip check, and git diff --check passed; Git emitted only line-ending conversion notices.
- Project completion remains conditional on external evidence: confirm licensed point-in-time datasets and provider versioning; validate event, liquidity, queue, fill and market price-limit assumptions against a chosen venue; preregister acceptance thresholds and evaluate on untouched independent data; reproduce installation on a second PC. This implementation is a local research tool, and its models remain inactive with no connection to recommendations or order submission.


### Standalone research workspace UI (2026-10-30)

- The isolated research server now serves its own browser workspace at the root URL, with static assets under /research-assets. It supports PDF upload and page review, industry evidence/assessment, company mappings and eligibility snapshots, local price/financial CSV import, strategy backtests, recovery labels, candidate model evaluation with optional PDF features, and isolated PAPER observations/outcomes.
- The UI only calls /api/research. The standalone application still has no /api/v1 trading routes and rejects trading DB paths. The quickstart now points directly to the workspace.
- Verification: standalone UI/API integration tests verify HTML and JS/CSS serving and a 404 for the trading orders route. Full python -m unittest discover -v passed **463 tests** in 160.503 seconds. Targeted research suite: 76 passed. JavaScript syntax checks, Python compilation, dependency health, and diff whitespace checks passed. Tests used temporary local databases and synthetic data.
- Remaining acceptance gates are external to this local implementation: establish data license and historical point-in-time coverage; have an authorized reviewer compare representative PDF numbers, units and footnotes with originals; pre-register model acceptance criteria and evaluate licensed untouched data; validate venue-specific fills, fees and corporate-action data; and reproduce the setup on a second PC. No live account, real order, external data fetch or .env secret was used.


### Model experiment governance and lifecycle (2026-10-30)

- Research schema v10 records an immutable experiment plan, locked price snapshot hashes, PDF assessment input hashes, variants, parameters and evaluation gates. Each snapshot can only belong to one registered plan; after registration, ad-hoc model analyses, PAPER observations and attempts to re-gate the same data are rejected.
- Candidate runs are linked to their reserved experiment slots transactionally and each dataset/variant slot can be filled once. PDF-feature training checks that evidence hashes still match the pre-registration snapshot. The experiment is evaluated automatically only after all locked slots are filled.
- A candidate can be reviewed only when its experiment passes. Review, research-only activation, replacement and restore are audit logged. Scoring is exposed only for the explicitly selected research model and reports an uncalibrated score; status continues to assert no calibration and no connection to trading or recommendations.
- The standalone research UI exposes experiment pre-registration, candidate review, model activation/restore and feature scoring. A synthetic end-to-end API test checks all lifecycle steps plus post-registration analysis/re-gating/observation blocks.
- Verification: targeted schema/lifecycle/candidate/PAPER checks passed, including the extended preregistration test. Full `python -m unittest discover -v`: **464 tests passed** (172.180 seconds). Research and main JavaScript syntax checks, `node tests/test_dashboard_ui.cjs`, `python -m compileall -q app tests`, `python -m pip check`, per-file PowerShell parser checks and `git diff --check` passed. Git emitted only line-ending conversion notices.
- Full project completion still depends on external acceptance evidence: rights and point-in-time coverage for licensed datasets; human comparison of PDF figures/units/footnotes; threshold approval and out-of-sample evaluation on untouched licensed data; venue-specific execution validation; and installation reproduction on a second PC. Local tests use synthetic data and do not establish investment performance. Research model scores remain uncalibrated and disconnected from recommendations and trading.


### Point-in-time scoring from a local snapshot (2026-10-30)

- Added a localhost-only research prediction endpoint. It requires the selected model to be active, a local price snapshot, symbol, and explicit as-of date with an available non-suspended price row.
- Builds the exact baseline or PDF feature contract from prices and reviewed industry assessments that were available by the requested date; refuses missing history/peers/PDF evidence instead of substituting values. Scores remain uncalibrated and are explicitly marked disconnected from recommendations and trading.
- Prediction records are stored idempotently in the separate research analysis log with snapshot, feature, model artifact, time-series implementation and scoring implementation hashes. The active-model check is repeated inside the write transaction to reject a model switched out while prediction was being computed.
- The standalone research workspace now offers point-in-time scoring from the selected snapshot. Synthetic integration coverage exercises baseline and PDF-feature models, duplicate requests, and the complete pre-registration/review/activation/restore flow.


### PDF page text coordinates (2026-10-30)

- Added PDF-point text fragment coordinates, font size, page dimensions and a bounded/truncated marker to page evidence. OCR pages are explicitly marked as coordinate-free so OCR layout is not misrepresented as native PDF geometry.
- Added a schema v11 migration and exposed layout metadata in evidence API responses and the local review UI. Coordinate extraction is a navigation aid only; it does not validate table cells, units, or footnotes.
- Visual inspection of a local 41-page semiconductor report found a table visible on rendered page 6 but missing from PyPDF's layout text (839 characters). The existing PDFium text layer recovered table row values including 20.1% and 30.5%; added it as supplemental review text when it materially adds tokens. It is still linearized and requires human verification.
- Assessment input hashes for model scoring now exclude date-only PDF assessments on or after the requested as-of date. The synthetic integration test adds later evidence and confirms a replay still returns the immutable original prediction.
- Focused schema/PDF/worker/OCR/API regressions passed. Full regression `python -m unittest discover -v`: **466 tests passed** (185.023 seconds). Research/main JavaScript syntax checks, dashboard UI check, Python compilation, `pip check`, and `git diff --check` passed; Git reported only line-ending conversion notices.


### Model-scored independent PAPER observations (2026-10-30)

- Extended isolated PAPER observations to optionally use the active, reviewed research model. Per-industry top-K selections retain exact point-in-time features and uncalibrated scores plus the model artifact version/hash and, for PDF candidates, a strictly as-of-limited industry-assessment hash.
- Observations freeze initial virtual budget, allocation ratio, total allocated budget, and per-selected-symbol allocation. The result explicitly records that no orders were sent. Mature outcomes continue to be stored separately against the frozen selected symbols and cost assumptions.
- The active-model condition is checked both before computation and in the SQLite write transaction. The local UI exposes optional model selection and budget assumptions; leaving the model ID blank retains the relative-strength observation flow.
- Synthetic integration coverage verifies baseline and PDF-model PAPER observations, budget division, idempotent deduplication, model metadata, and rejection after a model is deactivated. Full `python -m unittest discover -v`: **466 tests passed** (182.504 seconds). Research/main JavaScript syntax checks, dashboard UI check, Python compilation, and `pip check` passed. `git diff --check` reported only CRLF conversion notices.


### Cross-PC reproducibility manifests (2026-10-30)

- Added an offline manifest CLI that records Python/OS, pinned dependency versions, hashes of research code and requirements, installed OCR model hashes, explicitly named input file hashes/sizes, and caller-supplied numeric result metrics. It never reads `.env`, SQLite databases, or model serialization files.
- Added a comparison command that requires identical runtime/dependency/code/OCR/input fingerprints and compares numeric metrics against an explicit absolute tolerance (zero by default). Manifest creation refuses to overwrite an existing output.
- Added isolated synthetic tests for passing within tolerance, rejecting changed inputs/runtime/results, and validating portable labels/tolerance. Focused test result: **3 tests passed**.
- Added the two-PC procedure in `docs/research-reproducibility.md`. A second PC is not available in this environment, so cross-machine acceptance itself remains pending; the local tool and comparison logic are implemented.
- Final local regression after this addition: `python -m unittest discover -v` **470 tests passed** (181.474 seconds), including CLI manifest creation/comparison; `python -m compileall -q app tests`, `python -m pip check`, research/main JavaScript syntax checks, dashboard UI check and `git diff --check` passed. Git only reported line-ending conversion notices.
- A follow-up audit found the initial comparer omitted OCR model hashes and accepted non-finite metric values. It now compares OCR hashes, records machine architecture, and rejects NaN/infinite metrics or tolerance; focused reproducibility tests cover these cases.

### PDF job retry (2026-10-30)

- Added an authenticated-local retry endpoint for the current failed PDF extraction job. It re-hashes the retained PDF before queuing, records each attempt as a new job, updates the document's current job pointer atomically, and deduplicates repeat requests by idempotency key.
- The job status response reports retryability only for the current failed job; the PDF panel offers retry for failed documents. The worker independently re-hashes every PDF immediately before extraction to guard against changes after upload and API verification.
- Synthetic repository/API/worker tests cover retry, duplicate submission, superseded jobs, tampered source rejection and the no-extraction integrity fail-closed path. Nine focused retry/reproducibility tests passed.
- Final full local regression: `python -m unittest discover -v` **474 tests passed** (178.818 seconds), including the research API and worker integrity paths. Python compilation, research JavaScript syntax and `git diff --check` passed; only line-ending conversion notices were reported.

### PDF job cancellation (2026-10-30)

- Added an atomic cancel transition for queued PDF extraction jobs and a local UI action. A cancellation racing with worker claim is serialized in SQLite: queued work cancels; already-running extraction returns a conflict because the OCR subprocess is not safely interruptible.
- Cancelled jobs remain in history, are shown as retryable, and can be retried as a new idempotent job after the PDF hash is confirmed. Synthetic tests cover repeat cancellation, running-job rejection, API cancellation and subsequent retry.
- Three focused cancellation/retry tests, Python compilation, research JavaScript syntax and `git diff --check` passed. Full regression after this addition: `python -m unittest discover -v` **476 tests passed** (185.251 seconds); the full suite includes cancellation, retry, hash-integrity, research API, and existing trading safeguards. `pip check` also passes.

### Backtest sample and uncertainty descriptors (2026-10-30)

- Cost-only and volume-limited backtests now expose trade sample count, rebalance cohort count, mean/dispersion and empirical 5th/95th percentile of net trade outcomes, turnover relative to initial cash, and fraction of supplied sessions with an open portfolio.
- The response explicitly labels trade dispersion as empirical and not a confidence interval or forecast; it does not imply independent trades or validated predictive performance. Empty and singleton samples are represented without fabricated statistics.
- Time-series tests verify the descriptors for both execution models; the synthetic API integration also verifies these fields persist and return for both cost-only and volume-limited runs. Focused time-series suite: 29 tests passed; API integration passed. Full `python -m unittest discover -v`: **476 tests passed** (178.362 seconds). Python compilation, research JavaScript syntax, `pip check`, and `git diff --check` pass; only Git line-ending notices remain.

### Local source-document exclusion (2026-10-30)

- The user-provided `pdf/` folder was not ignored by Git, so source reports could be accidentally included in a later commit. Added `/pdf/` to `.gitignore`; no document was read, moved or modified during this change. `git check-ignore` confirms the directory is now excluded.

### Research API browser-boundary regression (2026-10-30)

- Added direct research-router checks for a rebinding hostname, foreign read Origin, foreign mutation Origin, and cross-site mutation. All are denied with HTTP 403 before touching repository data.
- Focused boundary test passed. Full regression after adding it: `python -m unittest discover -v` **477 tests passed** (177.666 seconds). The research boundary test passed in that suite alongside PDF, timeseries, PAPER, model lifecycle, and existing trading regression coverage.

### PDF geometric table candidates (2026-10-30)

- Added a conservative grouping pass over native PDF text-region coordinates. Repeated x/y aligned fragments are exposed as table review candidates with row/cell text and x positions. Every candidate is explicitly `needs_review` and `verified_cell_grid=false`; the heuristic does not certify column semantics or numerical values.
- The evidence review UI surfaces candidate tables, while preserving original text/coordinates. OCR-only pages remain coordinate-free and do not receive fabricated table geometry.
- Synthetic tests verify repeated rows group, single-column prose does not become a table, native/OCR coordinate semantics remain intact, and API evidence returns table candidates. Focused layout/API tests passed. Full `python -m unittest discover -v`: **479 tests passed** (179.750 seconds), covering this addition and all prior research/trading regression tests.

### Per-page PDF job progress (2026-10-30)

- PDF extraction now reports progress after each native-text page, OCR page attempt, and layout page. The worker persists progress and heartbeat timestamps while the extraction thread continues; failure to record progress is logged without discarding completed extraction work.
- The documents API includes current job progress and the local PDF list displays the percentage while processing. Completion still records 100%; queued cancellation and source-hash checks are unchanged.
- Focused synthetic tests verify native/OCR progress increments, worker persistence at intermediate values, final completion, and document-list API visibility. These passed. Full `python -m unittest discover -v`: **480 tests passed** (187.991 seconds); Python compilation, dependency check, research JavaScript syntax checks and `git diff --check` pass (Git only reports line-ending conversion notices).

### Large snapshot request responsiveness (2026-10-30)

- Kept price-bar validation, financial-observation validation, canonical serialization, and content-hash generation for dataset uploads off the FastAPI event-loop thread using `asyncio.to_thread`.
- Extended the synthetic snapshot/features/backtest API regression to assert the snapshot preparation runs on a worker thread. Focused API test passed.
- Full regression: `python -m unittest discover -v` **480 tests passed** (188.211 seconds). `compileall`, `pip check`, `node --check app/static/app.js`, and `git diff --check` passed; Git reported only LF-to-CRLF notices.

### Installed OCR pipeline integration check (2026-10-30)

- Confirmed the installed Korean/English OCR engine and model files are discoverable by the research service. Added a synthetic image-only PDF integration test that runs PDFium rendering and the real Tesseract subprocess, then checks recognized text and OCR page status.
- Focused integration check passed with recognized text `SYNTHETIC OCR 2026`. The test skips when OCR dependencies or language models are absent, while existing mocked tests continue to cover fallback behavior portably.
- No supplied PDF or user data was used; generated image/PDF files are removed by the test.

### Research CSV upload contract validation (2026-10-30)

- Enforced the documented 12 MiB per-file and 50,000 data-row limits in the shared research CSV reader, covering both price and optional financial CSVs before API submission.
- Added a lightweight synthetic browser-script harness that submits an oversized file and a 50,001-row CSV, verifies clear validation messages, and confirms neither is POSTed. `node tests/test_research_ui.cjs` passes.
- Final code regression after the OCR integration test: `python -m unittest discover -v` **481 tests passed** (187.861 seconds). Research/main JavaScript syntax, both UI smoke suites, Python compilation, `pip check`, PowerShell parser checks and `git diff --check` passed. The CSV JavaScript limit change was verified separately by its UI harness and syntax check.

### Original PDF page review preview (2026-10-30)

- Added a localhost-only page preview endpoint for evidence review. It resolves only hash-shaped stored filenames inside the configured document directory, hashes the bytes it will render to avoid a file-swap race, returns a bounded-size PNG for the requested page, and uses no-store response headers.
- The evidence UI now lets reviewers open the corresponding rendered original page beside extracted text, OCR output, coordinates, and table candidates. The endpoint does not expose the stored PDF bytes to the browser.
- Synthetic API checks verify PNG output, page-range rejection, tamper rejection, and standalone UI wiring. Targeted preview/standalone suite: **4 tests passed**.
- Full regression after the preview endpoint and verified-byte rendering: `python -m unittest discover -v` **482 tests passed** (187.360 seconds). Python compilation, dependency check, research/main JS syntax, research CSV UI harness, dashboard UI harness, PowerShell parser checks, and `git diff --check` passed; Git emitted only LF-to-CRLF notices.

### External acceptance still required

- Confirm redistribution/use rights and full point-in-time coverage for production price, financial and industry datasets; no licensed source was supplied for this local synthetic validation.
- Have a domain reviewer compare all PDF-derived numbers, units, dates and footnotes with rendered originals. OCR/layout assists navigation but is not a substitute for that review.
- Preregister the evaluation gates and run the untouched chronological out-of-sample evaluation on approved data; no predictive performance claim is established by synthetic tests.
- Execute the documented manifest procedure on a second PC with the same approved code and input snapshots. This environment can validate comparison logic only.
- Validate venue-specific fills, corporate actions, delisting settlement and time-varying fees/taxes before treating close-price backtests as execution evidence.

### Folder automation extension, stages 1–2 (2026-10-30)

- The new eight-stage plan is saved in [research-folder-automation-plan.md](research-folder-automation-plan.md); implementation checkpoints and validation evidence are in [research-folder-implementation-status.md](research-folder-implementation-status.md).
- Stage 1 adds a versioned research taxonomy/rubric, a structured analyzer interface, exact source-quote checks, a local explicit-mention retrieval baseline, and labeled synthetic retrieval measurements. Semantic interpretation and automatic scoring remain stages 3–4.
- Stage 2 adds localhost folder registration, bounded recursive PDF discovery, durable batch/file metadata in research schema v12, stable-file checks, content deduplication, failure isolation, restart recovery, ingestion cancellation, and a folder workspace UI linked to existing PDF extraction/review.
- No external analysis provider, trading repository, broker, or order route is used by folder collection. Validation uses synthetic PDFs and temporary research databases.
