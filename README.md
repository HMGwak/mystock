# mystock

전자공시(DART) 재무제표와 KRX 시세를 로컬 SQLite DB에 적재하고, ROE·부채비율·PER·Piotroski F-score 등 지표를 자동 계산해 조건에 맞는 기업을 뽑아주는 커맨드라인 스크리너.

- 원본 API 응답은 파일로 그대로 보존(불변)하고 지표는 항상 재계산 가능
- 전 상장사 10년치를 수일에 걸쳐 자동 적재, 중단/재개 가능
- 웹 UI, 자동매매, 뉴스/감성 분석 없음 (로컬 CLI 전용)

## 1. 설치

요구 사항: Python 3.12+, [uv](https://docs.astral.sh/uv/)

```bash
uv sync
```

환경 설정: 프로젝트 루트에 `.env` 파일을 만들고 DART API 키를 설정한다 (`.env.example` 참고).

```
DART_API_KEY=<발급받은-키>
```

키가 없거나 잘못되면 모든 명령이 `설정 오류: DART_API_KEY ...` 메시지와 함께 종료된다. 키는 로그·DB·원본 파일 어디에도 저장되지 않는다.

## 2. 실행 방법

다음 두 진입점은 완전히 동일하다:

```bash
uv run mystock <command>
uv run python -m mystock <command>
```

### 명령별 사용법

| 명령 | 설명 |
| --- | --- |
| `mystock ingest corplist` | corpCode.xml + 상장사 프로필(company.json) 수집. 법인/종목 마스터와 프로필(상장시장, 업종코드, 결산월) 적재. 최초 1회 약 2,600 API 콜 소비 |
| `mystock ingest dart [--years Y0-Y1] [--corp CODE]` | 재무제표(fnlttSinglAcntAll) 수집. 기본은 전 상장사 × 2015~올해 × 보고서 4종 부트스트랩(재개 가능). `--years 2020-2024`로 연도 범위, `--corp 00126380`처럼 단일 법인만 수집 가능 |
| `mystock ingest market [--date D] [--krx-from Y] [--krx-to D]` | **KRX OpenAPI** 일별 시세 수집 (시장당 1콜/일, 재개 가능). 기본은 오늘 하루. `--krx-from 2016` 이면 해당 연도부터 백필 |
| `mystock update` | 증분 수집: corplist 갱신 + 최근 7일 공시 discovery + 신규/정정분 수집 + 오늘 시세. 일일 갱신용 |
| `mystock compute [--as-of TS]` | 지표 전체 재계산(compute_run 발행). `--as-of 2025-12-31` 지정 시 그 시각 이후 접수된 공시는 제외(포인트-인-타임) |
| `mystock screen [--spec S] [--top N] [--export PATH.csv]` | 최신 compute_run에 스코어카드 적용. 기본 `--spec default_balanced --top 20`. `--export result.csv`로 CSV 저장 |
| `mystock status` | DART 수집 커버리지 %, 최근 ingestion/compute/screen run 요약 |

각 명령은 `--help`로 옵션 상세를 확인할 수 있다. 종료 코드: 0 성공, 2 사용법/상태 오류(예: compute 전 screen 실행).

## 3. 부트스트랩 절차 (최초 1회)

```bash
uv run mystock ingest corplist   # 1. 법인/종목 마스터 + 프로필 (~2,600콜)
uv run mystock ingest dart       # 2. 재무제표 전량 수집 — 수일 소요
uv run mystock ingest market --krx-from 2016   # 3. KRX 일별 시세 백필 (KRX_API_KEY)
uv run mystock compute           # 4. 지표 계산
uv run mystock screen --top 20   # 5. 스크리닝
```

2단계는 전 상장사 × 2015~올해 × 보고서 4종으로 약 11만 콜 이상이라 **수일이 걸린다**. 진행 상태는 DB에 기록되므로 **매일 같은 명령을 재실행하면 미수집분부터 자동 재개**된다. 쿼터 소진으로 멈춰도 정상 종료(exit 0)이며 `status`로 진행률을 확인할 수 있다.

이후 일상 운영은 다음 한 줄이면 된다:

```bash
uv run mystock update && uv run mystock compute && uv run mystock screen
```

## 4. API 쿼터 안내

- DART 일일 한도는 OpenDART가 관리한다. 앱은 로컬 상한 없이 호출하고, 한도에 닿으면 DART 020 응답으로 깨끗하게 정지한다 (KST 자정 리셋, 재실행하면 이어짐).
- 예산 소진 시 `일일 API 쿼터 소진: ... (내일 재실행하면 이어서 진행됩니다)` 메시지와 함께 **정상 종료(exit 0)**. 이미 수집된 부분은 전부 저장된다.
- 재개: 아무 조치 없이 다음 날 같은 명령을 다시 실행하면 된다. 수집 여부는 DB의 요청 지문(fingerprint)으로 판단하므로 중복 호출이 없다.
- 현재 잔량은 `mystock status`의 `quota (DART)` 항목에서 확인.

## 5. 데이터 레이아웃

기본 루트는 프로젝트의 `data/`이며 `.env`의 `DATA_ROOT`로 변경 가능하다(하위 경로 전부 연동).

```
data/
├── l1_raw/            원본 보존 (불변 — UPDATE/DELETE가 DB 트리거로 차단됨)
│   ├── dart/          corplist, company, financials, filings 응답
│   └── market/krx_openapi/   KRX OpenAPI 일별 json.gz
├── db/mystock.db      SQLite: 정규화 팩트 + 계산 지표 + run 이력
├── l2_derived/exports 스크리닝 산출물
└── l3_external/       예약 (v1 미구현)
```

계정·지표 **정규 명칭**은 `src/mystock/storage/ref/canonical_metrics.json` (git 관리).

정정공시가 나와도 원본은 append-only로 쌓이고, 지표 계산 시에는 같은 보고서의 **최신 접수분**만 사용된다. 원본을 지우지 않으므로 계산식을 고쳐도 재수집 없이 `compute`만 다시 돌리면 된다.

### 테이블 명명 규칙

`mystock.db`의 모든 테이블은 데이터 레이어 접두어를 가진다(스키마 버전 0002).

| 접두어 | 레이어 | 테이블 |
| --- | --- | --- |
| `l1a_` | 원본 수집 | `l1a_raw_file`, `l1a_ingestion_run`, `l1a_normalization_run` |
| `l1b_` | 정규화 팩트 | `l1b_corporation`, …, `l1b_account_value`, `l1b_price_daily` (시세) |
| `l2_` | 파생 | `l2_compute_run`, `l2_indicator_value`, `l2_screen_*` |
| `meta_` | 부기 | `meta_api_quota_day`, `meta_schema_migration` |

DDL 변경은 `src/mystock/storage/schema_versions/NNNN_*.sql` 에 **새 파일**을 추가하고 `apply_schema` 로 적용한다 (이미 적용된 SQL 내용 수정 금지). 데이터 머지와 무관.

### 일별 시세: l1b_price_daily (KRX)

**wide** 테이블: `(security_id, trade_date)` PK, OHLCV·시총·상장주식수·거래대금 컬럼. 값 = Decimal TEXT, 결측은 NULL.

- 수집: **KRX OpenAPI만** (`source='krx'`). FDR 경로 없음.
- 키: `.env` 의 `KRX_API_KEY`. 엔드포인트 `sto/stk_bydd_trd`(KOSPI), `sto/ksq_bydd_trd`(KOSDAQ), `basDd=YYYYMMDD`.
- 백필: `uv run mystock ingest market --krx-from 2016 [--krx-to D]`. 재개 안전(fingerprint).
- 원본: `data/l1_raw/market/krx_openapi/<MARKET>_<yyyymmdd>.json.gz`.
- L2 가치 지표·유니버스 “최신 호가”는 이 테이블을 읽는다 (`l1b_market_observation` 은 레거시, 신규 write 없음).

### 지표 레이어: L2a vs L2b

Layer 2 지표는 **입력 소스**로 두 층으로 나뉜다(지표 정의의 `layer` 태그 + `canonical_metric.layer` 컬럼에 명시).

- **L2a (`l2a`, L1b 1차 파생)**: 정규화된 L1b 팩트에서 바로 계산되는 모든 지표. 재무제표 유래(수익성·안정성·회전율·성장·현금흐름·Piotroski)와 L1b 시세 관측(`l1b_market_observation`)을 쓰는 가치 지표(`price_to_earnings_ratio`/`price_to_book_ratio`/`price_to_sales_ratio`/`price_to_cash_flow_ratio`)를 모두 포함한다. subject 종류는 레이어와 별개다 — 재무 지표는 법인(corporation), 가치 지표는 종목(security)으로 발행된다. `uv run mystock compute --layer l2a`로 L2a만 계산한다.
- **L2b (`l2b`, 2차 파생 / 비-L1b)**: L2 지표의 2차 파생, 횡단면 순위, L1b 밖 외부 시계열 등 **L1b만으로 설명되지 않는** 지표용 예약 레이어. v1에는 모듈이 없다.

기본값 `--layer all`은 두 레이어 전부(현재는 L2a와 동일)이며, 요청한 레이어는 `compute_run.selection_policy_json`에 기록된다.

## 6. 스코어카드 가중치 변경

스코어카드는 코드로 정의된다: `src/mystock/screening/scorecards.py`

> **현재 `default_balanced`의 모든 가중치·임계값은 잠정값(placeholder)이다.** 추천값이 아니며 실제 수치는 사용자가 결정한다.

- 비율 지표는 소수로 저장된다: 10% = `0.1`, 200% = `2`
- 필터(탈락 조건)는 `filters`, 점수 항목은 `terms`를 수정한다. 점수는 이진: 조건 통과 시 가중치만큼 가산, 총점 만점 = 가중치 합(현재 1.0)
- 지표 결측 시 필터는 탈락(`missing=fail`), 점수 항목은 0점 처리
- 금융사(KSIC 64-66)는 기본 유니버스에서 제외되어 있다. 금융 전용 스펙(`financial_basic`)은 자리만 마련된 상태
- 수정 후 `compute`는 필요 없고 `screen`만 다시 실행하면 된다. 과거 결과는 screen_run에 스펙 해시와 함께 보존

## 7. 한계 (정직한 고지)

- **금융사(KSIC 64-66: 은행·증권·보험 등)**: 별도 분류되며 부채비율·유동비율·이자보상배율·FCF는 `not_applicable` (금융업 재무구조가 제조업과 달라 일반 지표가 무의미). 기본 유니버스에서도 제외
- **가치 지표(PER/PBR/PSR/PCR)는 현재 시점만**: 과거 시점 시가총액/상장주식수 시계열 소스가 없어 과거 기준일 백테스트 불가
- **Piotroski F-score는 8점 만점**: 신주발행 여부 항목(주식수 시계열 부재)을 제외한 8개 항목. 부채비율 항목은 원래 정의(장기부채/자산) 대신 총부채/자본 프록시 사용
- **정정공시 정책**: 원본은 append-only, 지표 계산은 최신 접수 기준(latest_available). API가 부모 접수번호를 주지 않아 정정 연결은 보고서명 접두어 휴리스틱이며 후보가 없으면 미연결로 둠
- **지표는 전부 연간(annual) 기준**: TTM·분기 파생 지표 미지원 (v2 예정). 결산월 변경 등으로 전년과 비교 불가한 성장 지표는 `missing`
- **결측은 0으로 대체하지 않음**: 모든 지표는 `ok / missing / not_applicable / invalid_input` 상태를 가지며, 결측 종목은 필터에서 탈락하거나 0점 처리될 뿐 임의 값이 들어가지 않는다

## 개발

```bash
uv run pytest                 # 테스트
uv run ruff check src tests   # 린트
```
