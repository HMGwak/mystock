# mystock 시스템 아키텍처 (Current-State SSOT)

작성 기준: 2026-07-31  
본 문서는 `mystock` 시스템의 패키지 구조, 데이터 레이어 정의, 단방향 의존성 흐름, 수식 분류 및 스키마 버저닝 정책을 다루는 정본(Single Source of Truth) 문서입니다.

---

## 1. 디렉터리 구조 (`src/mystock/`)

실제 디스크 상의 최신 패키지 레이아웃입니다.

```text
src/mystock/
├── __init__.py
├── __main__.py              # python -m mystock 실행 엔트리포인트
├── config.py                 # 환경변수(.env) 및 시스템 글로벌 설정
├── domain/                  # 핵심 데이터 모델 및 식별자 (I/O·DB 의존성 0)
│   ├── __init__.py
│   ├── facts.py
│   └── identifiers.py
├── reference/               # 표준 계정/지표 사전 (JSON SSOT) 및 섹터 정보
│   ├── __init__.py
│   ├── canonical_metrics.json # 정규 지표 명칭 사전 SSOT
│   ├── canonical_metrics.py   # JSON 로더 및 도메인 바인딩
│   └── sectors.py             # KSIC 금융업종 판정 (64~66)
├── db/                      # 데이터베이스 수집, 정규화, 저장소 관리
│   ├── __init__.py
│   ├── ingestion/           # 외부 API 수집 및 정규화 (FDR 제거, DART/KRX 전용)
│   │   ├── __init__.py
│   │   ├── dart/            # OpenDART 공시/재무제표 수집기
│   │   │   ├── __init__.py
│   │   │   ├── client.py
│   │   │   ├── collector.py
│   │   │   └── normalize.py
│   │   └── krx/             # KRX OpenAPI 일별 시세 수집기
│   │       ├── __init__.py
│   │       ├── client.py
│   │       ├── collector.py
│   │       └── normalize.py
│   └── storage/             # SQLite DB 커넥션 및 DDL 버저닝
│       ├── __init__.py
│       ├── database.py      # SQLite Connection 생성/원자성 관리
│       ├── paths.py         # DB 및 Raw 데이터 저장 디렉터리 경로
│       ├── schema.py        # apply_schema() 스키마 러너
│       └── schema_versions/ # DDL 버저닝 SQL 스크립트 (0001~0005)
│           ├── 0001_initial.sql
│           ├── 0002_layer_prefixes.sql
│           ├── 0003_price_daily.sql
│           ├── 0004_krx_source.sql
│           └── 0005_quota_unlimited.sql
├── compute/                 # L2 지표 계산 엔진 및 수식
│   ├── __init__.py
│   ├── account_mapping.py   # DART 계정과목 → 정규 지표 매핑 (AccountResolver)
│   ├── catalog.py           # 정적 import 기반 지표 정의 등록 카탈로그
│   ├── context.py           # 계산 계약 타입 (IndicatorContext/Result/Definition 프로토콜)
│   ├── definitions.py       # 수식 형태 5종 (Ratio/Growth/Cagr/CashLevel/Valuation)
│   ├── engine.py            # 계산 실행 (recompute_indicators, latest_compute_run)
│   ├── reader.py            # L1b 조회 (Layer1Reader) — compute 계층의 유일한 DB 접근
│   ├── terms.py             # 상수·reason code + term 해석 (eval_term, build_result)
│   ├── l2a/                 # L1b 팩트 기반 1차 파생 지표 (L2a)
│   │   ├── __init__.py
│   │   └── formula/         # 2단 수식 분류 계층
│   │       ├── __init__.py
│   │       ├── statements/  # 재무제표 팩트 기반 수식
│   │       │   ├── __init__.py
│   │       │   ├── profitability/ # 수익성 (ROE, ROA, 영업이익률 등)
│   │       │   ├── solvency/      # 안정성/지급여력 (부채비율, 유동비율 등)
│   │       │   ├── efficiency/    # 활동성 (총자산회전율)
│   │       │   ├── growth/        # 성장성 (YoY 성장률, 3년 CAGR)
│   │       │   ├── cash_flow/     # 현금흐름 (OCF, FCF 등)
│   │       │   └── quality/       # 재무 품질 (Piotroski F-score)
│   │       └── price/       # 시세 팩트 결합 수식
│   │           └── valuation/     # 가치평가 배수 (PER, PBR, PSR, PCR)
│   └── l2b/                 # 2차 파생 및 비-L1b 수식 예약 레이어
│       ├── __init__.py
│       └── README.md
├── screening/               # 유니버스 구성, 스코어카드, 스크리닝 서비스
│   ├── __init__.py
│   ├── models.py            # 스크리닝 모델 및 스펙 정의
│   ├── scorecards.py        # 스코어카드 지표 가중치/조건 정의
│   ├── service.py           # 스크리닝 실행 (run_screen, load_screen_results)
│   └── universe.py          # 대상 종목 유니버스 필터링
└── presentation/            # CLI 엔트리포인트 및 프레젠테이션
    ├── __init__.py
    └── cli.py               # argparse 기반 CLI (rich/typer 미사용)
```

---

## 2. 데이터 레이어 정의 (Data Layers)

| 레이어 | 이름 | 설명 및 대상 | 입력 소스 |
| --- | --- | --- | --- |
| **L1a** | Raw & History | 외부 DART/KRX 응답 원본 JSON/XML 파일 및 수집/정규화 메타 이력 (`l1a_raw_file`, `l1a_ingestion_run`, `l1a_normalization_run`). 원본 파일은 **불변(Append-only)** 보존 | 외부 API (DART, KRX OpenAPI) |
| **L1b** | Normalized Facts | 파싱 및 정규화를 거쳐 쿼리 가능한 팩트 데이터 (`l1b_corporation`, `l1b_filing`, `l1b_account_value`, `l1b_price_daily` 등). **계산 엔진의 유일한 입력** | L1a 원본 파일 |
| **L2a** | First-Order Indicators | L1b 팩트에서 바로 산출되는 모든 1차 파생 지표. 재무제표 수식(수익성, 안정성, 활동성, 성장성, 현금흐름, Piotroski) 및 시세 결합 배수(PER, PBR, PSR, PCR) 포함. Subject(법인 vs 종목)는 레이어와 직교 | L1b 팩트 전량 |
| **L2b** | Secondary / Non-L1b | L1b 팩트만으로 설명되지 않는 지표용 예약 레이어. L2a 출력 결과의 2차 파생(횡단면 순위, 백분위수 등) 및 외부 L3 데이터 (`data/l3_external/`) 결합 지표 대상 | L2a 산출물 + L3 외부 데이터 |

---

## 3. 단방향 의존성 흐름 (One-way Dependency)

패키지 간의 의존성은 반드시 아래 흐름을 따라 **단방향**으로만 진행됩니다. 하위 레이어는 상위 레이어를 참조하지 않습니다.

```text
domain  ┐
        ├─→  db (ingestion, storage)  ─→  compute  ─→  screening  ─→  presentation
reference ┘                                  ↑            ↑
          └──────────────────────────────────┴────────────┘
```

`domain` 과 `reference` 는 서로 독립인 **기반 패키지**입니다. `reference` 는 `mystock` 내 어떤 것도 import 하지 않으며, `db` 는 `reference` 를 쓰지 않습니다 (`reference` 소비자는 `compute` 와 `screening`).

1. **`domain`**: 식별자, 팩트 모델 등 pure Python dataclass만 포함하며 외부 I/O나 DB 의존성이 전혀 없습니다.
2. **`reference`**: `canonical_metrics.json` 사전과 KSIC 업종 판정. import 의존성 없는 순수 참조 데이터입니다.
3. **`db`**: DART/KRX 수집 및 정규화를 담당하여 `data/l1_raw/`와 `data/db/mystock.db` (L1b)에 적재합니다. DDL 버저닝을 관리합니다.
4. **`compute`**: L1b 팩트만 읽어 L2 지표를 계산하고 `l2_indicator_value` 테이블에 결과를 발행합니다.
5. **`screening`**: L2 계산 결과를 읽어 스코어카드 필터링 및 순위 산출을 수행합니다.
6. **`presentation`**: CLI 인자를 파싱하고 사용자에 결과를 출력합니다. 도메인 규칙을 직접 포함하지 않습니다.

---

## 4. L2a 수식 분류 (Formula Classification)

L2a 수식 모듈은 **`src/mystock/compute/l2a/formula/`** 하위에 2단 디렉터리 계층으로 배치됩니다.

- **원칙**: 1개 파일 = 1개 지표 (`DEFINITION` + pure `compute(context)`)

### 4.1 `statements/` (재무제표 기반 수식)
BS, IS, CF 계정 값 등 L1b 재무제표 팩트만을 입력으로 사용합니다.

- `profitability/`: 수익성 지표 (`return_on_equity.py`, `return_on_assets.py`, `operating_profit_margin.py`, `net_profit_margin.py`, `gross_profit_margin.py`)
- `solvency/`: 안정성 및 지급여력 (`debt_to_equity_ratio.py`, `current_ratio.py`, `interest_coverage_ratio.py`)
- `efficiency/`: 활동성 및 회전율 (`asset_turnover_ratio.py`)
- `growth/`: 성장성 지표 (`revenue_year_over_year_growth.py`, `operating_profit_year_over_year_growth.py`, `net_income_year_over_year_growth.py`, `revenue_compound_annual_growth_rate_3year.py`)
- `cash_flow/`: 현금흐름 지표 (`operating_cash_flow.py`, `free_cash_flow.py`, `operating_cash_flow_to_net_income.py`)
- `quality/`: 재무 품질 점수 (`piotroski_score.py`)

### 4.2 `price/valuation/` (시세 결합 가치평가 수식)
`l1b_price_daily`의 시가총액(분자)과 L1b 재무제표 팩트(분모)를 결합하여 산출합니다.

- `valuation/`: 가치평가 배수 (`price_to_earnings_ratio.py`, `price_to_book_ratio.py`, `price_to_sales_ratio.py`, `price_to_cash_flow_ratio.py`)

---

## 5. 용어 및 정책 정의 (Terminology & Policies)

### 5.1 `schema_versions` = DDL 버저닝 (Not Data Merge)

- **`schema_versions/*.sql` 및 `apply_schema(conn)`**: SQLite DB의 **테이블 구조(DDL) 버저닝** 도구입니다. 앱이나 테스트 시작 시 미적용 스크립트를 순차 적용하며, 적용 내역은 `meta_schema_migration` 테이블에 기록됩니다.
- **데이터 병합과의 차이점**: 과거 수집 직후 임시 DART DB와 KRX DB 데이터를 합치던 일회성 작업(`merge_dart.py`, `*.pre-merge-*.db`)과 완전히 다릅니다. 스키마 버저닝은 데이터베이스 간 **데이터 합치기가 아닙니다.**
- **변경 금지**: 이미 적용된 SQL 스크립트의 수정은 SHA-256 체크섬 검증 실패로 거부됩니다. 스키마 변경 시 반드시 새로운 `NNNN_*.sql` 파일을 추가해야 합니다.

### 5.2 실행 엔트리포인트

- 표준 실행 방법: `uv run mystock <command>` 또는 `uv run python -m mystock <command>`
- 과거 루트에 위치하던 `main.py` 파일은 **삭제**되었으므로 사용하지 않습니다.
