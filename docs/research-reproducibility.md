# 연구 재현성 매니페스트

두 PC에서 같은 승인 데이터로 연구 실행 결과를 비교할 때 오프라인 매니페스트를 사용합니다. `.env`, 연구 DB, 거래 DB, 모델 직렬화 파일은 읽거나 내보내지 않습니다. 입력 CSV/JSON은 명시적으로 지정한 파일만 해시합니다.

## PC 1: 기준 매니페스트 생성

프로젝트 루트의 PowerShell에서 실행합니다. `run-metrics.json`에는 결과 지표만 JSON 객체로 저장합니다.

```powershell
python -m app.research.reproducibility create `
  --input prices=approved-prices.csv `
  --input fundamentals=approved-fundamentals.csv `
  --metrics run-metrics.json `
  --output pc1-manifest.json
```

매니페스트에는 Python/OS, 고정 의존성 버전, 연구 코드와 `requirements.txt`의 해시, 설치된 OCR 언어 모델 해시, 지정 입력의 SHA-256과 크기, 결과 지표가 담깁니다. 매니페스트는 기존 파일을 덮어쓰지 않습니다. 이동 가능한 PC 간 비교를 위해 입력 라벨은 경로가 아닌 `prices`처럼 동일한 짧은 이름을 쓰세요.

두 번째 PC에도 같은 코드 버전과 승인 입력을 준비한 뒤 같은 명령으로 `pc2-manifest.json`을 만듭니다. 매니페스트 두 개와 동일한 데이터 파일을 안전한 경로로 전달하세요. 민감한 자료를 외부로 복사하지 마세요.

## 비교

```powershell
python -m app.research.reproducibility compare pc1-manifest.json pc2-manifest.json --tolerance 0.0001
```

코드, 환경, OCR 모델 또는 입력 해시가 다르면 실패합니다. 숫자 지표는 지정한 절대 오차 안에서 비교하며, 기본 허용 오차는 0입니다. 실패하면 서로 다른 지점을 출력합니다. 이 검사는 실행을 자동으로 재현하거나, 입력의 사용 권한·시점 정확성·경제적 의미를 검증하지 않습니다. 모델 실행을 재현하려면 각 PC에서 동일한 승인 분석 절차를 별도로 수행하고, 그 결과 지표를 입력해야 합니다.
