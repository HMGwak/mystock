# mystock 정리 계획 (상세)

작성 기준: 2026-07-31.  
목적: FDR 제거·KRX 단일화, 스키마 용어 정리, 명칭 JSON, L2a formula 계층, 임시 DB 정리.

관련 문서: [walkthrough.md](./walkthrough.md) (구현 결과 안내).

---

## 1. 목표 한 줄

| 목표 | 내용 |
| --- | --- |
| 시세 | FDR 제거, **KRX OpenAPI만** → `l1b_price_daily` |
| L2a/L2b | L2a = L1b 1차 전부, L2b = 2차 파생(비움) |
| formula | `statements/*` + `price/valuation` 2단 계층 |
| 명칭 | `mapping.db` 대신 **JSON SSOT** |
| 스키마 | “migration” 혼동 해소 → `schema_versions` + `apply_schema` |
| 디스크 | 병렬 머지용 pre-merge·backup DB 정리 |

---

## 2. 용어 (혼동 방지)

### 2.1 스키마 버전 ≠ 데이터 머지

| 이름 | 하는 일 | 비고 |
| --- | --- | --- |
| `schema_versions/*.sql` + `apply_schema()` | **테이블 만들기/바꾸기** (DDL) | 예전 이름: migrations / migrate |
| (삭제) `merge_dart.py` | 임시 DART DB → 시세 DB **데이터 합치기** | 일회성 병렬 수집용 |
| pre-merge `*.db` | 머지 직전 스냅샷 파일 | 정리 대상 |

정본 `mystock.db`도 예전에 DDL 버전 파일로 만들어졌고, 이력이 `meta_schema_migration`에 있다.  
앞으로 컬럼 추가 시 **DB를 버리지 않고** 구조를 올리는 장치다. SQL 파일 **이미 적용된 내용은 수정 금지**(checksum).

### 2.2 L2 레이어

| 레이어 | 의미 |
| --- | --- |
| **L2a** | L1b에서 오는 1차 지표 (재무 + KRX 시세 배수) |
| **L2b** | 2차 파생 / 비-L1b (v1 모듈 없음) |

subject(corporation vs security)는 레이어와 직교. `price_to_*`는 L2a + security.

### 2.3 시세

| 소스 | 정책 |
| --- | --- |
| KRX OpenAPI | 유일한 수집·정규화 경로 |
| FDR | 제거 (코드·의존성·CLI) |

---

## 3. 단계 계획 (Phase)

| Phase | 내용 | 완료 조건 |
| --- | --- | --- |
| **A** | formula 이동 후 catalog/piotroski/테스트 import 복구 | `import catalog` OK, pytest green |
| **B** | FDR 삭제, compute/universe/CLI → `price_daily`, 문서 | FDR 수집 경로 없음 |
| **C** | migrations → `schema.py` / `schema_versions/` | 이름·문서 일치, SQL 바이트 불변 |
| **D** | `canonical_metrics.json` SSOT, mapping.db 비필수 | JSON만으로 resolver 동작 |
| **E** | pre-merge·backup DB 삭제, 정본 유지 | `data/db` 정리 |
| **F** | formula 계약 테스트·docs 동기화 | 트리와 테스트 일치 |
| **G** *(후순위)* | 패키지 `db/` · `compute/` rename | 전 import 이전 |
| **H** *(후순위)* | accounts/models/terms/catalog 이름 개선 | 동작 동일 |

실행 순서: **A → B → C → D → E → F** 후, 필요 시 G/H.

---

## 4. 목표 구조 (코드)

```text
src/mystock/
  domain/
  ingestion/          # dart + krx (FDR 없음)  ※ G 이후 db/ingestion
  storage/
    schema.py         # apply_schema
    schema_versions/  # NNNN_*.sql
    ref/canonical_metrics.json
  indicators/         # ※ G 이후 compute/
    l2a/
      statements/{profitability,solvency,efficiency,growth,cash_flow,quality}/
      price/valuation/
    l2b/              # empty
    catalog.py, service.py, terms.py, accounts.py, models.py
  screening/
  presentation/cli.py
data/
  db/mystock.db       # 정본
  l1_raw/...
docs/
  plan.md             # 이 문서
  walkthrough.md      # 구현 결과
```

---

## 5. Phase별 작업 상세

### A — 안정화

- `catalog.py` 정적 import → 새 패키지 경로
- `piotroski_score` 의존 ratio import 수정
- `l2a/__init__.py` re-export (호환)
- `test_indicator_modules` 트리 계약

### B — FDR → KRX

- 삭제: `ingestion/market.py`, `normalize_market.py`, FDR 단위 테스트
- `Layer1Reader.load_market_points` → `l1b_price_daily`
- universe 최신 호가 → `price_daily`
- CLI `ingest market` / `update` = KRX only
- `pyproject`: finance-datareader, pandas 제거
- provenance: `price_daily_rowids`

### C — 스키마 이름

- `migrations.py` → `schema.py` (`apply_schema`, alias `migrate`)
- `migrations/` → `schema_versions/`
- AGENTS/README 문구

### D — JSON 명칭

- SSOT: `storage/ref/canonical_metrics.json`
- `naming_registry` JSON 로드; mapping.db 불필요

### E — 디스크

- 삭제 대상: `*.pre-merge-*.db`, `mystock.db.backup-*`
- 유지: `mystock.db`

### F — 문서·계약

- formula 테스트, README/AGENTS, docs 인덱스

### G/H — 미실행 (의도)

- 패키지 rename, 모듈 리네임은 별도 작업

---

## 6. 비범위

- 이미 적용된 SQL **내용** 수정
- L1 raw gzip 대량 삭제
- 수식·status 정책 변경
- L2b 신규 지표
- `l1b_market_observation` DROP (선택, 미실행)

---

## 7. 검증 명령

```bash
uv run pytest
uv run ruff check src tests
uv run mystock --help
uv run mystock compute --layer l2a
```

실 API 수집은 요청 시에만.

---

## 8. 실행 결과 요약

Phase **A–F 완료**. 상세 변경·사용법은 [walkthrough.md](./walkthrough.md).  
후순위: G (db/compute 패키지), H (이름 개선).
