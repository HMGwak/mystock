# 조사: FDR / KRX / 마이그레이션 / 임시 DB

조사 기준일: 2026-07-31 (로컬 `data/db/mystock.db`).

---

## 1. FDR vs KRX — “전부 대체 가능?” 결론

### 데이터 규모 (정본 `mystock.db`)

| 저장소 | 출처 | 행 수 | 기간 |
| --- | --- | --- | --- |
| `l1b_price_daily` | **krx** | ~6,233,787 | 2016-01-04 ~ 2026-07-30 |
| `l1b_price_daily` | **fdr** | 136 | 2025-01-02 ~ 2026-07-31 (샘플 수준) |
| `l1b_market_observation` | (FDR 스냅샷 normalize) | 5,880 | 2025-01-02 ~ 2026-07-31 |
| `l1a_raw_file` source | dart 27,944 / **krx 7,730** / **market(FDR) 9** | | |

일별 OHLCV·시총·거래대금의 **시계열 정본은 사실상 KRX**다. FDR `price_daily`는 극소량 잔존.

### 그런데 FDR을 지금 지우면 안 되는 이유

L2 가치 지표(`price_to_*`)와 스크리닝 유니버스가 읽는 경로는 다르다.

| 기능 | 현재 입력 | 소스 |
| --- | --- | --- |
| 일별 시세 히스토리 | `l1b_price_daily` | **KRX 위주** |
| PER/PBR 등 **시총 분자** | `l1b_market_observation` | **FDR 스냅샷** (`ingest market` / `update`) |
| 종목 market 컬럼·당일 스냅샷 | `normalize_snapshot` | **FDR StockListing** |

특히 **2026-07-31**:

- `l1b_market_observation` ≈ 5,745건 (시총 있음)
- 같은 날 `l1b_price_daily` **krx 0건** (KRX 백필이 전일까지)

→ 오늘 시점 가치 지표는 **FDR 스냅샷 경로에 의존**.  
KRX가 필드 커버리지 상 FDR을 대체 **가능**하지만, **코드가 아직 연결되지 않음**.

### FDR 제거 전제 조건 (삭제 체크리스트)

1. 일별/당일 시총을 **KRX → `l1b_market_observation` 또는 compute가 `price_daily.marcap` 직독**하도록 변경  
2. CLI `ingest market` 의 FDR 스냅샷·`--ohlcv-from` 제거, `krx` 경로만 남김  
3. `update` 의 오늘 시세를 KRX 일자 수집으로 교체  
4. `universe` 가 FDR Market/Name 규칙 대신 KRX·DART 필드만 쓰는지 확인  
5. `market.py` / FDR 전용 normalize·테스트 제거  
6. (선택) `source='fdr'` 잔존 136행 정리 정책

**정책 합의 전 `market.py` 삭제는 하지 않는다.**  
합의 후 위 체크리스트 순서대로 제거.

---

## 2. “마이그레이션”이 하는 일 (병렬 수집과 무관)

`src/mystock/storage/migrations/` 는 **SQLite 스키마 버전 관리**다.  
재무제표 DB와 시세 DB를 합치는 도구가 **아니다**.

| 파일 | 하는 일 |
| --- | --- |
| `0001_initial.sql` | 최초 테이블 전체 생성 (`l1a_*`, `l1b_*`, `l2_*`, 쿼터 등) |
| `0002_layer_prefixes.sql` | 테이블 이름을 레이어 접두어로 rename |
| `0003_price_daily.sql` | `l1b_price_daily` wide 테이블 추가 |
| `0004_krx_source.sql` | source CHECK에 `'krx'` 허용 |
| `0005_quota_unlimited.sql` | 로컬 쿼터 상한 완화 |

러너 (`migrations.py`):

- CLI/테스트가 DB를 열 때 `migrate(conn)` 호출
- 적용 이력: `meta_schema_migration` (version + sha256)
- **이미 적용된 SQL 파일 내용을 바꾸면 거부** (새 파일 추가만)
- 기존 non-empty DB에 pending 적용 전 **sqlite backup** 생성  
  → `data/db/mystock.db.backup-YYYYMMDD…` 가 그 흔적

정본 DB에 적용된 버전:

```text
0001 initial
0002 layer_prefixes
0003 price_daily
0004 krx_source
0005 quota_unlimited
```

**삭제하면 안 된다.** 새 DB 생성·테스트 DB·스키마 진화의 정본이다.  
“임시로 썼다”고 느낀 것은 아래 **백업 파일 / 병렬 머지** 쪽일 가능성이 크다.

---

## 3. 병렬 수집·머지 (사용자 시나리오와 일치)

의도: 임시 DB에 재무(DART), 원 DB에 KRX 시세를 병렬 적재 후 정본에 합침.

### 코드

- `src/mystock/storage/merge_dart.py`  
  - **DART 수집 DB → 시세 쪽 메인 DB** 로 raw + L1b 재무를 lossless merge  
  - CLI 엔트리: 모듈 `__main__` (일상 `mystock` 서브커맨드 아님)

### `data/db/` 파일 역할 추정

| 파일 | 크기(대략) | 역할 |
| --- | --- | --- |
| **`mystock.db`** | 1.4G | **정본** (머지 후) |
| `mystock.pre-dart-merge-20260731T1800.db` | 1.0G | 머지 직전 메인(시세 쪽) 스냅샷 |
| `mystock.dart-source.pre-merge-20260731T1800.db` | 499M | 머지 직전 DART 전용 DB |
| `mystock.db.backup-*` | 13M ~ 1G | **스키마 migrate** 직전 자동 백업 (병렬 수집과 별개) |
| `mapping.db` | 20K | 계정·지표 명칭 레지스트리 (메인 DB와 분리) |

KRX 일별이 정본에 이미 들어 있으므로, **동일 목적의 병렬 머지는 더 이상 필요 없을 수 있다.**  
다만:

- `merge_dart.py` 는 “한 번 더 DART를 다른 파일에 모았다가 합칠 때” 재사용 가능  
- 당장 삭제해도 일상 파이프라인은 안 깨지지만, **히스토리 도구**로 남길지 결정 필요

정리 후보 (데이터, 코드 아님):

- 확인 후 불필요하면 pre-merge·옛 backup `.db` 를 아카이브/삭제해 디스크 확보  
- **코드 마이그레이션 러너는 유지**

---

## 4. raw 보존 경로와 source 이름

| `l1a_raw_file.source` | 의미 | 디렉터리 |
| --- | --- | --- |
| `dart` | OpenDART | `data/l1_raw/dart/` |
| `krx` | KRX OpenAPI | `data/l1_raw/market/krx_openapi/` |
| `market` | FDR (레거시 이름) | `data/l1_raw/market/snapshots`, `ohlcv/` |

FDR 폐기 시 source 문자열 `'market'` 과 raw 디렉터리 정책도 함께 정리한다.

---

## 5. 권장 다음 액션 (우선순위)

1. **문서 합의**: 이 파일 + folder/formula 문서  
2. **FDR 제거는 “대체 배선” 이슈로 별도 작업** (체크리스트 §1)  
3. **스키마 migrations 유지** — 손대지 않음  
4. **pre-merge / 대형 backup DB**: 사용자가 백업 필요 없다고 확인하면 data만 정리  
5. **registry → JSON**: [registry-json-direction.md](./registry-json-direction.md) 후속  
6. **merge_dart**: 사용 계획 없으면 “deprecated 문서화” 또는 이후 삭제
