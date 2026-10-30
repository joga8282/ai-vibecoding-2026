# 로컬 연구 서버 빠른 시작

연구 서버는 자동매매 앱과 별도 프로세스로 실행됩니다. 연구 전용 FastAPI 앱에는 주문·계좌 라우터가 없고, 기본 저장소는 `data/research/research.db`입니다. 기존 `.env`를 읽거나 만들지 않습니다.

## 설치와 실행

PowerShell에서 프로젝트 폴더로 이동한 뒤:

```powershell
.\scripts\install-research.ps1
.\scripts\run-research.ps1
```

?????? `http://127.0.0.1:8010/`? ?? PDF ????? ????? ?????????ML ????? PAPER ??? ???? ?? ?? ??? ?????. API ??? ???? `/docs`?? ??? ? ????. ??? ????? ?? ?? PowerShell?? `Ctrl+C`? ????.

PAPER/LIVE 매매 앱과 같은 연구 DB를 동시에 열지 마세요. 연구용 DB와 문서 경로를 바꾸려면 서버 시작 전에 `RESEARCH_DATABASE_PATH`, `RESEARCH_DOCUMENTS_PATH` 환경 변수를 별도로 설정합니다. 서버는 표준 PAPER/LIVE DB 경로와 환경에 지정된 `DATABASE_PATH`, `LIVE_DATABASE_PATH` 충돌을 거부하며, 이미 존재하는 비연구 SQLite 파일도 열지 않습니다.

## 가격 CSV

헤더는 다음과 같습니다.

```csv
symbol,industry_id,day,close,adjusted_close,available_at,suspended,delisted
000001,synthetic-sector,2024-01-01,100.0,100.0,2024-01-01,false,false
```

- `day`, `available_at`은 `YYYY-MM-DD` 형식입니다. 이용 가능일이 관측일보다 늦으면 해당 기준일 특징에서 제외하고 실제 이용 가능일부터 반영합니다.
- `delisted=true` 행의 `close`는 공급원에서 확인한 최종 현금 정산 주당 가치여야 합니다. 정산 행 뒤에는 같은 종목의 가격 행을 둘 수 없습니다. 데이터 마지막 날짜에 행이 없는 종목은 명시적 정산 행으로 끝나야 합니다. 이 메타데이터가 없으면 백테스트는 해당 데이터셋을 거부합니다.
- 날짜별 종가 1개를 사용합니다. 중복 종목·날짜, 0 이하 가격, 잘못된 데이터는 거부합니다.
- `adjusted_close`는 선택 열입니다. 제공한다면 분할·배당을 반영한 총수익 조정 종가여야 합니다. 이 필드는 가격 특징·라벨·백테스트 수익 계산에 일관되게 사용합니다. 과거 기준 시점에 이용 가능했던 조정 데이터 스냅샷인지 사용자가 확인해야 합니다. 제공하지 않으면 원 종가로 계산하며 기업행사 효과가 빠질 수 있습니다.
- 미래 라벨의 기간은 스냅샷에서 관측되는 공통 거래일 축으로 계산합니다. 해당 기간 안에 종목 가격 행이 빠지거나 거래정지된 경우, 이후 거래일로 건너뛰어 라벨을 만들지 않고 해당 표본을 제외합니다. 명시적인 상장폐지 정산 행이 있으면 해당 가격으로 청산하고 남은 기간 현금으로 보유한 것으로 라벨링합니다.
- CSV 크기 상한은 12MB이고 데이터 행 상한은 50,000입니다.
- 대시보드에서 출처와 권리 근거를 기록하고 사용 권한 확인란을 체크해야 저장됩니다. 체크 표시는 사용자의 확인 기록이지 제공원의 라이선스를 자동 검증하지 않습니다.
- 연구 DB는 스냅샷 원문과 해시를 보존합니다. 스냅샷을 갱신하려면 새 파일을 등록합니다.

## 분석 범위와 해석

시점 특징, 산업 리더 기준선, 미래 정답 라벨, 시간순 로지스틱 후보 평가를 실행할 수 있습니다. 후보는 `candidate_only` 상태로만 저장되고 활성화·예측·주문에 연결되지 않습니다. 별도 후발주 회복 라벨은 과거 수익률로 주도주 바스켓을 고정하고, 초기 격차·후속 절대수익·업종 초과수익·격차 축소를 각각 저장합니다. 회복 판정은 후보 수익이 양수이고 주도주 바스켓도 하락하지 않은 경우에만 격차 축소를 성공으로 봅니다. 백테스트 전략 선택에서 주도주 바스켓과 격차 단독 후발주 바스켓을 동일 기간·비용으로 실행해 비교할 수 있습니다. 격차 단독은 업종 주도주를 먼저 제외하고 양의 격차가 가장 큰 종목을 고르며, 재무 품질 필터는 적용하지 않는 진단 기준선입니다. 라벨은 공통 관측 거래일 축으로 기간을 고정하며, 기간 중 가격이 빠지거나 거래정지된 표본은 건너뛰어 더 늦은 성과로 대체하지 않습니다. 명시적 상장폐지 정산은 그 가격으로 청산합니다. 백테스트는 다음 관측일 종가 진입, 종가 기준 보유·청산, 진입 비용을 예산에 포함한 자금 계산과 매일 평가를 적용하며 거래정지 시 거래 재개까지 보유합니다. 거래일 당시에 이용 가능하지 않았던 가격 데이터나 최종 정산 정보 없이 끝나는 종목이 있으면 실행을 거부합니다. 다만 거래량에 따른 부분·미체결, 가격제한폭, 배당금 현금흐름, 장중 체결 지연은 아직 완전하게 모델링하지 않습니다. 결과는 실제 성과 근거가 아닙니다.

PDF OCR 결과와 산업 점수는 사람이 원문·수치·단위·발행 시점을 확인해야 합니다. 근거 검토 이후 문서의 발행기관·발행 시각·이용 가능 시각을 기록해야 산업 점수 등록을 진행할 수 있습니다. 확인되지 않은 미래 공개 근거와 기업 연결은 후보 대상에서 제외됩니다.

실제 공급원 권리·과거 시점자료가 확인되기 전까지 실제 보고서에 의한 수익성·예측 성능 검증으로 해석하지 않습니다. 네트워크 데이터 수집, 계좌 접근, 거래 주문은 연구 서버에서 제공하지 않습니다.


## Folder collection

파일 목록은 페이지당 10개씩 표시합니다. 이전·다음으로 이동하며 상태 새로고침 후에도 선택한 페이지가 유지됩니다. ‘전체 추출 중지’는 모든 연구 폴더의 수집·추출 대기열을 보존한 채 일시 중지하고, 처리 중인 문서는 현재 페이지가 끝난 뒤 중지합니다. ‘추출 재개’로 다시 실행하며 중단 문서는 처음부터 추출합니다. 완료된 문서 결과는 유지되고, 중지 상태는 서버 재시작 후에도 유지됩니다.

폴더 수집·추출은 연구실 상단의 ‘폴더 일괄 수집·추출’에서 시작합니다. 로컬 폴더의 절대 경로와 하위 폴더 포함 여부를 저장한 뒤 수집 버튼을 누르세요. 파일별 등록·중복·대기·실패와 페이지 추출 결과가 표시되며 ‘추출 페이지 보기’로 근거를 열 수 있습니다. 동일 파일은 재사용하고 내용이 변경된 파일은 새 버전으로 남깁니다. 현재 단계는 일괄 수집·추출이며 문맥 기반 산업·기업 의미 분석과 자동 점수는 후속 단계입니다. 단계별 상태는 [구현 상태](../research-folder-implementation-status.md)를 참고하세요.

## Recovery model candidate

The model training endpoint accepts `task: "leader"` (default) or `task: "laggard_recovery"`. The recovery candidate uses the persisted recovery target and the same chronological purged train/validation/test process. It is stored as `candidate_only`; no activation, inference, recommendation, or trading path consumes it. Use enough history to preserve both positive and negative examples in every split.


## Point-in-time financial quality comparison

Price snapshot upload may include an optional financial CSV with columns `symbol,period_end,available_at,net_income,operating_cash_flow,debt_to_equity,price_to_earnings`. Rows must match a price symbol and a reporting period cannot end after its availability date. Date-only releases on the signal date are excluded until the next session because intraday release time is unknown. The `laggard_quality` backtest compares the gap-ranked laggards after requiring positive net income and operating cash flow, debt/equity at or below 2.0, P/E from 0 to 50, and a latest observation no older than 550 days. The thresholds and implementation hash are recorded with each run and can be changed in the dashboard. Missing or stale records fail closed and are counted. These defaults are research parameters, not validated investment rules; validate point-in-time source versions and preregister thresholds before evaluating an untouched test period.


## Volume-limited execution scenario

Price CSV may also contain `volume` (whole shares), `limit_up`, `limit_down`, and `dividend_per_share` (cash per share on that date). Select `volume_limited` to require volume on every supplied price row, size orders in whole shares, cap daily fills by `max_volume_participation`, reject buys marked limit-up, and retry sells while limit-down, suspended, or volume-constrained. Set `entry_delay_sessions` to delay fills after a signal. Actual sale notional incurs the configured sell tax; recorded per-share dividends are credited for shares held on the ex-date. The result records shares, partial fills, unfilled attempts, dividends, and sell taxes.

This is a close-price scenario model. When a complete OHLC range is provided, the daily low contributes to drawdown marking, but the model does not reconstruct intraday execution paths, order-book queues, market impact, or exchange-specific price-limit formulas. Corporate actions missing from source data and time-varying tax/fee schedules are also outside scope. When dividends are supplied, use raw `close` for execution; `adjusted_close` remains for signal ranking and is not also used to book cash dividends. The scenario is local research evidence, not a claim of executable or historical broker fills.

## Point-in-time model scoring

The model registry panel can score a selected symbol from the currently selected local price snapshot and an explicit as-of date. The date must have an available, non-suspended price row for the symbol; feature history and reviewed industry assessments are restricted to information available by that date. Predictions are stored in the isolated research analysis log with dataset, feature, model artifact, and code hashes. Repeating the same idempotency key and input returns the stored result. The output is an **uncalibrated research score**, not a probability or investment recommendation. Prediction routes are localhost-only and are not connected to trading or recommendation services.

The PAPER observation panel can optionally use the active reviewed research model. It freezes the ranked point-in-time feature rows, uncalibrated scores, model and assessment hashes, initial virtual budget, allocation ratio, and per-symbol virtual allocation. Repeated identical observations deduplicate. Later outcome recording evaluates the frozen selected symbols; no order, position, or trading account is created or modified.

## PDF page layout evidence

For PDFs with embedded text, the evidence API and document review screen also preserve each text fragment's PDF-point x/y position, font size, and page dimensions (origin at bottom-left). This helps a reviewer locate figures, table cells and footnotes in the original. OCR-only pages are marked as OCR with no coordinates; their recognized text must be checked against the rendered page before review. Coordinate extraction does not validate the meaning, units, or numeric accuracy of a table.

Open an evidence page's **원본 PDF 페이지 미리보기** disclosure to compare extracted/OCR text with a server-rendered PNG of that original page. The preview endpoint reads and hashes the stored PDF bytes, then renders that same verified byte snapshot for the requested page. It is localhost-only and does not serve the original PDF as active browser content.

When the PDFium text layer contains materially more tokens than PyPDF's layout extraction, that text layer is saved as supplemental page text. This recovers some vectorized table content that is absent from the primary text extraction. It remains linear reading-order text, not a verified cell grid; inspect the rendered source before approving any values.


## Strategy comparison inputs

Mark benchmark-index rows with `is_benchmark=true` in the price CSV. The `market_index` backtest uses only those rows; feature generation, forward labels, recovery labels, and equity strategies exclude them. `industry_equal` gives each available industry equal portfolio weight, then divides that industry's allocation equally across its eligible symbols. Supply the same point-in-time session history and cost/execution parameters for comparable runs.

## PDF industry assessment model feature

In the model panel, enable **PDF industry assessment features** to run a separate candidate with two additional inputs: the reviewed industry's growth score and independent-source count. Only complete six-dimension assessments with at least one independent source are eligible. An assessment is available starting on the day after its date-only as_of value, and expires after the configured maximum age. Rows without a current assessment are omitted; missing scores are never filled with zero. Baseline candidates keep their original four features. Both versions remain candidate_only; this comparison does not change recommendations or trading.
