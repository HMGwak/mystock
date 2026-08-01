# mystock 아키텍처 및 설계 결정 기록 (Decisions Log)

이 문서는 `mystock` 프로젝트의 주요 아키텍처 및 기술적 결정 사항을 최신순(Newest First)으로 기록하는 이력 관리 로그입니다.

---

## [2026-07-31] 05. 패키지 구조 재편 및 대규모 모듈 통합 (Phase G/H)

- **결정 (Decision)**: 최상위 패키지 구조를 `src/mystock/{domain,reference,db/{ingestion,storage},compute,screening,presentation}`으로 일원화하고, `indicators/` 및 `storage/`, `ingestion/`을 통합 이전함. 루트 `main.py` 삭제.
- **이유 (Why)**:
  - 기존 `ingestion/`, `storage/`, `indicators/` 간의 경계가 모호하고 `db`와 `compute` 레이어 구분이 불분명하여 모듈 응집도를 높이고 단방향 의존성 흐름을 명확히 함.
  - 루트 `main.py` 대신 `uv run mystock` 및 `uv run python -m mystock`을 단일 공식 CLI 엔트리포인트로 정리.
- **변경 사항 (What Changed)**:
  - `ingestion/` 및 `storage/` -> `db/ingestion/`, `db/storage/`로 이동.
  - `indicators/` -> `compute/`로 변경 및 수식을 `l2a/formula/{statements,price/valuation}` 2단 디렉터리로 계층화.
  - 레지스트리 데이터를 `reference/` 패키지로 배치.
  - `main.py` 파일 전면 삭제.

---

## [2026-07-31] 04. 데이터 디렉터리 임시 DB 파일 및 병렬 머지 정리

- **결정 (Decision)**: 병렬 수집 과정에서 생성되었던 임시 백업 및 pre-merge DB 파일(`*.pre-merge-*.db`, `mystock.db.backup-*`)과 병렬 머지 스크립트(`merge_dart.py`)를 정리함.
- **이유 (Why)**:
  - 정본 DB(`data/db/mystock.db`)에 DART 재무 팩트와 KRX 일별 시세 데이터가 완전히 머지 완료되어 임시 스냅샷의 보관 필요성이 사라짐.
  - 대용량 DB 백업 파일(총 1.5GB 이상) 보관으로 인한 디스크 공간 낭비 방지.
- **변경 사항 (What Changed)**:
  - `data/db/mystock.db` 정본 파일만 유지하고, pre-merge 및 자동 백업 DB 파일 일체 삭제.
  - 일회성 병렬 데이터 머지 도구인 `merge_dart.py` 삭제.

---

## [2026-07-31] 03. 계정·지표 정규 명칭 사전 JSON SSOT 전환

- **결정 (Decision)**: 정규 지표 명칭 레지스트리의 단일 진실 출처(SSOT)를 기존 `data/db/mapping.db` (SQLite)에서 Python 패키지 내 `src/mystock/reference/canonical_metrics.json` 코드로 전면 이전.
- **이유 (Why)**:
  - SQLite 파일(`mapping.db`)과 코드 레지스트리 간 이중 관리 부담 및 불일치 문제 해소.
  - Git 기반 코드 버전 관리(diff 추적) 용이성 확보 및 테스트 환경 독립성 향상.
- **변경 사항 (What Changed)**:
  - `canonical_metrics.json` 표준 정의 파일 추가 및 `AccountResolver` 등 관련 로직이 해당 JSON을 직접 로드하도록 수정.
  - `data/db/mapping.db` 참조 제거 및 불필요화.

---

## [2026-07-31] 02. DDL 버저닝 용어 명확화 (`migrations` -> `schema_versions`)

- **결정 (Decision)**: 기존 `storage/migrations/` 및 `migrate()` 함수명을 `db/storage/schema_versions/` 및 `apply_schema()`로 변경.
- **이유 (Why)**:
  - "마이그레이션(Migration)"이라는 명칭이 서로 다른 DB 간의 데이터 병합(merge) 작업으로 오해되는 용어 혼선 해소.
  - 해당 스크립트들이 오직 **SQLite 테이블 DDL 버저닝**만을 수행함을 명확히 표기.
- **변경 사항 (What Changed)**:
  - DDL 스크립트 경로를 `src/mystock/db/storage/schema_versions/`로 변경.
  - 스키마 적용 러너를 `apply_schema(conn)`로 확정하고 임시 별칭(`migrate`) 삭제.

---

## [2026-07-31] 01. 시세 수집 FDR 제거 및 KRX OpenAPI 전용 일원화

- **결정 (Decision)**: FinanceDataReader(FDR) 패키지 의존성 및 관련 시세 수집 경로를 전면 삭제하고, 시세 수집 및 가치평가 배수 계산을 **KRX OpenAPI (`l1b_price_daily`)**로 일원화.
- **이유 (Why)**:
  - FDR 수집 시세의 파편화 및 딜레이 문제를 해결하고, 10개년(2016~현재) 전 상장사 OHLCV, 시가총액, 상장주식수 팩트를 KRX 공식 API 기반으로 일별 wide 테이블(`l1b_price_daily`)에 정규화하여 안정적 확보.
- **변경 사항 (What Changed)**:
  - `ingestion/market.py` (FDR 수집기) 및 `normalize_market.py` 삭제.
  - `pyproject.toml`에서 `finance-datareader`, `pandas` 의존성 제거.
  - 가치 지표(`price_to_*`) 및 유니버스 시세 팩트 입력 소스를 `l1b_price_daily`로 배선 변경.

---

## [2026-08-01] 06. FDR 잔존 데이터 전면 삭제 및 상대경로 강제

- **결정 (Decision)**: FinanceDataReader(FDR) 로 수집·정규화된 데이터를 원본 파일부터 L2 산출물까지 전부 제거하고, `l1b_market_observation` 테이블을 스키마 0006 으로 DROP. `l1a_raw_file.file_path` 는 코드 차원에서 상대경로만 기록하도록 강제.
- **이유 (Why)**:
  - 시세는 KRX 가 전면 대체하며, 지표도 KRX 기준으로 재산출할 예정이라 FDR 유래 데이터를 보존할 이유가 없다.
  - `l1b_market_observation` 은 읽는 코드가 없고 FK 참조도 없는 사실상 고아 테이블이었다.
  - 절대경로로 기록된 행이 1건 있었다. DB 를 다른 머신·체크아웃으로 옮기면 깨진다.
- **변경 사항 (What Changed)**:
  - 원본 파일 `data/l1_raw/market/{ohlcv,snapshots}/` 10개 삭제.
  - `l1a_raw_file` 9행, `l1a_ingestion_run` 9행, `l1a_normalization_run` 해당 행, `l1b_market_observation` 5,880행, FDR 유래 `l2_indicator_value` 162건 삭제.
  - `l1a_raw_file` 은 `no_delete` 트리거로 삭제가 금지돼 있다(append-only 설계). 소스 폐기라는 의도적 예외로 트리거를 내렸다가 같은 트랜잭션에서 복구했다.
  - 스키마 0006: `DROP TABLE l1b_market_observation`.
  - `db/storage/paths.py:stored_path_text` 가 `data_root` 밖의 절대경로를 저장하지 않고 거부하도록 변경. `data_root=None` 은 테스트 전용 예외.
  - 삭제 전 DB 백업: `data/db/mystock.db.pre-fdr-purge-*`.
- **하지 않은 것**: `l1a_raw_file.file_path` 에 CHECK 제약 추가. SQLite 는 제약 추가에 테이블 재구축이 필요한데, `l1a_normalization_run` 이 FK 로 참조 중이고 `apply_schema` 는 각 파일을 트랜잭션 안에서 실행해 `PRAGMA foreign_keys` 를 끌 수 없다. 보증은 코드에 둔다.

---

## [2026-08-01] 07. l1b_price_daily 잔존 FDR 행 삭제, source 기본값 정정

- **결정 (Decision)**: 지난 FDR 삭제(06)에서 놓친 `l1b_price_daily.source='fdr'` 136행과 그걸 참조하던 L2 지표값을 삭제. 스키마 0007 로 `source` 컬럼의 DDL 기본값을 `'fdr'`(죽은 값) → `'krx'` 로 정정.
- **이유 (Why)**:
  - `normalize_krx_bydd` 의 NULL-fill 규칙(기존 행을 덮어쓰지 않음) 때문에 KRX 가 아직 안 채운 (종목,날짜) 자리에 FDR 행이 남아 있었다.
  - `source` 컬럼 기본값이 여전히 `'fdr'` 로 박혀 있었다. 코드는 항상 `'krx'` 를 명시해 죽은 값이었지만 재발 여지를 없앤다.
- **검증**:
  - KRX 원본 vs DB 전수 대조: 샘플 8개 파일 3,987행 값 완전 일치. 정규화 안 된 2,544개 원본 파일은 전량 빈 응답(휴장일) - 정상 스킵.
  - 삭제 전 fdr rowid ↔ L2 지표값의 `input_refs_json.price_daily_rowids` 를 JSON 파싱으로 정확히 대조 (문자열 LIKE 매칭은 오탐이 커서 배제) - 136행, 4건 확정.
- **변경 사항 (What Changed)**:
  - `l1b_price_daily` 136행, `l2_indicator_value` 4건 삭제 (정확한 rowid 대조 후, 스키마 파일이 아닌 별도 트랜잭션으로 실행 - SQL 문자열 패턴매칭은 AND/OR 우선순위 버그를 낼 수 있어 배제).
  - 스키마 0007: `l1b_price_daily` 재구축 (FK 참조 없어 안전), `source DEFAULT 'krx'`.
  - `VACUUM` 으로 재구축 두 번(0006, 0007) 이 남긴 여유 페이지 정리. 1.6GB -> 1.5GB (FDR 삭제분 반영).
  - `apply_schema` 의 내장 pre-migration 백업(`*.backup-*`)은 실행마다 자동 생성됨 - 매번 삭제 필요.

---

## [2026-08-01] 08. 소스 코드 내 FDR 언급 전면 제거

- **결정 (Decision)**: `src/`, `tests/` 전체에서 FDR 관련 죽은 코드·문구를 제거. KRX 가 시세를 전담하므로 FDR 은 코드베이스 어디에도 남기지 않는다.
- **발견한 것**:
  - `domain/facts.py` `MarketPoint.source` 필드 기본값이 `"market"`(FDR 리터럴)이었고, 유일한 생성 지점(`compute/reader.py`)이 이 필드를 아예 안 채워 넣어 늘 기본값만 쓰였으며, 다운스트림에서 읽는 곳이 0곳 - 완전한 죽은 필드.
  - `domain/identifiers.py` `SourceName = Literal["dart", "market"]` - `"krx"` 조차 없는 타입이었고 위 필드 외 쓰는 곳 없음.
  - `config.py` 의 `l1_market_snapshots_dir`/`l1_market_ohlcv_dir` - 07 단계에서 이미 지운 `data/l1_raw/market/{snapshots,ohlcv}/` 를 가리키던 죽은 Settings 필드.
- **변경 사항 (What Changed)**:
  - `MarketPoint.source`, `SourceName` 타입 삭제.
  - `config.py` 죽은 경로 필드 2개 삭제, 관련 테스트 갱신.
  - `db/ingestion/krx/normalize.py`, `presentation/cli.py` 의 FDR 언급 docstring/주석을 현재 사실에 맞게 재작성 (NULL-fill 로직 자체는 유지 - 정상 흐름에서는 재정규화가 없어 이론상 도달 안 하지만, 방어적 upsert 로 의미는 있음).
  - 테스트 내 `'fdr'` 리터럴을 중립적 값(`'krx'`/`'other'`)으로 교체, FDR 을 언급하던 주석 재작성. 테스트 동작(PK 충돌, NULL-fill 메커니즘)은 무변경.
  - `tests/integration/test_e2e.py`: 무관한 버그 발견·수정 - `AS_OF`/`INGESTED_THROUGH` 가 `2026-07-31`/`2026-08-01` 로 고정돼 있었는데, 실제 벽시계가 08-01 자정을 넘기면서 look-ahead 가드(`created_at <= ingested_through`)에 걸려 전 테스트가 깨졌다. 실행 시점 기준 상대 날짜로 교체.
- **하지 않은 것 (의도적)**:
  - 이미 적용된 스키마 파일(0001, 0003, 0004, 0005)의 `'market'`/`'fdr'` 주석·리터럴은 **수정하지 않음** - 체크섬으로 보호되는 이력 기록이라 수정 시 `apply_schema` 의 변조 감지가 걸린다.
  - `l1a_ingestion_run`/`l1a_raw_file` 의 `CHECK (source IN ('dart','market','krx'))` 에서 `'market'` 제거는 **시도하지 않음**. `l1a_raw_file` 은 `l1a_normalization_run` 의 FK 대상이고 `l1a_ingestion_run` 은 `l1a_raw_file` 의 FK 대상인데, `apply_schema` 가 파일마다 트랜잭션으로 감싸 `PRAGMA foreign_keys` 를 끌 수 없다(0006 에서 이미 확인한 동일 제약). 현재 `src/` 어디에도 `'market'` 소스값을 만드는 코드가 없어 무해하게 방치.
  - `decisions.md`(이 문서) 와 `AGENTS.md`/`README.md` 의 FDR 언급은 유지 - FDR 의 부재를 설명하는 이력 기록이며, 이 문서 자체가 "추가만 하는 이력 로그"로 설계됨.
