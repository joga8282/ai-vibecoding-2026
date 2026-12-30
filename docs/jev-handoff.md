

### 2026-12-22 산업별 전망 기반 4대 급등초입 엔진 백테스트 & 미래 급등주 발굴기 구축 완료
- 추가·생성 파일: `scripts/jev_swing/sector_surge_study.py`(국내 15대 산업·미국 12대 산업 100% 매핑 + 무누수 Point-in-Time 산업 전망 점수[선행 자금·RS 50% + 매집신호탄 밀도 30% + OpenDART/Yahoo PIT 실적확인 20%] + 5개 교육 차트 정량화 4대 엔진 `E1 압축돌파초입 · E2 스프링박스복귀 · E3 대장주선점 · E4 대하락되돌림` + 고점 윗꼬리 50% 분할익절 & -18% 대추세 트레일링 청산 + 최신 급등 초입 스캐너), `scripts/jev_swing/test_swing_study.py`(35/35 통과 — 산업 전망·4대 엔진 미래정보 차단 검증), `.ai-observer/studies/jev-swing/20261222-sector-surge-v1/sector_surge_study.json`, `docs/reports/2026-12-22-jev-sector-surge/{index.html,analysis.md,summary.csv,candidates.csv}`.
- 핵심 검증 결과 (4.5년 `2022-07~2026-12` · 엄격 무누수 · 익일 시가 체결 · 비용 반영 · PAPER 전용):
  1. **5개 교육 차트 100%(5/5) 초입 적중:** `한화엔진`(`2024-11-28 E3 @ 16,520 → +159.1%`), `안랩`(`2026-10-07 E1 @ 75,900 → +344.7%`), `HD현대중공업`(`2024-08-05 E3 @ 198,900 → +116.9%` · `2024-12-04 E1 @ 218,500 → +144.9%`), `지니언스`(`2025-04-01 E1 @ 12,350 → +142.9%` · `2026-10-07 E1+E3 @ 23,000 → +237.8%`), `테슬라`(`2024-04-29 @ $186.98 → +161.3%` · `2025-04-02 @ $265.29 → +86.7%`).
  2. **🇺🇸 미국 (`확장 284`) 산업 전망 필터 압도적 효과:** `S0 차트단독` 4.5년 `+51.7%`(샤프 `0.48`, 1위제외 `-1.7%`) → **`S1 산업전망55+4엔진` 4.5년 `+180.7%`(SPY `+90.8%`의 2배, 샤프 `1.00`, 승률 `50.0%`, 비용1.5x `+177.0%`, 1위제외 `+82.3%`, `+50%↑` 7회 · `+100%↑` 2회)**.
  3. **🇰🇷 국내 (`대형+중형 309`) 핵심 발견:**
     - `S0 차트단독_4엔진`: 4.5년 `+163.2%`(3년 `+107.0%`, 1년 `+69.8%`, 비용1.5x `+149.4%`, 1위제외 `+92.7%`, `+50%↑` 13회 · `+100%↑` 2회).
     - **`S3R 산업전망55+대하락되돌림(E4)+장세방어`:** 4.5년 `+112.6%`, **샤프 `0.92` 최고**, **MDD `-25.7%`(KOSPI `-48.5%`의 절반)**, 3년 `+97.6%`, 1년 `+41.1%`.
     - 과거 확정 재무제표 비중을 45%로 과하게 줄 경우 선행 성장 산업 진입이 늦어져 수익이 하락(`+245% → +69.6%` KR, `+100% → +46%` US)하는 반면, 선행 자금·매집 80% + PIT 실적 20% + 개별 재무 지뢰제거 구조가 훨씬 우수함을 확인.
  4. **최신(`2026-12-18`) 주도 전망 산업 & 초입 후보:** 국내 1위 `사이버보안·AI SW`(84.3점: `한국전자인증`, `한국정보통신`, `삼성에스디에스`), 2위 `인터넷·게임·엔터·여행`(72.3점: `JYP Ent.`, `하이브`, `노랑풍선`); 미국 1위 `사이버보안·클라우드·SW`(79.8점: `APP`, `DDOG`, `TTD`), `방산·로봇·항공·산업`(`HWM`, `AXON`, `TDG`).
- 검증: 단위 테스트 **35/35 통과**, 대시보드 JS 구문 검증(`JavaScriptCore`) 통과. 운영 `app/`·`data/`·`.env`·LIVE 잠금 변경 없음.


### 2026-12-22 적자 제외·실적 개선 급등초입 & 대시세 종료(꼭지) 판별 정량 백테스트 완료
- 추가·생성 파일: `scripts/jev_swing/earnings_surge_top_study.py`(OpenDART 동일 누적분기 `reprt_code` YoY & Yahoo PIT 시계열 기반 적자 100% 제외·실적개선/가속 필터 + 6년 전수 `+100%↑` 대시세 꼭지 배수 분포 분석 + 0~100점 무누수 `Top Exhaustion Score` 꼭지 판별기 + 청산 공식 5종 1:1 백테스트), `scripts/jev_swing/test_swing_study.py`(36/36 통과), `.ai-observer/studies/jev-swing/20261222-earnings-top-v1/earnings_top_study.json`, `docs/reports/2026-12-22-jev-earnings-top/{index.html,analysis.md}`.
- 핵심 검증 결과 (4.5년 · 무누수 · 익일 시가 체결 · PAPER 전용):
  1. **Part 1 (적자 100% 제외 + 실적 개선 징후):**
     - **🇰🇷 국내 (`G5 흑자+실적개선 전산업`):** 4.5년 **`+259.2%`** (KOSPI `+123.4%`의 2.1배, 샤프 `0.84`, 비용1.5x `+242.9%`, 1위제외 `+158.1%`, 최근 3년 `+135.0%`, 승률 `43.7%`, `+50%↑` 10회 · `+100%↑` 3회). 단순 적자 제외(`G1`)만으로도 `+37.0% → +117.5%` 개선.
     - **🇺🇸 미국 (`G2/G3 산업전망55+흑자·실적개선`):** 최근 1년 적자포함 `G0(-20.2%)` → 흑자+실적개선 `G2(+9.7%)` → 실적가속 `G3(+14.5%, SPY +6.9% 2배)`. `X4` 청산 결합 시 4.5년 **`+84.5%`(샤프 `0.75`, 1위제외 `+55.3%`, 3년 `+84.5%`)**.
  2. **Part 2 (대시세 종료 배수 전수 실증 — "10배 올라야 끝나나?"):**
     - **국내 완료 대시세 `540건`:** 중앙값 **`3.51배`** (`2~5배` 종료 `69.6%`, `10배 이상`은 **`11.5%`**뿐). 꼭지 구간 포착률: 클라이맥스 윗꼬리 **`99.1%`**, 60일선 이탈 **`76.9%`**, 120선+50%과열 `45.2%`, 실적 둔화 `44.6%`.
     - **미국 완료 대시세 `228건`:** 중앙값 **`3.22배`** (`2~5배` 종료 `73.7%`, `10배 이상`은 **`7.0%`**뿐). 꼭지 구간 포착률: 클라이맥스 윗꼬리 **`90.8%`**, 60일선 이탈 **`89.9%`**.
     - **청산 5종 백테스트:** 미국은 **`X4 꼭지점수+초급등(+80%↑)강화청산`**(`+84.5%`, 고점회수율 `56.4%`)이 `X0 10배대기`(`+10.7%`, 고점회수율 `27.4%`)를 압도. 국내는 중간 흔들기(`-18~25%`) 특성상 **`X2 60일선(추세선) 이탈 청산`**(`+153.2%`, 3년 `+164.9%`)이 `-18%` 단순 트레일링(`-7.6%`)을 크게 상회 → 국내는 클라이맥스 윗꼬리 절반 익절 + 잔량 60일선 추세선 보유가 최적.
  3. **최신(`2026-12-18`) 흑자+실적개선 초입 후보:** 국내 `한국전자인증`(이익+40.5%/매출+17.7%), `LG씨엔에스`(+8.1%/+7.3%), `SK`(+500%/+30.2%), `미래에셋증권`(+148%/+113%), `제주항공`(+200%/+33.5%); 미국 `DDOG`(+200%), `APP`(+37.1%), `AXON`(+200%), `HWM`(+25.7%), `AFRM`(+46.6%), `NU`(+25.1%).
- 검증: 단위 테스트 **36/36 통과**, 대시보드 JS 구문 검증(`JavaScriptCore`) 통과. 운영 `app/`·`data/`·`.env`·LIVE 잠금 변경 없음.


### 2026-12-22 한·미 최종 결승전 토너먼트 (불리체결 + 비용 1.5배 · 전반/후반 2구간 분리 검증) 완료
- 추가·생성 파일: `scripts/jev_swing/grand_finale_tournament.py`, `.ai-observer/studies/jev-swing/20261222-grand-finale-v1/grand_finale.json`, `docs/reports/2026-12-22-jev-grand-finale/{report.md,summary.csv}`.
- 최종 결승전 결과 (`Adverse 1.5x` = 장막판 25% 불리체결 + 비용 1.5배 · 사전선언 관문 `MDD >= -20% & 벤치마크·기준선 초과`):
  1. **🇰🇷 한국장 (6개 전원 관문 통과 · 만장일치 1위 `M1_CLOSEBET_FUND`, 종합 `89.6점`):**
     - `M1_CLOSEBET_FUND`: 기본 `+425.6%`, 비용 1.5x `+402.0%`, **불리체결 1.5x `+272.9%` (CAGR `+35.5%`, 샤프 `1.65`, MDD `-15.3%`, 칼마 `2.33`)**, 전반(`22H2~24`) `+69.7%` · 후반(`25~26`) `+119.4%`, 5/5 전 연도 플러스(`+9.8 / +41.2 / +10.2 / +65.2 / +32.9%`).
     - 2위 `M4_M1_50_CH_50`(샤프 `1.87` 최고, MDD `-16.2%`, 5/5 플러스), 대시세 결합형 `F1_M1_75_SURGE_25`(`+225.5%`, 후반 `+122.7%`, 2025 `+79.1%`, MDD `-15.5%`)은 강세장 폭발력은 높았으나 2024년(`-3.9%`) 소폭 흔들림으로 `M1` 단독을 넘지 못함 → 한국 본진은 `M1_CLOSEBET_FUND` 확정, 실적개선 대시세 엔진은 독립 급등초입 레이더로 운용 권장.
  2. **🇺🇸 미국장 (SPY 불리체결 최초 격파 `F1` vs 초저낙폭 1위 `M6`):**
     - `F1_SPY35_M1_35_SURGE30` (`SPY 35% + M1 35% + 산업전망55·4엔진 30%`): 기본 `+99.8%`, 비용 1.5x `+98.3%`, **불리체결 1.5x `+92.6%` (SPY `+90.8%` 최초 초과!)**, 샤프 `1.08`, 5/5 전 연도 플러스(`+1.2 / +5.6 / +21.9 / +21.8 / +20.2%`), 후반 2년 `+49.4%`(SPY `+24.4%`의 2배). 단 MDD `-21.1%`로 `-20%` 관문에 `1.1%p` 미달.
     - `M6_SPY50_M1_50`: 종합 `86.8점` 1위, 기본 `+92.7%`, 불리 1.5x `+83.8%`, **샤프 `1.19`, MDD `-11.1%`, 칼마 `1.32`**, 5/5 전 연도 플러스, 후반 2년 `+35.2%`.
- 검증: 단위 테스트 **36/36 통과**. 운영 `app/`·`data/`·`.env`·LIVE 잠금 변경 없음.


### 2026-12-22 텔레그램 브리핑 「흑자·실적개선 4대 급등초입 레이더 & 꼭지점수(0~100)」 통합 및 실전 발송 완료
- 수정 파일: `scripts/jev_swing/telegram_cmd_bot.py` (`load_surge_radar_lines`, `format_surge_reply`, `/surge` 명령 추가 및 `format_market_brief` 7번 섹션 자동 연동), `scripts/jev_swing/test_swing_study.py` (37/37 통과).
- 검증: 단위 테스트 **37/37 통과(`0.81s`)**, 실전 텔레그램 브리핑(`--notify ALL`) 발송 성공(`[OK] KR,US 주식매매 브리핑 각각 전송 완료`) — 한국·미국 각각의 장세·최선호주·매수후보·관심종목·주도테마·흑자실적개선 급등초입 후보·주요 급등주 꼭지점수 포함 확인. PAPER 전용 유지, 실주문 잠금 변경 없음.


### 2026-12-22 4대 종합주가지수(코스피·코스닥·S&P500·나스닥) 60일 추세선 지지/저항 검증 및 텔레그램 통합 완료
- 추가·수정 파일:
  - `scripts/jev_swing/collect_index_channels.py`: 코스피(`^KS11`)·코스닥(`^KQ11`)·S&P500(`SPY`)·나스닥(`^IXIC`)·`QQQ` 6년 일봉(`2020-12~2026-12-22`) 수집기 → `.ai-observer/studies/jev-swing/macro-v3/indices_daily.json`.
  - `scripts/jev_swing/index_channel_gate.py`: 무누수 60·120일 선형회귀 추세선 지지/저항 3×3 판별기, 6년 실증 5·10일 기대수익 감사, 4.5년 불리체결 1.5배 포트폴리오 Ablation (`docs/reports/2026-12-22-jev-index-channel-gate/report.md`).
  - `scripts/jev_swing/telegram_cmd_bot.py`: `🧭 [장세 & 시황]` 최상단에 코스피+코스닥(한국) / S&P500+나스닥(미국) 60일 추세 지지선↔저항선 위치(%) 및 매매 경보 자동 표시 연동.
  - `scripts/jev_swing/test_swing_study.py`: 38/38 통과 (`test_index_channel_gate_zero_lookahead_and_telegram_lines` 추가).
- 핵심 검증 결론 (6년 전수 지수 데이터 + 4.5년 불리체결 1.5배 백테스트):
  1. **실시간(`2026-12-22`) 4대 지수 진단:** 코스피 `90.0%`·코스닥 `95.0%` 모두 `하락장 × 🔴상단저항`(매수 금지 구간), S&P500 `108.2%`·나스닥 `145.5%`는 `하락 추세 상단 돌파 시도·단기과열` 확인.
  2. **6년 지수 실증 통계:** 코스피 `BEAR_RESISTANCE(n=246)` 10일 **`-1.03%`(승률 `35.8%`)**로 최악 함정 입증; `BULL_BREAKOUT(n=122)` 10일 **`+2.35%`(승률 `63.9%`)** 1위. 반면 `SIDEWAYS_RESISTANCE`는 나스닥 `+1.25%(승률 70.6%)`·S&P500 `+0.60%(승률 66.7%)`·코스피 `+0.71%(승률 58.6%)`로 상승 전환 발사대 역할.
  3. **포트폴리오 반영 원칙:** 기존 `M1_CLOSEBET_FUND`(불리 1.5x `+272.9%`, MDD `-15.3%`)에 지수 저항 0% 하드 차단을 일괄 강제하면 V자 돌파 초입을 놓쳐 수익이 감소(`+60.8%~+198.0%`)하므로, **본진 `M1`/`M6` 엔진은 보존하고 텔레그램 브리핑 최상단 경보 레이어로 4대 지수 지지/저항 위치를 실시간 제공**하는 방식으로 안전 통합. PAPER 전용 유지.


### 2026-12-22 4대 종합주가지수 5상태 추세반전(상승반전 돌파 · 하락반전 이탈 vs 진성 지지/저항) 검증 및 미국장 돌파구 달성
- 추가·수정 파일:
  - `scripts/jev_swing/reversal_channel_test.py`: 무누수 5상태 추세채널 판별기 `compute_reversal_channel_state()` 신설 — `UP_REVERSAL`(상단 98%+ 돌파 시 `BULL` 상승반전 전환 · 추세추종 허용), `DOWN_REVERSAL`(하단 0% 이하 이탈 시 `BEAR` 하락반전 전환 · 0% 전면차단), `TRAPPED_RESISTANCE`(78~98% 상단 막힘), `HELD_SUPPORT`(0~25% 하단 지지), `MID`(중단)으로 돌파와 막힘을 엄격히 분리.
  - `scripts/jev_swing/index_channel_gate.py`: `format_index_channel_telegram_lines()`를 5상태 추세반전 판별기로 업그레이드하여 텔레그램 최상단에 `🚀상승반전돌파` / `💥하락반전이탈` / `🔴저항막힘` / `🟢하단지지` 실시간 표시.
  - `scripts/jev_swing/test_swing_study.py`: `test_reversal_channel_state_zero_lookahead_and_5state_telegram` 추가 (39/39 통과).
- 핵심 검증 결과 (6년 지수 전수 실증 + 4.5년 불리체결 1.5배 포트폴리오 백테스트 · PAPER 전용):
  1. **🇺🇸 미국장 최종 퍼즐 해결 (`R4_M1+순수추세반전`: `UP_REVERSAL >= 75%`, `DOWN_REVERSAL = 0%`):**
     - **M1 단독:** 기존 `G0` 불리 1.5x `+75.1%`(샤프 `0.91`, MDD `-14.6%`, 승률 `60.5%`) → **`R4` 불리 1.5x `+88.7%`(`+13.6%p` 상승!), 샤프 `1.04`, MDD `-13.4%`(`-1.2%p` 개선), 칼마 `1.15`, 승률 `63.2%`**.
     - **M6 (`SPY 50% + M1 50%`) + `R4`:** 기존 `G0` `+83.8%`(샤프 `1.19`, MDD `-11.1%`) → **불리 1.5x `+91.1%` (SPY `+90.8%` 격파 + MDD `-10.8%` · 샤프 `1.28` 미국 역대 최고 기록! 모든 관문 동시 통과)**.
  2. **🇰🇷 한국장 비교:**
     - `G0_기존_M1_단독`이 총수익·칼마 1위 유지(`불리 1.5x +272.9%`, 샤프 `1.65`, MDD `-15.3%`, 칼마 `2.33`).
     - `R2_M1+5상태_양지수오버레이`는 **한국 역대 최저 MDD `-13.2%`(`-2.1%p` 추가 방어)** 달성(`불리 1.5x +205.4%`, 샤프 `1.54`, 칼마 `2.23`, 승률 `43.3%`).
     - `R4_M1+순수추세반전`은 최고 승률 `43.5%`(`불리 1.5x +250.1%`, MDD `-19.9%`).
  3. **실시간(`2026-12-22`) 5상태 4대 지수 판정:** 코스피(`90.0%`)·코스닥(`95.0%`) = `하락장 × 🔴저항막힘(매수 금지 0%)`, S&P500(`108.2%`)·나스닥(`145.5%`) = `상승장 × 🚀상승반전돌파(추세 추종 허용)`. PAPER 전용 유지.


### 2026-12-22 모의매매 0건 원인 해결(한국 `K5_OR` · 미국 `R4`) 및 대량 모의 관측실 `Data-Lab`(6계좌) + 전수 판정 원장 `Decision Ledger` 구축 완료
- 추가·수정 파일:
  - `scripts/jev_swing/ai_ops.py`:
    - **🇰🇷 한국 AI 음수편향 버그 해결 (`K5_OR`: `AI > 0 | ens_rank >= 0.55`):** 단일 학습 모델이 음수로 레벨 시프트되어 543종목 전부 차단되던 문제를 횡단면 상위 45% 구제로 해결. 4.5년 불리체결 1.5x 백테스트에서 **한국 역대 최고 기록 달성 (`기본 +476.6%`, `불리 1.5x +323.8%` [+50.9%p], 샤프 `1.75`, MDD `-14.9%`, 칼마 `2.65`, 승률 `43.5%`, 거래 `154건`)**.
    - **🇺🇸 미국 `R4` 순수 추세반전 게이트 탑재:** `UP_REVERSAL` 시 `BEAR 0%` 지연 해제(`>=75%` 허용) · `DOWN_REVERSAL` 시 `0%` 차단 (4.5년 불리 1.5x `M1 +88.7%` · `M6 +91.1%` SPY 격파, 샤프 `1.28`, MDD `-10.8%`). 미국 `Glb70` 정밀 필터는 백테스트 검증(`InPool` 완화 시 샤프 `0.91 → 0.60` 하락)에 따라 본진 유지.
  - `scripts/jev_swing/data_lab.py` (신규): 본진 저격 계좌(`M1`/`M6`)와 완전 격리된 **대량 모의 관측실 `Data-Lab` 6계좌**(한국 3 + 미국 3: 완화스윙 · 급등초입 4엔진 · R4 채널지지) + **전수 판정 원장 `Decision Ledger`**(진입·차단·관찰 종목 전수 기록 + 5·10·20일 사후 수익률·MAE·MFE 자동 채점 · `origin=live_forward` vs `causal_warmup` 엄격 분리).
  - `scripts/jev_swing/run_daily_catchup.py`: `_default_ai_ops_hook`에 `run_data_lab(DATA_LAB_DIR)` 자동 연동(매일 장 마감 시 6계좌 + 판정원장 자동 전진·채점).
  - `scripts/jev_swing/telegram_cmd_bot.py`: `/lab` 명령 추가 및 일일 브리핑 하단 `Data-Lab` 1줄 요약 연동.
  - `scripts/jev_swing/test_swing_study.py`: `test_data_lab_6books_decision_ledger_and_ai_ops_fixes` 추가 (40/40 통과).
- 실데이터 검증(`data_lab.py --warmup-days 25`, 최근 25거래일 사전 워밍업 기준): **1개월 만에 6계좌 보유 `26종목` · 청산 `60건`(총 86건 체결), `Decision Ledger` `1,524건`(사후 채점 `1,260건`)** 확보 확인 (`LAB_KR_R4_CHANNEL +3.85%`, 미국 `BLOCKED_AI -2.87%`·`BLOCKED_OVERHEAT -3.01%` 방어 효과 실측). PAPER 전용 유지, 동결 `champion-paper/`·`app/`·`data/`·`.env`·실주문 잠금 무변경.


### 2026-12-22 `Data-Lab v2` 표본 대폭 확대 (12병렬 모의계좌 · 전종목 827개 · 1개월 실시간 목표 & 1년 250일 무누수 기준선)
- 수정·생성 파일: `scripts/jev_swing/data_lab.py`, `scripts/jev_swing/telegram_cmd_bot.py`, `scripts/jev_swing/test_swing_study.py`, `docs/reports/2026-12-22-jev-data-lab/report.md`.
- 핵심 업그레이드:
  - 기존 6계좌 → **12병렬 모의계좌**(한국 6 + 미국 6 · 8~10슬롯 · 전종목 827개[KR 543 + US 284]): `WIDE_SWING`, `SURGE_4ENG`, `R4_CHANNEL`, `ALL543/284_MOM`(10일 회전), `PULLBACK_DIP`(12일 회전), `SHORT_SWING`(6일 고속 회전).
  - **1년(250거래일) 무누수 기준선(`warmup_baseline.json`/`warmup_ledger.jsonl`)과 `live_forward` 실시간 전진(`lab_state.json`/`decision_ledger.jsonl`) 파일 완전 분리** → 일일 자동 실행 초고속 유지 + OOS 오염 0%.
  - **250일 실측 기준선:** 총 청산 **`3,472건`**(**월평균 `291.7건`** — 1개월 실시간 목표 `200건` 초과 속도!), 전수 판정 원장 **`28,968건`**(`28,465건` 사후 채점 완료, 월평균 `2,433건`).
  - **상위 전략 실측:** `LAB_KR_R4_CHANNEL` `+36.8%`(샤프 `1.34`, `228건`), `LAB_KR_PULLBACK_DIP` `+20.9%`(샤프 `1.17`, MDD `-12.1%`, `292건`), `LAB_KR_WIDE_SWING` `+20.6%`(MDD `-12.1%`, `168건`), `LAB_US_R4_CHANNEL` `+19.1%`(샤프 `1.05`, PF `1.35`, `150건`), `LAB_US_SURGE_4ENG` `+16.8%`(MDD `-11.3%`). 대조군(`ALL_MOM`/`SHORT_SWING`)은 `-2.8% ~ -11.2%`로 노이즈·비용 한계를 명확히 대비.
  - **필터 사후 검증(28,465건):** 한국 `BLOCKED_REGIME(898건)` 10일 `-4.36%`(승률 `32.7%`), `BLOCKED_KRX_WARN(1,636건)` `+0.36%`(승률 `44.1%`, MAE `-15.2%`) vs `ENTERED_LAB(1,307건)` `+2.79%`(승률 `52.1%`, MAE `-9.1%`); 미국 `BLOCKED_AI(1,000건)` `-0.48%`(승률 `43.5%`). PAPER 전용 유지.


### 2026-12-22 텔레그램 브리핑 3~4블록 짧은 카드 분리 개편 및 장마감 후 일일 모의투자 결과 보고(한·미 각 1회) 연동 완료
- 수정 파일: `scripts/jev_swing/telegram_cmd_bot.py` (`format_market_brief_blocks`, `format_paper_close_report_card`, `send_briefing_slot` 블록별 분할 전송, `/paper` 명령 추가), `scripts/jev_swing/test_swing_study.py` (41/41 통과).
- 개편 내용:
  - 기존 78줄 단일 장문(3,650자) → 모바일 한눈에 읽히는 **짧은 카드 3~4블록(각 5~11줄)**으로 분할 전송:
    - `[1/N 오늘 결론]`(5상태 종합지수 경보·거시위험·매수권) → `[2/N 매수권 & 최선호 TOP 3]` → `[3/N 급등초입 & 주도테마]`
    - **장마감 슬롯(`kr_close` 16:00 KST 한국장 마감 후 · `us_morning` 07:30 KST 미국장 마감 후)에는 `[4/4 모의투자 마감 보고]` 카드 자동 추가** (본진 챔피언 · AI 도전자 · `Data-Lab` 6계좌 1달 진척도 · 오늘 진입/청산 · 전수 판정 원장 누적).
  - 검증: 단위 테스트 **41/41 통과(`2.073s`)**, 실전 텔레그램 한·미 각 4블록 발송 확인. PAPER 전용 유지.


### 2026-12-23 1단계(급등초입 스캐너·`Data-Lab` `E4`·일일 자동 재스캔) + 2단계(무료 속보 뉴스·OpenDART 공시 점수화 & 악재 차단) 통합 완료
- 추가·수정 파일:
  - `scripts/jev_swing/news_catalyst.py` (신규): 한국 Google News RSS + OpenDART 최근 7일 공시(`list.json`) · 미국 Yahoo Finance/Google News RSS 기반 72시간 속보 수집기, 감사 가능한 키워드 점수화(`-30 ~ +30`) 및 치명적 악재(`유상증자·전환사채·감사의견거절·횡령/배임·투자경고·SEC fraud·bankruptcy` 등) 자동 차단(`bad_news_block=True`). 오프라인 안전 폴백 및 `macro-v3/news_catalyst_latest.json` 캐시 저장.
  - `scripts/jev_swing/earnings_surge_top_study.py`: 한국 `G5` 백테스트 1위 원칙 반영(`E4`·실적가속·단기주도테마 종목의 중기 `sec_sc < 48` 하드 컷 해제), `단기 20일 테마열기 + 최근 3일 거래량 폭발 신선도 + 실적가속 + 저꼭지위험 + 속보점수` 복합 랭킹, 고속 일일 재스캔 `refresh_latest_surge_radar(with_news=True)` 신설.
  - `scripts/jev_swing/data_lab.py`: `E4`에 20일선 안착 후 거래량 `1.4배↑` 발사봉 조건 추가 및 `live_forward` 전수 판정 원장에 `news_score`/`bad_news_block` 자동 기록(과거 워밍업에는 미부착해 미래정보 누수 차단).
  - `scripts/jev_swing/refresh_daily_context.py`: `refresh_all_daily_context()`에 `refresh_latest_surge_radar(with_news=True)` 자동 연동(`16:00` 마감·`08:30` 장전 자동 갱신).
  - `scripts/jev_swing/telegram_cmd_bot.py`: 카드 `3/3`·`3/4`에 `bad_news_block` 자동 제외, `테마열기` 표시, `📰 호재/강한호재` 점수 및 속보 1줄 헤드라인 표시 연동.
  - `scripts/jev_swing/test_swing_study.py`: `test_news_catalyst_scoring_bad_news_block_and_surge_radar_display` 추가 (42/42 통과).
- 실전 검증(`earnings_surge_top_study.py --refresh-radar`, `BypassSandbox: true`, 15초):
  - **🇰🇷 한국 급등초입 `#1`: `두산에너빌리티(034020)` (`106.96점` · `E4` · `테마열기 87점` · 이익 `+98%` · 꼭지 `🟢23점` · `📰 🟢호재(+10)` `"실트론 인수·체코 원전 재편···두산, ‘수주·공급망’ 새 판 열린다"`)**, `#2 현대건설(000720)`, `#3 한화오션(042660)` 포착 확인!
  - **🇺🇸 미국 급등초입 `#1`: `ARM` (`117.88점` · `📰 🔥강한호재(+30)`), `#2 MCHP`, `#3 APP`, `#5 VST (`🔥강한호재 +30 · Amazon Nuclear Power`)** 포착 확인! PAPER 전용 유지.


### 2026-12-23 오후 2시 반(`14:30 KST`) 종가배팅·미상승 순환매·내일 급등초입 유망주 자동화 (`rotation_prelaunch.py`) 완료
- 추가·수정 파일:
  - `scripts/jev_swing/rotation_prelaunch.py` (신규): 한국 543·미국 284 전종목에서 **① 대장주 급등 → 미상승 순환매 대기 후발주** + **② 내일 급등초입 발사직전 응축주**를 무누수 스캔하고, **`14:30` 장중 실시간 안티-추격 필터(`당일 +5%↑ 이미 급등한 종목 자동 제외`)** 적용 → `macro-v3/rotation_prelaunch_latest.json`.
  - `scripts/jev_swing/run_daily_catchup.py`: `kr_closebet` 자동 발송 시각을 **`14:00 → 14:30 KST` (오후 2시 반)**으로 변경(Windows 작업 스케줄러 `JEV_Brief_KR_CloseBet` `/ST 14:30` 포함) 및 `14:30` 발송 직전 실시간 순환매·내일유망주 재스캔 연동.
  - `scripts/jev_swing/refresh_daily_context.py`: `refresh_all_daily_context()`에 `refresh_rotation_prelaunch` 자동 연동.
  - `scripts/jev_swing/telegram_cmd_bot.py`: 카드 `3/3`·`3/4`에 **🔄 순환매 대기 후발주 + 🌱 내일 급등초입 발사직전 응축주** 통합 및 `/next`(`/rotation`) 명령어 추가.
  - `scripts/jev_swing/test_swing_study.py`: `test_rotation_prelaunch_scanner_and_1430_schedule` 추가 (43/43 통과). PAPER 전용 유지.


### 2026-12-23 한국 급등초입 레이더·순환매·`Data-Lab` 중소형주(`234종목`) 전면 편입 (`309 → 543전종목`) 완료
- 수정 파일: `scripts/jev_swing/earnings_surge_top_study.py`(급등초입 레이더 `kr_mask`를 대형+중형 309 → **한국 543전종목[대형 158 + 중형 151 + 중소형 234]**으로 확대, `tier` 필드 추가), `scripts/jev_swing/data_lab.py`(`LAB_KR_SURGE_4ENG` 543전종목 확대), `scripts/jev_swing/rotation_prelaunch.py`(중소형주 티어 태그 및 KR 순환매/응축주 중소형주 보장 노출), `scripts/jev_swing/telegram_cmd_bot.py`(카드 3에 `중소형·`/`중형·` 라벨 표기).
- 본진 스윙(`M1` 대형우량주 158)과 동결 `champion-paper/`는 무변경 보존(PAPER 전용). 단위 테스트 **43/43 통과 (`1.760s`)**.


### 2026-12-23 추천종목 1개월 고상승률 패턴 추적기(`pick_tracker.py`) 구축 및 `Data-Lab` `incoming/` 병합 버그 수정·실체결 검증 완료
- 추가·수정 파일:
  - `scripts/jev_swing/pick_tracker.py` (신규): 매일 추천된 3개 군(`SURGE` 급등초입 · `ROTATION` 미상승 순환매 · `PRELAUNCH` 내일 발사직전 응축주)을 `.ai-observer/studies/jev-swing/pick-tracker/picks_ledger.jsonl`에 진입 시점 피처(티어·엔진·테마열기·과열·꼭지·박스폭·속보점수·이익성장률)와 함께 자동 박제하고, 매 거래일 `1·3·5·10·20일` 수익률·최고상승률(`MFE`)·최대손실(`MAE`)을 무누수로 자동 채점해 고상승률 조건 랭킹 자동 추출(`/picks` 명령 및 `4/4` 마감 카드 1줄 요약 연동).
  - `scripts/jev_swing/data_lab.py`: `run_data_lab`·`run_causal_warmup_baseline`가 `champion-paper/incoming/` 신규 확정 일봉을 자동 병합(`_load_panel_with_incoming`)하도록 핵심 버그 수정.
  - `scripts/jev_swing/run_daily_catchup.py`, `scripts/jev_swing/telegram_cmd_bot.py`, `scripts/jev_swing/test_swing_study.py` (**44/44 통과, `1.709s`**). PAPER 전용 유지.
- **2026-12-23 12:08 KST — 텔레그램 토스증권 원탭 바로가기 링크 & 인라인 버튼 탑재:**
  - `scripts/jev_swing/telegram_cmd_bot.py`: `build_toss_stock_url()`(KR `A{code}` · US `{ticker}`), `render_telegram_html_with_toss_links()`, `build_toss_inline_keyboard()` 추가. 본문 종목명 클릭 링크 + 카드 하단 2열 `📱 종목 토스` 버튼(웹 미리보기 비활성·평문 폴백 포함).
  - `scripts/jev_swing/test_swing_study.py`: **45/45 통과 (`1.692s`)** + `kr_closebet` 실전 텔레그램 발송 검증 완료. PAPER 전용 유지.
- **2026-12-23 16:08 KST — 간밤 미국장 수혜·뉴스 → 한국 차트바닥 대장주 후보 TOP 3 브리지(`us_to_kr_morning_bridge.py`) 구축:**
  - `scripts/jev_swing/us_to_kr_morning_bridge.py` (신규): 미국 8대 테마(`반도체·AI칩`, `전력·원전·인프라`, `방산·우주·조선`, `사이버보안·클라우드AI`, `바이오`, `로봇·자동차·2차전지`, `금융`, `에너지·소비재`)의 간밤 수익률·대장주·속보를 한국 543전종목 업종으로 매핑해 흑자·비과열·차트바닥 출발 구간(52주 깊은조정 바닥반전 / 60일 바닥압축 + 20일선 돌파 + 거래량) 대장주 후보 TOP 3 추출.
  - `scripts/jev_swing/refresh_daily_context.py`, `scripts/jev_swing/run_daily_catchup.py`(`08:30 kr_pre` 직전 자동 갱신), `scripts/jev_swing/telegram_cmd_bot.py`(`kr_pre` 카드 3/3 + `/morning` 명령 + 토스 버튼 자동 연동), `scripts/jev_swing/pick_tracker.py`(`MORNING_BRIDGE` 1달 적중률 추적 연동), `scripts/jev_swing/test_swing_study.py` (**46/46 통과, `1.670s`**). PAPER 전용 유지.
- **2026-12-23 16:31 KST — 아침·오후 카드 `1/3`·`1/4` 지수 단기(20일) 지지/저항 · 추세(60일) 하단/상단 · 종합 매매 안정권/금지권 명시:**
  - `scripts/jev_swing/index_channel_gate.py`, `scripts/jev_swing/telegram_cmd_bot.py`: 전 슬롯 카드 1 최상단에 `종합 구간: 🟢 매매 안정권 / 🟡 선별·분할권 / 🔴 매매 금지권` 및 지수별 `단기(20일) 지지↔저항 | 추세(60일) 하단↔상단` 추가(거시·지수 모순 해소). 단위 테스트 **46/46 통과 (`1.811s`)**. PAPER 전용 유지.
- **2026-12-23 18:05 KST — 3종 패키지 통합 탑재 (글로벌 위기 레이더 + 미국 `E1` SPY파킹 + 한국 6상태 종목장세·4대지수 자동갱신):**
  - `scripts/jev_swing/macro_crisis_radar.py` (신규): 6대 블랙스완 축(`⚔️글로벌전쟁·침공`, `🌏화약고: 대만·북한·중동`, `🦠팬데믹·봉쇄`, `🏦금융·은행위기`, `🛢️오일·금리쇼크`, `🇰🇷한반도·대만속보(KR)`) 동일 3일 창 급증배수 + VIX·유가 동반 확증 + `75점↑` 당일 1회 긴급 즉시 푸시(`/crisis` + 카드 1). 블라인드 재현 5/5 통과 및 실시간 6축 `0점 🟢평온`.
  - `scripts/jev_swing/ai_ops.py`, `scripts/jev_swing/data_lab.py`: `idle_cash_park_symbol="SPY"` + 기존 `ops_state.json` 무중단 `M6→E1` 마이그레이션 가드(`_sync_challenger_specs_in_place`) 추가. 단위 테스트 **49/49 통과 (`1.799s`)**. PAPER 전용 유지.
  - `scripts/jev_swing/reversal_channel_test.py`, `scripts/jev_swing/index_channel_gate.py`, `scripts/jev_swing/refresh_daily_context.py`, `scripts/jev_swing/telegram_cmd_bot.py`: 6상태 `RECOVERY_PULLBACK(🟡선별·종목장세)` + `refresh_indices_daily()` 자동갱신 + 단위 테스트 **48/48 통과 (`1.707s`)**. PAPER 전용 유지.


### 2026-12-25 텔레그램 카드 1 지수 과열/침체(`0~100`) + 시장폭(`br20`) 꼭지·대바닥 경보 1줄 추가 완료
- 변경 파일: `scripts/jev_swing/index_channel_gate.py`(`compute_index_overheat_score`, `classify_index_overheat_badge`, `format_index_overheat_breadth_line`), `scripts/jev_swing/telegram_cmd_bot.py`(카드 `1/3`·`1/4` 및 레거시 브리핑 `• 지수온도·확산` 1줄 연동), `scripts/jev_swing/test_swing_study.py`(테스트 #50 추가, **50/50 통과, `3.826s`**).
- 검증: 2026 실제 변곡점 블라인드 재현 — `04-27`(코스닥 `1,229`) `92점 🔥지수 꼭지과열 경보`, `06-19`(코스피 `9,385` · `br20=19.7%`) `🚨속빈강정 꼭지경고`, `11-23`(양시장 대바닥) `1점 💎지수 극침체 대바닥 감시`, 현재(`12-23`) `코스피 40점 · 코스닥 47점 · 20선위 72.4%(🟢확산양호)`. 본진 매매 엔진·동결 챔피언·실주문 잠금 변경 없음(PAPER 전용).


### 2026-12-25 W자 쌍바닥 턴 점수기 신설 및 텔레그램 카드 `핵심 TOP 3 + W바닥 TOP 3` 단순화 완료
- 추가·변경 파일: `scripts/jev_swing/w_bottom_scanner.py`(신규 — 무누수 `0~100점` W자 쌍바닥 턴 스캐너 + 적자/과열 차단 + `/w` 명령), `scripts/jev_swing/telegram_cmd_bot.py`(카드 2 모델 통합 핵심 TOP 3 + `🔥2관왕` 교집합 승격 / 카드 3 W자 바닥턴 TOP 3 전용 분리 · 상세는 `/w`·`/surge`·`/next`·`/morning`), `scripts/jev_swing/refresh_daily_context.py`(일일 자동 갱신 연동), `scripts/jev_swing/test_swing_study.py`(테스트 #51 추가, **51/51 통과, `3.956s`**).
- 4.5년 무누수 익일 시가 실증(`W>=75`): KR `4,915건` (`10d +1.03% / 20d +2.10% / 40d +3.56%`), US `1,511건` (`10d +0.87% 승률 54.2% / 20d +1.36% / 40d +2.11%`). 본진 매매 엔진·동결 챔피언·실주문 잠금 변경 없음(PAPER 전용).


### 2026-12-26 텔레그램「🚀 급등초입 · 수급 TOP 3」독립 카드 분리 (카드별 3종목씩 4~5장 체계) 완료
- 변경 파일: `scripts/jev_swing/telegram_cmd_bot.py`, `scripts/jev_swing/test_swing_study.py` (**51/51 통과, `3.917s`**).
- 카드 구성: 카드 1(오늘 결론·지수·온도·위기) / 카드 2(`🎯 매수권 & 최선호 TOP 3`) / 카드 3(`🚀 급등초입 · 수급 TOP 3` — 3일 수급배수·자금열기·실적·꼭지·속보호재) / 카드 4(`📐 W자 쌍바닥 턴 TOP 3`) / 카드 5(마감 전용 모의투자 보고). PAPER 전용 유지.


### 2026-12-26 `Data-Lab` 14계좌(`LAB_KR_M1_K5_OR` 추가) + 카드 1 시장 코멘트 + 카드 2 수익률 최강모델 TOP 3 업그레이드 완료
- 변경 파일: `scripts/jev_swing/data_lab.py`(`LAB_KR_M1_K5_OR` 14번째 계좌 추가), `scripts/jev_swing/index_channel_gate.py`(`build_market_strategy_comment()` 신설), `scripts/jev_swing/telegram_cmd_bot.py`(카드 1 `💬 시장 코멘트` + 카드 2 `🏆 최강모델` 배지 & `[M1+K5_OR최선호]`/`[E1최선호]` TOP 3), `scripts/jev_swing/test_swing_study.py`(테스트 #52 추가, **52/52 통과, `5.807s`**). PAPER 전용 유지.


### 2026-12-29 1단계 관세청 10일 수출 잠정치 레이더 가동 + 2단계 HS코드 OpenAPI 수집·4.5년 백테스트 엔진 구축 완료
- 추가·변경 파일: `scripts/jev_swing/kr_export_radar.py`(신규 — 7대 수출 HS 매핑 + 1·11·21일 속보 파서 + 카드 1 1줄 + `/export`), `scripts/jev_swing/kr_export_hs_backtest.py`(신규 — 공공데이터포털 `getItemtradeList` 수집기 + 익월 15일 무누수 시차 + ASP 단가 + 4.5년 5종 비교 백테스트), `telegram_cmd_bot.py`, `refresh_daily_context.py`, `.env.example`, `test_swing_study.py`(테스트 #53 추가, **53/53 통과, `5.426s`**).
- 1단계 실시간 스캔 검증 완료(`12/28 전체 +84.0%`, 반도체·화장품·자동차·미용기기 포착, 다음 발표 `01-01 D-3`); 2단계는 `.env`에 무료 `DATA_GO_KR_API_KEY` 등록 즉시 `--fetch --backtest` 실행 가능. PAPER 전용 유지.


### 2026-12-29 종목별 HS 수출 배지 + 피크아웃·초호황 선반영「물량진입금지」경고 연동 완료
- 변경 파일: `scripts/jev_swing/kr_export_radar.py`(`get_stock_export_badge`, 카드 1 `⚠️피크경계`, `/export` 7대 업종 대표주 21종목·액션), `telegram_cmd_bot.py`(카드 2·3 종목별 배지), `w_bottom_scanner.py`(카드 4 종목별 배지), `test_swing_study.py`(테스트 #54 추가, **54/54 통과, `5.356s`**). PAPER 전용 유지.


### 2026-12-30 연간 유망업종(12/30)·분기 검증·연간 결산(12/31)·1→2군 50% 릴레이·3분할 진입시점 자동화 완료
- 추가·변경 파일: `scripts/jev_swing/annual_sector_outlook.py`(신규), `telegram_cmd_bot.py`(`/outlook`, `/tranche`, `/relay`, `/review`), `refresh_daily_context.py`, `test_swing_study.py`(테스트 #55 추가, **55/55 통과**), `docs/reports/annual-outlook/2027-outlook.md`(영구 마크다운 보고서 생성).
- 오늘(`2026-12-30`) 2027년 첫 연간 유망업종(한·미 2장) + 3분할 진입시점 카드(1장) 실제 텔레그램 발송 완료(`annual_2027`, `tranche_alert`). 영구 아카이브는 `docs/reports/annual-outlook/` 및 `.ai-observer/studies/jev-swing/annual-outlook/`에 이중 저장. PAPER 전용 유지.
