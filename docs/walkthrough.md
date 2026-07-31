# Walkthrough — 이번에 구현한 내용

계획: [plan.md](./plan.md).  
검증: `uv run pytest` → **371 passed**, `ruff` clean (작성 시점).

---

## 1. 한눈에 보는 변경

```text
[시세]  FDR 전 경로 삭제  →  KRX OpenAPI → l1b_price_daily
[계산]  L2 시총/유니버스  →  price_daily 읽기 (observation 신규 write 없음)
[식]    l2a flat 21파일   →  statements/* + price/valuation
[명칭]  mapping.db 이중    →  canonical_metrics.json SSOT
[스키마] migrations 이름   →  schema.py + schema_versions/
[디스크] pre-merge·backup  →  삭제, mystock.db 정본만 유지
```

---

## 2. 시세: FDR 제거, KRX only

### 삭제된 것

- `src/mystock/ingestion/market.py` (FinanceDataReader)
- `src/mystock/ingestion/normalize_market.py`
- 관련 단위 테스트 (`test_market_adapter`, `test_normalize_market` 등)
- 의존성: `finance-datareader`, `pandas`
- CLI `--ohlcv-from`, FDR 스냅샷 경로

### 현재 수집

```bash
# 오늘(또는 --date) 하루
uv run mystock ingest market
uv run mystock ingest market --date 2026-07-30

# 연도 백필
uv run mystock ingest market --krx-from 2016
uv run mystock ingest market --krx-from 2016 --krx-to 2026-07-30
```

- 키: `.env` 의 `KRX_API_KEY`
- 원본: `data/l1_raw/market/krx_openapi/`
- 정규화: `l1b_price_daily` (`source='krx'`)
- `update` 도 오늘 시세를 **KRX 하루 수집**으로 수행

### 계산·스크리닝 입력

| 기능 | 이전 | 이후 |
| --- | --- | --- |
| PER/PBR 등 시총 | `l1b_market_observation` (FDR 스냅샷) | **`l1b_price_daily`** |
| 유니버스 “상장·호가” | observation 최신일 | **price_daily 최신 close** |
| provenance JSON | `market_observation_ids` | **`price_daily_rowids`** (SQLite rowid) |

`l1b_market_observation` 테이블은 스키마에 **남아 있을 수 있음** (레거시). 신규 write 경로는 없음.

---

## 3. L2a formula 폴더

```text
src/mystock/indicators/l2a/
├── statements/
│   ├── profitability/   # ROE, ROA, margins
│   ├── solvency/        # 부채비율, 유동비율, 이자보상
│   ├── efficiency/      # 자산회전
│   ├── growth/          # YoY, CAGR
│   ├── cash_flow/       # OCF, FCF, OCF/NI
│   └── quality/         # Piotroski
└── price/
    └── valuation/       # PER, PBR, PSR, PCR
```

- 전부 **layer = `l2a`** (L1b 1차)
- `catalog.py` 가 위 경로로 정적 import
- `l2a/__init__.py` 는 짧은 import용 re-export 유지

```bash
uv run mystock compute --layer l2a   # L1b 1차 전부
uv run mystock compute --layer l2b   # v1 빈 run
uv run mystock compute               # all (= 현재 l2a와 동일)
```

---

## 4. 명칭 사전 (JSON)

| 항목 | 위치 |
| --- | --- |
| **SSOT** | `src/mystock/storage/ref/canonical_metrics.json` |
| 로더 | `src/mystock/storage/naming_registry.py` |
| 사용 | `AccountResolver` 등 |

- `data/db/mapping.db` 는 **더 이상 필수가 아님** (남아 있어도 무시)
- 코드/지표 이름을 바꿀 때 JSON을 수정하고 테스트 실행

---

## 5. 스키마 버전 (구 “migration”)

| 항목 | 경로/API |
| --- | --- |
| DDL 파일 | `src/mystock/storage/schema_versions/0001_….sql` … `0005_….sql` |
| 러너 | `apply_schema(conn)` (`migrate` 는 임시 alias) |
| 이력 테이블 | `meta_schema_migration` |

**하는 일:** 앱/테스트가 DB를 열 때 미적용 SQL만 순서 적용.  
**하지 않는 일:** 재무·시세 데이터를 서로 합치기.

이미 적용된 SQL 파일 내용을 고치면 checksum 오류로 거부된다. 변경은 **새 `NNNN_….sql` 추가**.

---

## 6. 데이터 디렉터리 정리

| 조치 | 대상 |
| --- | --- |
| 삭제됨 | `mystock.pre-dart-merge-*`, `mystock.dart-source.pre-merge-*`, `mystock.db.backup-*` |
| 유지 | **`data/db/mystock.db`** (정본) |
| 코드 삭제 | `merge_dart.py` (일회성 병렬 머지 도구) |

병렬로 DART 임시 DB / 시세 DB를 돌리다 합치던 워크플로는 **종료**된 상태로 본다.

---

## 7. 문서·설정 갱신

- `README.md` — KRX only, JSON 명칭, schema_versions
- `AGENTS.md` — 동일 + KRX 키, 스키마 경로
- `docs/plan.md` — 계획
- `docs/walkthrough.md` — 이 파일

---

## 8. 의도적으로 안 한 것

| 항목 | 이유 |
| --- | --- |
| `ingestion`+`storage` → `db/`, `indicators` → `compute/` | Phase G, import 범위 큼 |
| accounts/terms/catalog 리네임 | Phase H |
| `l1b_market_observation` DROP | 스키마 0006 선택, 미적용 |
| 수식 자체 변경 | 범위 밖 |

---

## 9. 로컬에서 확인하는 법

```bash
# 테스트
uv run pytest
uv run ruff check src tests

# CLI
uv run mystock --help
uv run mystock ingest market --help
uv run mystock compute --layer l2a

# 레지스트리
uv run python -c "from mystock.storage.naming_registry import CANONICAL_REGISTRY; print(len(CANONICAL_REGISTRY))"

# 카탈로그
uv run python -c "from mystock.indicators.catalog import ALL_DEFINITIONS; print(len(ALL_DEFINITIONS))"
```

실 KRX/DART 수집은 쿼터·키가 있을 때만.

---

## 10. 관련 경로 빠른 맵

| 관심사 | 경로 |
| --- | --- |
| KRX 수집 | `ingestion/krx/` |
| 시세 정규화 | `ingestion/krx/normalize.py` → `l1b_price_daily` |
| L2 엔진 | `indicators/service.py` |
| 수식 | `indicators/l2a/statements|price/...` |
| 카탈로그 | `indicators/catalog.py` |
| 명칭 JSON | `storage/ref/canonical_metrics.json` |
| 스키마 | `storage/schema.py`, `storage/schema_versions/` |
