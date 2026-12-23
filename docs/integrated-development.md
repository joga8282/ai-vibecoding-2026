

### 2026-12-22 산업별 전망 기반 4대 급등초입 엔진 백테스트 및 미래 급등주 발굴기 구축
- `scripts/jev_swing/sector_surge_study.py` 추가 및 보고서·대시보드(`docs/reports/2026-12-22-jev-sector-surge/{index.html,analysis.md,summary.csv,candidates.csv}`) 생성.
- 5개 교육 차트(`한화엔진`, `안랩`, `HD현대중공업`, `지니언스`, `테슬라`) 5/5 초입 포착 검증; 미국 `S1 산업전망+4엔진` 4.5년 `+180.7%`(SPY `+90.8%`의 2배, 샤프 `1.00`), 국내 `S0 차트4엔진` `+163.2%` / `S3R 산업전망+대하락되돌림+장세방어` `+112.6%`(샤프 `0.92`, MDD `-25.7%`). 단위 테스트 **35/35 통과**, JS 구문 검증 통과. PAPER 전용 유지.


### 2026-12-22 적자 제외·실적 개선 급등초입 및 대시세 꼭지 판별 백테스트 완료
- `scripts/jev_swing/earnings_surge_top_study.py` 추가 및 보고서·대시보드(`docs/reports/2026-12-22-jev-earnings-top/{index.html,analysis.md}`) 생성.
- 국내 흑자+실적개선(`G5`) 4.5년 `+259.2%`(3년 `+135.0%`), 6년 대시세 전수 조사(국내 540건 중앙값 3.51배·10배 이상 11.5% / 미국 228건 중앙값 3.22배·10배 이상 7.0%), 미국 `X4 꼭지점수+초급등강화` `+84.5%` / 국내 `X2 60일선 추세선 이탈` `+153.2%` 입증. 단위 테스트 **36/36 통과**, JS 구문 검증 통과. PAPER 전용 유지.


### 2026-12-22 한·미 최종 결승전 토너먼트 완료
- `scripts/jev_swing/grand_finale_tournament.py` 및 `docs/reports/2026-12-22-jev-grand-finale/{report.md,summary.csv}` 생성.
- 한국 최종 1위 `M1_CLOSEBET_FUND`(불리체결 1.5x `+272.9%`, 샤프 `1.65`, MDD `-15.3%`, 5/5 플러스); 미국 최고 수익 `F1_SPY35_M1_35_SURGE30`(불리 1.5x `+92.6%` SPY 최초 초과, 후반 `+49.4%`, MDD `-21.1%`) · 초저낙폭 1위 `M6_SPY50_M1_50`(샤프 `1.19`, MDD `-11.1%`). PAPER 전용 유지.


### 2026-12-22 텔레그램 브리핑 급등초입 레이더·꼭지점수 통합 및 발송 검증
- `scripts/jev_swing/telegram_cmd_bot.py`에 흑자·실적개선 4대 급등초입 후보 & 꼭지점수(0~100) 섹션 및 `/surge` 명령 추가, 단위 테스트 **37/37 통과**, 실전 텔레그램 `--notify ALL` 전송 확인. PAPER 전용 유지.


### 2026-12-22 4대 종합주가지수 60일 추세 지지/저항 검증 및 텔레그램 경보 통합
- `collect_index_channels.py`·`index_channel_gate.py` 추가 및 `telegram_cmd_bot.py` 최상단 장세 섹션에 코스피·코스닥 / S&P500·나스닥 60일 추세선 지지↔저항 위치(%)·경보 자동 표시 연동.
- 6년 지수 실증에서 코스피 `BEAR_RESISTANCE` 10일 `-1.03%`(승률 `35.8%`)·`BULL_BREAKOUT` `+2.35%`(승률 `63.9%`) 확인; 하드 차단 시 V자 돌파 손실(`+272.9% → +198.0%`)이 커 본진 `M1`은 유지하고 경보 레이어로 통합. 단위 테스트 **38/38 통과**. PAPER 전용 유지.


### 2026-12-22 4대 지수 5상태 추세반전(상승반전 돌파·하락반전 이탈) 검증 및 미국장 전 관문 돌파
- `scripts/jev_swing/reversal_channel_test.py` 신설 및 `index_channel_gate.py` 텔레그램 5상태 판별기(`🚀상승반전돌파`/`💥하락반전이탈`/`🔴저항막힘`/`🟢하단지지`) 연동.
- 4.5년 불리체결 1.5x 백테스트 결과: **미국 `R4(순수추세반전)`**가 `M1` `+75.1% → +88.7%`(샤프 `1.04`, MDD `-13.4%`) 및 **`M6 + R4` `+91.1%`(SPY `+90.8%` 초과, 샤프 `1.28`, MDD `-10.8%`)**로 미국 역대 최고 기록 달성. 한국은 `G0 M1`(`+272.9%`) 수익 1위 유지·`R2` 최저 MDD(`-13.2%`) 확인. 단위 테스트 **39/39 통과**. PAPER 전용 유지.


### 2026-12-22 한국 `K5_OR`·미국 `R4` 도전자 버그 패치 및 `Data-Lab`(6계좌) + `Decision Ledger` 구축
- `ai_ops.py` 패치: 한국 `K5_OR(AI>0 | rank>=55%)`로 543종목 음수차단 버그 해소 및 4.5년 불리 1.5x **`+323.8%`(샤프 `1.75`, MDD `-14.9%`)** 신기록 달성; 미국 `R4` 순수 추세반전 게이트 탑재(`M6 +91.1%`, 샤프 `1.28`, MDD `-10.8%`).
- `data_lab.py` 신설 + `run_daily_catchup.py`·`telegram_cmd_bot.py`(`/lab`) 연동: 6개 병렬 모의계좌 + 전수 판정 원장(`5·10·20일/MAE/MFE` 무누수 자동 채점). 25거래일 워밍업 실측 보유 `26종목`·청산 `60건`·판정로그 `1,524건` 확보. 단위 테스트 **40/40 통과**. PAPER 전용 유지.


### 2026-12-22 `Data-Lab v2` 12병렬 모의계좌·827전종목 확장 및 1년(250일) 무누수 기준선 구축
- `data_lab.py`를 12계좌(한국 6+미국 6 · 8~10슬롯 · 6~30일 회전) + `warmup_baseline`(250일 분리) vs `live_forward`(1개월 실시간 목표 `20일/200건/3,000행`) 구조로 업그레이드하고 `docs/reports/2026-12-22-jev-data-lab/report.md` 생성.
- 250일 실측 **`3,472건` 청산(월 `291.7건`) · `28,968건` 전수 판정 원장(`28,465건` 채점)** 달성 (`LAB_KR_R4_CHANNEL +36.8%`, `LAB_KR_PULLBACK_DIP +20.9%`, `LAB_US_R4_CHANNEL +19.1%`). 단위 테스트 **40/40 통과**. PAPER 전용 유지.


### 2026-12-22 텔레그램 3~4블록 짧은 카드 분리 및 한·미 장마감 일일 모의투자 결과 보고 연동
- `telegram_cmd_bot.py`에 `format_market_brief_blocks`·`format_paper_close_report_card`·`/paper` 추가; `kr_close`(16:00 KST) 및 `us_morning`(07:30 KST) 마감 후 각 4개 짧은 카드로 자동 분할 전송(4/4 모의투자 마감 보고 포함). 단위 테스트 **41/41 통과**. PAPER 전용 유지.


### 2026-12-23 급등초입 스캐너·`Data-Lab` `E4` 보강 및 무료 속보 뉴스·OpenDART 공시 점수화·악재 차단 통합
- `news_catalyst.py` 신설 + `earnings_surge_top_study.py`(`refresh_latest_surge_radar` · `E4`/단기테마열기·거래량신선도 랭킹) · `data_lab.py`(`E4` 2차 발사봉 & `live_forward` 뉴스 기록) · `refresh_daily_context.py`(일일 자동 재스캔) · `telegram_cmd_bot.py`(속보 헤드라인·악재차단) 통합.
- 실데이터 재스캔 검증: 한국 `#1 두산에너빌리티(034020, 🟢호재 +10 · 체코 원전 속보)` · `#2 현대건설` · `#3 한화오션`, 미국 `#1 ARM(🔥강한호재 +30)` 포착 확인. 단위 테스트 **42/42 통과**. PAPER 전용 유지.


### 2026-12-23 오후 2시 반(`14:30 KST`) 미상승 순환매·내일 급등유망주 자동 브리핑 구축
- `rotation_prelaunch.py` 신설(당일 `+5%↑` 기급등 자동 제외 실시간 필터), `kr_closebet` 스케줄 `14:30 KST` 변경(`run_daily_catchup.py`), 카드 3 및 `/next` 명령 통합(`telegram_cmd_bot.py`). 단위 테스트 **43/43 통과**. PAPER 전용 유지.


### 2026-12-23 한국 급등초입·순환매·`Data-Lab` 중소형주(`234종목`) 전면 편입 (`309 → 543전종목`)
- `earnings_surge_top_study.py`·`data_lab.py`·`rotation_prelaunch.py`·`telegram_cmd_bot.py`에서 한국 중소형주 234종목까지 전면 포착 및 `중소형·`/`중형·` 라벨 표시 적용(본진 `M1` 대형158은 보호 유지). 단위 테스트 **43/43 통과**. PAPER 전용 유지.


### 2026-12-23 추천종목 1개월 고상승률 패턴 추적기(`pick_tracker.py`) 구축 및 `Data-Lab` 신규봉 병합 보완
- `pick_tracker.py` 신설 + `run_daily_catchup.py`·`telegram_cmd_bot.py`(`/picks`, `4/4` 마감 카드) 연동 + `data_lab.py` `incoming/` 신규 일봉 자동 병합 보완. 단위 테스트 **44/44 통과**. PAPER 전용 유지.

### 2026-12-23 12:08 KST — 텔레그램 추천종목 토스증권 원탭 바로가기 링크 & 인라인 버튼 탑재
- `telegram_cmd_bot.py`에 KR(`A{6자리}`)/US(`{티커}`) 토스증권 HTML 종목 링크 + 카드 하단 2열 `📱 종목 토스` 버튼 추가(`disable_web_page_preview=True`, 평문 폴백 포함). 단위 테스트 **45/45 통과** 및 `kr_closebet` 실전 텔레그램 발송 완료. PAPER 전용 유지.

### 2026-12-23 16:08 KST — 간밤 미국장 수혜·뉴스 → 한국 차트바닥 대장주 TOP 3 (`us_to_kr_morning_bridge.py`) 구축
- 미국 8대 테마 간밤 강세·속보를 한국 543전종목 차트바닥 출발 구간(52주 바닥반전/박스압축·20일선·거래량·흑자·악재차단)으로 매핑해 아침 `08:30`(`kr_pre`)·`/morning`에 대장주 후보 TOP 3 자동 출력 및 `Pick Tracker` 1달 실측 연동. 단위 테스트 **46/46 통과**. PAPER 전용 유지.
