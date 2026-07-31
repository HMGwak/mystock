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

다음 세 진입점은 완전히 동일하다:

```bash
uv run mystock <command>
uv run python main.py <command>
uv run python -m mystock <command>
```

### 명령별 사용법

| 명령 | 설명 |
| --- | --- |
| `mystock ingest corplist` | corpCode.xml + 상장사 프로필(company.json) 수집. 법인/종목 마스터와 프로필(상장시장, 업종코드, 결산월) 적재. 최초 1회 약 2,600 API 콜 소비 |
| `mystock ingest dart [--years Y0-Y1] [--corp CODE]` | 재무제표(fnlttSinglAcntAll) 수집. 기본은 전 상장사 × 2015~올해 × 보고서 4종 부트스트랩(재개 가능). `--years 2020-2024`로 연도 범위, `--corp 00126380`처럼 단일 법인만 수집 가능 |
| `mystock ingest market [--date D] [--ohlcv-from Y] [--krx-from Y] [--krx-to D]` | KRX-MARCAP 시세 스냅샷 수집. `--date 2026-07-31`(기본 오늘), `--ohlcv-from 2020`은 해당 연도 1월부터 전 종목 OHLCV 백필, `--krx-from 2016`은 KRX OpenAPI 일별 백필(시장당 1콜/일) |
| `mystock update` | 증분 수집: corplist 갱신 + 최근 7일 공시 discovery + 신규/정정분 수집 + 오늘 시세. 일일 갱신용 |
| `mystock compute [--as-of TS]` | 지표 전체 재계산(compute_run 발행). `--as-of 2025-12-31` 지정 시 그 시각 이후 접수된 공시는 제외(포인트-인-타임) |
| `mystock screen [--spec S] [--top N] [--export PATH.csv]` | 최신 compute_run에 스코어카드 적용. 기본 `--spec default_balanced --top 20`. `--export result.csv`로 CSV 저장 |
| `mystock status` | DART 수집 커버리지 %, 최근 ingestion/compute/screen run 요약 |

각 명령은 `--help`로 옵션 상세를 확인할 수 있다. 종료 코드: 0 성공, 2 사용법/상태 오류(예: compute 전 screen 실행).

## 3. 부트스트랩 절차 (최초 1회)

```bash
uv run mystock ingest corplist   # 1. 법인/종목 마스터 + 프로필 (~2,600콜)
uv run mystock ingest dart       # 2. 재무제표 전량 수집 — 수일 소요
uv run mystock ingest market     # 3. 시세 스냅샷 (필요시 --ohlcv-from)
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
│   ├── dart/          corplist(원본 zip), company, financials, filings 응답
│   └── market/        snapshots(KRX-MARCAP csv.gz), ohlcv(종목별 월 csv.gz), krx_openapi(KRX OpenAPI 일별 json.gz)
├── db/mystock.db      SQLite: 정규화된 재무 팩트 + 계산된 지표 + run 이력
├── db/mapping.db      SQLite: 정규 명칭 레지스트리(canonical_metric) — 계정/지표 코드의 유일한 명칭 소스. 없으면 코드 내 고정 폴백에서 자동 생성·시드
├── l2_derived/exports 스크리닝 산출물(CSV export 등)을 두는 자리
└── l3_external/       예약됨 (뉴스/감성 등 외부 데이터, v1 미구현)
```

정정공시가 나와도 원본은 append-only로 쌓이고, 지표 계산 시에는 같은 보고서의 **최신 접수분**만 사용된다. 원본을 지우지 않으므로 계산식을 고쳐도 재수집 없이 `compute`만 다시 돌리면 된다.

### 테이블 명명 규칙

`mystock.db`의 모든 테이블은 데이터 레이어 접두어를 가진다(0002_layer_prefixes 마이그레이션으로 도입).

| 접두어 | 레이어 | 테이블 |
| --- | --- | --- |
| `l1a_` | 원본 수집 | `l1a_raw_file`, `l1a_ingestion_run`, `l1a_normalization_run` |
| `l1b_` | 정규화 팩트 | `l1b_corporation`, `l1b_corporation_profile`, `l1b_security`, `l1b_filing`, `l1b_report_period`, `l1b_account_value`, `l1b_market_observation`, `l1b_price_daily` |
| `l2_` | 파생(계산/스크리닝) | `l2_compute_run`, `l2_indicator_value`, `l2_screen_run`, `l2_screen_result` |
| `meta_` | 부기(메타) | `meta_api_quota_day`, `meta_schema_migration` |

`mapping.db`의 `canonical_metric`은 별도 파일의 명칭 레지스트리라 접두어를 붙이지 않는다.

### 일별 시세: l1b_price_daily (wide 테이블)

일별 OHLCV는 **wide 구조** 테이블 `l1b_price_daily`(마이그레이션 0003)에 저장된다. 재무제표 저장소(`l1b_account_value`의 long-form)와 달리 **(security_id, trade_date)가 기본키이고 지표 하나가 컬럼 하나**다. 앞으로 새 시세 지표(예: 거래대금, 등락률)가 추가되면 **새 컬럼**으로 확장하고, 컬럼 도입 이전의 과거 행은 해당 컬럼이 NULL로 남는다(0으로 채우지 않는다).

- 값은 canonical Decimal TEXT; 결측·파싱 불가 값은 NULL(절대 0 아님).
- 삽입 규칙은 `INSERT OR IGNORE` — **최초 기록이 이기며 UPDATE는 없다**(수정 시세/정정 처리는 별도 결정 사항).
- `open/high/low/close/volume`은 FDR OHLCV 수집분(`source='fdr'`), `amount`(거래대금)은 제공 소스가 없어 현재 NULL.
- `marcap`/`listed_shares`는 같은 (종목, 날짜)의 `l1b_market_observation` 스냅샷이 있으면 조인으로 채워진다(당일 스냅샷분만). 과거 일자의 시총·상장주식수는 NULL이며, pykrx 등 과거 시총 소스 도입 전까지 그대로 둔다.
- 백필: `uv run python main.py ingest market --ohlcv-from 2016` (전 종목 × 월 윈도우 순회, 원본 csv.gz 보존은 기존과 동일).

### KRX OpenAPI (공식 키, 과거 시총 백필)

KRX 정보공개서비스 OpenAPI(`data-dbg.krx.co.kr`)는 **공식 승인 키**로 일자별·시장별 전 종목 시세를 제공한다. 스크레이핑인 FDR과 달리 과거 일자의 시가총액·상장주식수·거래대금까지 낸다.

- 키: `.env`의 `KRX_API_KEY` (요청 헤더 `AUTH_KEY`; 로그·DB에 저장하지 않음). 401 = 미승인/비활성 키.
- 엔드포인트: `sto/stk_bydd_trd`(KOSPI), `sto/ksq_bydd_trd`(KOSDAQ). 파라미터는 `basDd=YYYYMMDD` 하나 — **시장당 1콜/일**로 전 종목이 나온다.
- 백필: `uv run python main.py ingest market --krx-from 2016 [--krx-to D]` — 해당 연도 1월 1일부터 종료일(기본 오늘)까지 달력 일자를 순회(2콜/일, 순차, 인위적 sleep 없음). 주말·공휴일은 0행 응답이라 그대로 원본만 보존하고 넘어간다. 재개 안전: (시장, 일자) 단위 `request_fingerprint`가 `l1a_raw_file`(source='krx')에 있으면 네트워크 호출 없이 스킵.
- 원본 보존: 응답 JSON을 gzip으로 `data/l1_raw/market/krx_openapi/<MARKET>_<yyyymmdd>.json.gz`에 저장(sha256은 gzip 전 바이트 기준).
- 정규화 규칙: `ISU_CD`의 접미(또는 포함 위치)가 6자리 종목코드와 일치하면 매칭(선행 0 코드 포함, 숫자 변환 없음). 신규 (종목, 일자) 행은 `source='krx'`로 전 컬럼 삽입. **FDR 백필로 이미 있는 행에는 NULL-채움(NULL-fill)만 적용** — `marcap_text`/`listed_shares_text`/`amount_text`(및 NULL인 `open/high/low`) 중 기존 값이 NULL인 컬럼만 UPDATE하며, 비NULL 값과 `source`는 절대 덮어쓰지 않는다(최초 기록 우선 원칙의 문서화된 유일한 예외).

### 지표 레이어: L2a vs L2b

Layer 2 지표는 두 층으로 나뉜다(지표 정의의 `layer` 태그 + `canonical_metric.layer` 컬럼에 명시).

- **L2a (`statements`, 재무제표 유래)**: 파싱된 재무제표만으로 계산되는 모든 지표 — 수익성·안정성·회전율·성장·현금흐름·Piotroski. 법인(corporation) subject로 발행된다. `uv run python main.py compute --layer statements`로 L2a만 계산할 수 있으며, 이 run에는 security-subject 행이 0건이다. **현재는 이 모드가 정상 사용법**이다: L2a run 위에서 `screen`을 돌리면 시세 결합 항목(예: `price_to_earnings_ratio`)은 기존 결측 정책대로 `missing`으로 처리된다(오류 아님).
- **L2b (`market`, 시세 결합, 예정)**: 시가총액이 필요한 4개 가치 지표(`price_to_earnings_ratio`/`price_to_book_ratio`/`price_to_sales_ratio`/`price_to_cash_flow_ratio`)만 해당. 종목(security) subject로 발행되며 `compute --layer market`으로 따로 계산 가능. 시세 시계열 수집 정책이 확정되기 전까지는 명시적 별도 레이어로 유보해 둔다.

기본값 `--layer all`은 종전 동작(두 레이어 전부)과 동일하며, 요청한 레이어는 `compute_run.selection_policy_json`에 기록된다.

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
