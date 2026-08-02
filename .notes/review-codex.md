Reading additional input from stdin...
OpenAI Codex v0.146.0
--------
workdir: /Users/planee/Automation/mystock
model: gpt-5.6-luna
provider: openai
approval: on-request
sandbox: read-only
reasoning effort: high
reasoning summaries: none
session id: 019fbfaa-f85d-7771-b8d4-030a339d904a
--------
user
# L2a 지표 계산 계획 — 3차 리뷰 요청

당신은 한국 주식 재무데이터 파이프라인의 아키텍처 리뷰어입니다.
아래 계획서는 이미 Z.ai / Grok 리뷰를 한 차례 거쳤고, 이번에 Claude가 실제 DB와
코드에 대조 검증한 결과 여러 모순이 발견되어 사용자가 4가지 결정을 내렸습니다.

**요청**: 사용자 결정을 전제로, 남은 미결 쟁점에 대해 구체적이고 실행 가능한
설계안을 제시하세요. 일반론이 아니라 이 스키마/이 데이터에 맞는 답을 원합니다.
동의만 하지 말고, 결정 자체에 결함이 있으면 반박하세요.

---

## 1. 시스템 맥락

파이프라인은 엄격히 단방향입니다.

```
DART/KRX API -> L1a(원본 보존, TEXT) -> L1b(정규화 사실, 타입 확정) -> L2a(지표)
```

- L1a: `dart_filing`(공시목록), `dart_financial_row`(fnlttSinglAcntAll.json 행),
  `dart_company`(회사개황, `acc_mt`=결산월), `krx_daily_quote`
- L1b(SQLite STRICT): `l1b_dart_corp`, `l1b_dart_filing`, `l1b_dart_fs_bs`,
  `l1b_dart_fs_is`, `l1b_dart_fs_cf`, `l1b_krx_price_daily`, `meta_l1b`
- L1b FS 테이블 PK: `(corp_code, bsns_year, reprt_code)` — fs_div는 PK 아님
  (보고서 단위로 CFS 우선, CFS 전무할 때만 OFS)

### 관련 L1b 스키마 (발췌)

```sql
CREATE TABLE l1b_dart_fs_is (
    corp_code TEXT NOT NULL, bsns_year TEXT NOT NULL, reprt_code TEXT NOT NULL,
    fs_div TEXT NOT NULL CHECK (fs_div IN ('CFS','OFS')),
    sj_div TEXT NOT NULL CHECK (sj_div IN ('IS','CIS')),
    period_end TEXT NOT NULL, period_start TEXT NOT NULL,
    period_months INTEGER NOT NULL, currency TEXT,
    profit_before_tax INTEGER, net_income INTEGER, income_tax_expense INTEGER,
    operating_profit INTEGER, comprehensive_income INTEGER, revenue INTEGER,
    finance_income INTEGER, finance_costs INTEGER,
    eps_basic REAL, eps_diluted REAL,
    cost_of_sales INTEGER, gross_profit INTEGER, sga INTEGER,
    source_rcept_no TEXT, available_at TEXT,
    has_later_correction INTEGER NOT NULL, mapping_conflicts_json TEXT,
    PRIMARY KEY (corp_code, bsns_year, reprt_code)
) STRICT;

CREATE TABLE l1b_krx_price_daily (
    stock_code TEXT NOT NULL, trade_date TEXT NOT NULL, isu_nm TEXT NOT NULL,
    mkt_nm TEXT NOT NULL, sect_tp_nm TEXT NOT NULL,
    close_price INTEGER NOT NULL, open_price INTEGER NOT NULL,
    high_price INTEGER NOT NULL, low_price INTEGER NOT NULL,
    volume INTEGER NOT NULL, trading_value INTEGER NOT NULL,
    listed_shares INTEGER NOT NULL,
    PRIMARY KEY (stock_code, trade_date)
) STRICT;

-- l1b_dart_corp: corp_code PK, stock_code UNIQUE, fiscal_month INTEGER NOT NULL(1-12)
-- l1b_dart_filing: rcept_no PK, corp_code, bsns_year, reprt_code, rcept_date,
--                  is_correction, correction_kind
```

DART 보고서코드: `11011`=사업(연간), `11012`=반기, `11013`=1분기, `11014`=3분기

기간 계산은 순수함수 `period.py`가 담당:
- `period_end(bsns_year, reprt_code, fiscal_month)` — 결산월 기준 오프셋
  `{11011:0, 11013:3, 11012:6, 11014:9}` 를 결산월에 더해 mod 12
- `period_months(sj_div, reprt_code)` — BS는 None(시점),
  IS/CIS는 사업보고서 12 / 그 외 **3**, CF는 11013:3, 11012:6, 11014:9, 11011:12

### 실측 데이터 사실 (Claude가 layer1a.db 읽기전용 대조로 확인)

- 정기공시 약 49,767건, 그중 정정공시 약 5,943건
- 재무행 보유 corp 2,940곳 — **전부 `dart_company.acc_mt`(결산월) 보유, 누락 0건**
- 비12월 결산 corp 142곳, 해당 정기공시 888건
- 비12월 결산사에서 "공시명 suffix 연도 ≠ 재무행 bsns_year" 사례는 **0건**
- 중간보고서 IS/CIS 646,359행 중 637,995행이 `thstrm_add_amount`(누적)를 별도 보유
  → `thstrm_amount`는 당분기 3개월 값이 맞음 (반기보고서 IS = 2분기 단독)
- 최신 공시 접수번호가 재무행에 없는 조합 163개 (첨부정정 143, 기재정정 12, 기타 8)
- 결산월 반영 후에도 설명 안 되는 보고서코드 불일치 조합 27개
- `rcept_no[:8] != rcept_dt` 인 공시 238건 → 접수번호에서 날짜 추정 금지
- DART 재무 API는 정정 후 재호출해도 이전 `rcept_no`와 동일 payload를 반환하는
  사례가 실증됨 → 재호출 성공이 최신값을 보장하지 않음

---

## 2. 사용자가 확정한 결정 (변경 불가 전제)

**결정 1 — L2는 무조건 L1b만 참조한다.**
L2 계산에 필요한 값이 L1b에 없으면, L1a→L1b로 먼저 파생시킨 뒤 L2가 L1b를 읽는다.
L2가 L1a를 직접 조회하거나 원본 payload를 다시 읽는 경로는 존재하지 않는다.

**결정 2 — 레이어 의존은 오직 단방향이다.**
데이터 흐름뿐 아니라 **모듈 import 그래프도** 단방향이어야 한다. 하위 레이어가
상위 레이어를 import하는 것은 설계 오류다. 공유가 필요한 순수 로직(회계기간 계산,
보고서 정체성 판정, 숫자 파싱)은 **가장 낮은 소비자 레이어 또는 그 아래의
레이어중립 모듈**에 두고 상위가 import한다. 역방향 우회는 허용하지 않는다.

(따라서 원안의 `l2a/filing/periodic_report_identity.py`를 L1b의
`db/derive/filing.py`가 import하는 구조는 폐기됨.)

**결정 3 — EPS는 float 문제를 회피한다.**
계획서는 float 기반 재무계산을 금지하는데 L1b의 `eps_basic/eps_diluted`만 REAL이다.
PER은 EPS를 쓰지 않고 `close_price × listed_shares ÷ net_income`으로 계산하는 방향.

**결정 4 — 연율화가 표준 계산법이다.**
중간보고서(반기/분기)의 flow 지표는 연율화하거나, 아니면 사업보고서(11011)만
가지고 계산한다. 회계기간 정보는 이미 `period_start/period_end/period_months`로
테이블에 정리돼 있으니 그것을 이용한다.

---

## 3. 당신에게 묻는 미결 쟁점

각 항목에 대해 **구체적인 설계 결정과 그 근거**를 제시하세요.

### 쟁점 A — 연율화 규칙의 정확한 정의
결정 4를 실제 규칙으로 만들어야 합니다.
- flow 지표(ROE, ROA, 마진, 회전율)에서 중간보고서를 어떻게 다룰 것인가?
  (a) 4분기 롤링 합계(TTM)로 연율화 — 그러나 L1b IS는 분기 단독 3개월값이고
      각 분기가 독립 행이므로 4개 행 모두 eligible해야 함
  (b) 단순 연율화(3개월 × 4) — 계절성 왜곡
  (c) 중간보고서는 아예 `not_applicable`, 사업보고서만 계산
- 마진율처럼 분자/분모가 같은 기간이라 연율화가 불필요한 지표와,
  ROE처럼 flow ÷ stock 이라 연율화가 필요한 지표를 어떻게 구분해 선언할 것인가?
- CF는 YTD(3/6/9/12개월)이고 IS는 분기 단독(3개월)이라 시간 의미가 다릅니다.
  같은 지표 테이블에서 이 둘을 결합하는 지표(예: 영업현금흐름/순이익)를
  어떻게 정의해야 하는가?
- 위 규칙을 레지스트리에 어떤 필드로 선언해야 계약 테스트가 가능한가?

### 쟁점 B — 단방향 제약 하의 모듈 배치
결정 2를 만족하는 구체적 파일 배치를 제안하세요.
- 보고서 정체성 판정(결산월 인식 `reprt_code` 증명)은 L1b와 L2a가 모두 필요합니다.
  현재 `db/derive/period.py`가 유사한 순수 모듈의 선례입니다.
- "레이어중립 모듈"을 어디에 둘 것인가? 별도 최상위 패키지인가,
  아니면 L1b 패키지 안에 두고 L2가 import하는가? 각각의 함정은?
- 순수성(no SQLite/파일/네트워크/시계)을 테스트로 강제하는 현실적 방법은?

### 쟁점 C — 최신성 게이트의 기본 실패 모드
계획서 원안은 "대상 범위에 차단 보고서가 하나라도 있으면 발행 전 전체 실패"를
기본 모드로 하고 `--allow-partial`을 옵션으로 뒀습니다. 그런데 163+27개 차단
조합이 상존하므로 기본 명령은 **영구히 성공할 수 없습니다**.
- 사용자는 fail-fast를 선호합니다. 이 선호를 지키면서도 기본 명령이 실사용
  가능하게 하려면 게이트 기준을 어떻게 설계해야 하는가?
- baseline 대비 증가분으로 판정하는 방식의 위험은? (baseline 조작 가능성 등)

### 쟁점 D — PER/PBR 등 시장결합 지표의 입력 계약
결정 3에 따라 EPS를 안 쓴다면:
- PER = `close_price × listed_shares ÷ net_income` 이 타당한가? 함정은?
  (자기주식, 우선주 제외 여부, `listed_shares`가 보통주만인지)
- `market_date`가 재무 `available_at`보다 이전이면 look-ahead bias입니다.
  이 검증을 어디에서(로더/러너/공식) 강제해야 하는가?
- 시가총액 기준 지표의 키가 `(stock_code, bsns_year, reprt_code, market_date)`
  인데, 재무는 `corp_code` 키입니다. 조인 경로와 실패 모드는?

### 쟁점 E — 27개 identity conflict의 처리
비12월 결산 가설은 데이터로 배제됐습니다(불일치 0건). 원인 미상인 27개를
그대로 quarantine fixture로 고정하면 회귀방지가 아니라 현상보존이 됩니다.
- 원인 규명을 위해 L1a에서 확인해볼 만한 구체적 가설은?
- 원인을 모르는 채로 진행해야 한다면, 어떤 형태로 기록해야 나중에
  원인이 밝혀졌을 때 안전하게 해제할 수 있는가?

---

## 4. 참고: 계획서 원안의 나머지 골격 (유지 예정)

- 지표별 독립 STRICT 물리 테이블, Decimal은 정규 문자열(`value_text`)로 저장
- 공통 결과 컬럼: `value_text, unit, status, reason_code, formula_version,`
  `source_rcept_no, source_rcept_date, source_correction_kind, source_available_at,`
  `input_fingerprint, provenance_json, compute_run_id`
- 상태: 계산 전 게이트(`eligible/blocked_stale/blocked_identity_conflict/`
  `blocked_receipt_invalid/blocked_cross_statement_mismatch/missing_payload/`
  `freshness_unproven`) + 계산 결과(`ok/missing/not_applicable/invalid_input`)
- 공식 파일은 명시적 키워드 인자만 받고 DB/파일/네트워크/시계 접근 금지,
  기간 선택·계정 매핑·최근값 선택도 금지 (러너의 책임)
- 정적 레지스트리(동적 파일 스캔 금지), 시작 시 시그니처/DDL 계약 검증
- `input_fingerprint` = SHA-256(canonical JSON), account-map 버전/해시 포함
- 발행은 staging → 검증 → `BEGIN IMMEDIATE` → 교체 → COMMIT 로 원자적
- 정정공시는 최신 payload를 증명 못하면 차단 (첨부정정도 과잉차단이 의도된 동작)

## 5. 출력 형식

쟁점 A~E 순서로, 각각:
1. 권고 설계 (구체적으로 — 컬럼명/필드명/파일경로 수준까지)
2. 근거
3. 이 설계가 틀릴 수 있는 조건 / 남는 위험

마지막에 "사용자 결정 1~4 중 재고가 필요한 것" 섹션을 두고, 없으면 없다고 쓰세요.
분량은 요점 위주로. 코드는 계약을 보여줄 때만.
2026-08-01T23:31:21.019939Z ERROR rmcp::transport::worker: worker quit with fatal: Transport channel closed, when AuthRequired(AuthRequiredError { www_authenticate_header: "Bearer realm=\"OAuth\", resource_metadata=\"https://mcp.cloudflare.com/.well-known/oauth-protected-resource/mcp\", error=\"invalid_token\", error_description=\"Missing or invalid access token\"" })
2026-08-01T23:31:21.545285Z ERROR rmcp::transport::worker: worker quit with fatal: Transport channel closed, when AuthRequired(AuthRequiredError { www_authenticate_header: "Bearer realm=\"OAuth\", resource_metadata=\"https://mcp.cloudflare.com/.well-known/oauth-protected-resource/mcp\", error=\"invalid_token\", error_description=\"Missing or invalid access token\"" })
hook: SessionStart
hook: SessionStart Completed
hook: UserPromptSubmit
hook: UserPromptSubmit Completed
codex
실제 저장소의 기간 계산·L1b 파생·계산 레지스트리 구조를 확인해, 제시된 실측 사실과 충돌하는 지점이 없는지 대조하겠습니다. 변경은 하지 않고 설계 검토만 수행합니다.
hook: PreToolUse
hook: PreToolUse Completed
exec
/bin/zsh -lc "rg --files -g '"'!*'"\\.pyc' | sort | sed -n '1,160p' && printf '\\n--- period / registry references ---\\n' && rg -n \"period_end|period_months|registry|indicator|available_at|listed_shares|reprt_code|identity\" src tests docs -g '*.py' -g '*.sql' -g '*.md' | sed -n '1,240p'" in /Users/planee/Automation/mystock
 succeeded in 0ms:
AGENTS.md
CLAUDE.md
README.md
docs/README.md
docs/architecture.md
docs/decisions.md
new/HANDOFF.md
new/IMPLEMENTATION-PLAN.md
new/PLAN-L1B.md
new/mystock/__init__.py
new/mystock/config.py
new/mystock/db/__init__.py
new/mystock/db/derive/__init__.py
new/mystock/db/derive/accounts.py
new/mystock/db/derive/corporation.py
new/mystock/db/derive/filing.py
new/mystock/db/derive/period.py
new/mystock/db/derive/price.py
new/mystock/db/ingestion/__init__.py
new/mystock/db/ingestion/dart/__init__.py
new/mystock/db/ingestion/dart/backfill.py
new/mystock/db/ingestion/dart/client.py
new/mystock/db/ingestion/dart/filings.py
new/mystock/db/ingestion/dart/load.py
new/mystock/db/ingestion/dart/raw.py
new/mystock/db/ingestion/dart/reconcile.py
new/mystock/db/ingestion/krx/__init__.py
new/mystock/db/ingestion/krx/client.py
new/mystock/db/ingestion/krx/load.py
new/mystock/db/ingestion/krx/raw.py
new/mystock/db/storage/__init__.py
new/mystock/db/storage/connection.py
new/mystock/db/storage/layer1a.sql
new/mystock/db/storage/layer1b.sql
new/mystock/presentation/__init__.py
new/mystock/presentation/cli.py
new/mystock/reference/account_map.json
new/pyproject.toml
new/scripts/verify_dart_l1a.py
new/tests/test_dart_backfill.py
new/tests/test_dart_filings_reconcile.py
new/tests/test_dart_layer1a.py
new/tests/test_krx_layer1a.py
new/tests/test_l1b_accounts_integration.py
new/tests/test_l1b_filing.py
new/tests/test_l1b_period.py
new/tests/test_layer1b_derive.py
new/uv.lock
pyproject.toml
src/mystock/__init__.py
src/mystock/__main__.py
src/mystock/compute/__init__.py
src/mystock/compute/account_mapping.py
src/mystock/compute/catalog.py
src/mystock/compute/context.py
src/mystock/compute/definitions.py
src/mystock/compute/engine.py
src/mystock/compute/l2a/__init__.py
src/mystock/compute/l2a/formula/__init__.py
src/mystock/compute/l2a/formula/price/__init__.py
src/mystock/compute/l2a/formula/price/valuation/__init__.py
src/mystock/compute/l2a/formula/price/valuation/price_to_book_ratio.py
src/mystock/compute/l2a/formula/price/valuation/price_to_cash_flow_ratio.py
src/mystock/compute/l2a/formula/price/valuation/price_to_earnings_ratio.py
src/mystock/compute/l2a/formula/price/valuation/price_to_sales_ratio.py
src/mystock/compute/l2a/formula/statements/__init__.py
src/mystock/compute/l2a/formula/statements/cash_flow/__init__.py
src/mystock/compute/l2a/formula/statements/cash_flow/free_cash_flow.py
src/mystock/compute/l2a/formula/statements/cash_flow/operating_cash_flow.py
src/mystock/compute/l2a/formula/statements/cash_flow/operating_cash_flow_to_net_income.py
src/mystock/compute/l2a/formula/statements/efficiency/__init__.py
src/mystock/compute/l2a/formula/statements/efficiency/asset_turnover_ratio.py
src/mystock/compute/l2a/formula/statements/growth/__init__.py
src/mystock/compute/l2a/formula/statements/growth/net_income_year_over_year_growth.py
src/mystock/compute/l2a/formula/statements/growth/operating_profit_year_over_year_growth.py
src/mystock/compute/l2a/formula/statements/growth/revenue_compound_annual_growth_rate_3year.py
src/mystock/compute/l2a/formula/statements/growth/revenue_year_over_year_growth.py
src/mystock/compute/l2a/formula/statements/profitability/__init__.py
src/mystock/compute/l2a/formula/statements/profitability/gross_profit_margin.py
src/mystock/compute/l2a/formula/statements/profitability/net_profit_margin.py
src/mystock/compute/l2a/formula/statements/profitability/operating_profit_margin.py
src/mystock/compute/l2a/formula/statements/profitability/return_on_assets.py
src/mystock/compute/l2a/formula/statements/profitability/return_on_equity.py
src/mystock/compute/l2a/formula/statements/quality/__init__.py
src/mystock/compute/l2a/formula/statements/quality/piotroski_score.py
src/mystock/compute/l2a/formula/statements/solvency/__init__.py
src/mystock/compute/l2a/formula/statements/solvency/current_ratio.py
src/mystock/compute/l2a/formula/statements/solvency/debt_to_equity_ratio.py
src/mystock/compute/l2a/formula/statements/solvency/interest_coverage_ratio.py
src/mystock/compute/l2b/README.md
src/mystock/compute/l2b/__init__.py
src/mystock/compute/reader.py
src/mystock/compute/terms.py
src/mystock/compute/timestamps.py
src/mystock/config.py
src/mystock/db/__init__.py
src/mystock/db/ingestion/__init__.py
src/mystock/db/ingestion/dart/__init__.py
src/mystock/db/ingestion/dart/client.py
src/mystock/db/ingestion/dart/collector.py
src/mystock/db/ingestion/dart/normalize.py
src/mystock/db/ingestion/krx/__init__.py
src/mystock/db/ingestion/krx/client.py
src/mystock/db/ingestion/krx/collector.py
src/mystock/db/ingestion/krx/normalize.py
src/mystock/db/storage/__init__.py
src/mystock/db/storage/database.py
src/mystock/db/storage/paths.py
src/mystock/db/storage/schema.py
src/mystock/db/storage/schema_versions/0001_initial.sql
src/mystock/db/storage/schema_versions/0002_layer_prefixes.sql
src/mystock/db/storage/schema_versions/0003_price_daily.sql
src/mystock/db/storage/schema_versions/0004_krx_source.sql
src/mystock/db/storage/schema_versions/0005_quota_unlimited.sql
src/mystock/db/storage/schema_versions/0006_drop_market_observation.sql
src/mystock/db/storage/schema_versions/0007_price_daily_krx_default.sql
src/mystock/domain/__init__.py
src/mystock/domain/facts.py
src/mystock/domain/identifiers.py
src/mystock/presentation/__init__.py
src/mystock/presentation/cli.py
src/mystock/reference/__init__.py
src/mystock/reference/canonical_metrics.json
src/mystock/reference/canonical_metrics.py
src/mystock/reference/sectors.py
src/mystock/screening/__init__.py
src/mystock/screening/models.py
src/mystock/screening/scorecards.py
src/mystock/screening/service.py
src/mystock/screening/universe.py
tests/__init__.py
tests/conftest.py
tests/fixtures/README.md
tests/fixtures/dart/dart_fnltt_annual_11011.json
tests/fixtures/dart/dart_fnltt_e2e_bank_11011.json
tests/fixtures/dart/dart_fnltt_e2e_samsung_like_11011.json
tests/fixtures/dart/dart_fnltt_interim_11013.json
tests/fixtures/krx/krx_kospi_sample.json
tests/fixtures/krx/krx_ksdaq_sample.json
tests/fixtures/real/dart_fnltt_real_ofs_312610_2024_OFS.json
tests/fixtures/real/dart_fnltt_real_samsung_2024_CFS.json
tests/fixtures/real/dart_fnltt_real_shinhan_2024_CFS.json
tests/integration/__init__.py
tests/integration/conftest.py
tests/integration/test_bootstrap.py
tests/integration/test_cli.py
tests/integration/test_compute_engine.py
tests/integration/test_compute_layer_selection.py
tests/integration/test_dart_client.py
tests/integration/test_e2e.py
tests/integration/test_filing_discovery.py
tests/integration/test_filing_period_regressions.py
tests/integration/test_ingest_dart.py
tests/unit/__init__.py
tests/unit/conftest.py
tests/unit/formula_fixtures.py
tests/unit/test_account_mapping.py
tests/unit/test_canonical_metrics.py
tests/unit/test_config.py
tests/unit/test_dart_normalize.py

--- period / registry references ---
tests/fixtures/README.md:9:## DART report codes (`reprt_code`)
src/mystock/screening/universe.py:23:   indicators instead of the industrial ratio catalog) is planned; until it
src/mystock/screening/universe.py:25:   not_applicable indicators.
docs/decisions.md:9:- **결정 (Decision)**: 최상위 패키지 구조를 `src/mystock/{domain,reference,db/{ingestion,storage},compute,screening,presentation}`으로 일원화하고, `indicators/` 및 `storage/`, `ingestion/`을 통합 이전함. 루트 `main.py` 삭제.
docs/decisions.md:11:  - 기존 `ingestion/`, `storage/`, `indicators/` 간의 경계가 모호하고 `db`와 `compute` 레이어 구분이 불분명하여 모듈 응집도를 높이고 단방향 의존성 흐름을 명확히 함.
docs/decisions.md:15:  - `indicators/` -> `compute/`로 변경 및 수식을 `l2a/formula/{statements,price/valuation}` 2단 디렉터리로 계층화.
docs/decisions.md:78:  - `l1a_raw_file` 9행, `l1a_ingestion_run` 9행, `l1a_normalization_run` 해당 행, `l1b_market_observation` 5,880행, FDR 유래 `l2_indicator_value` 162건 삭제.
docs/decisions.md:97:  - `l1b_price_daily` 136행, `l2_indicator_value` 4건 삭제 (정확한 rowid 대조 후, 스키마 파일이 아닌 별도 트랜잭션으로 실행 - SQL 문자열 패턴매칭은 AND/OR 우선순위 버그를 낼 수 있어 배제).
docs/architecture.md:57:│   ├── engine.py            # 계산 실행 (recompute_indicators, latest_compute_run)
docs/architecture.md:117:4. **`compute`**: L1b 팩트만 읽어 L2 지표를 계산하고 `l2_indicator_value` 테이블에 결과를 발행합니다.
src/mystock/screening/scorecards.py:6:Indicator value scale note: ratio indicators (return_on_equity,
src/mystock/screening/scorecards.py:19:# financial-specific indicators exist.
src/mystock/screening/scorecards.py:23:# indicator catalog has no operating-profit LEVEL indicator, and margin > 0
tests/integration/conftest.py:66:        " period_role, value_semantics, period_start, period_end, duration_days)"
tests/integration/conftest.py:241:        " listed_shares_text, source, first_ingested_at)"
tests/integration/conftest.py:249:        " listed_shares_text, source, first_ingested_at)"
tests/integration/test_filing_period_regressions.py:5:select_filings and compute silently published zero indicator rows.
tests/integration/test_filing_period_regressions.py:8:resolved period_end -> conflicting_values on every balance-sheet ratio.
tests/integration/test_filing_period_regressions.py:24:from mystock.compute.engine import recompute_indicators
tests/integration/test_filing_period_regressions.py:37:# One (reprt_code, rcept_no, balance-sheet scale) per report slot of FY2025.
tests/integration/test_filing_period_regressions.py:65:def _report_payload(reprt_code: str, rcept_no: str, bs_scale: Decimal) -> bytes:
tests/integration/test_filing_period_regressions.py:68:    Rows keep their structure; only the identity fields change plus, for
tests/integration/test_filing_period_regressions.py:76:        updated["reprt_code"] = reprt_code
tests/integration/test_filing_period_regressions.py:88:    """Answer fnlttSinglAcntAll with the payload for the requested reprt_code."""
tests/integration/test_filing_period_regressions.py:95:        return httpx.Response(200, content=self.payloads[request.url.params["reprt_code"]])
tests/integration/test_filing_period_regressions.py:114:    reprt_code: str,
tests/integration/test_filing_period_regressions.py:121:        transport=httpx.MockTransport(ReportRouter({reprt_code: payload})),
tests/integration/test_filing_period_regressions.py:132:            reprt_code=reprt_code,
tests/integration/test_filing_period_regressions.py:155:    for reprt_code, rcept_no, scale in REPORT_SLOTS:
tests/integration/test_filing_period_regressions.py:156:        _ingest_slot(db_conn, tmp_path, reprt_code, _report_payload(reprt_code, rcept_no, scale))
tests/integration/test_filing_period_regressions.py:163:            "SELECT f.report_code, rp.period_end FROM l1b_report_period rp"
tests/integration/test_filing_period_regressions.py:168:    for reprt_code, label in EXPECTED_QUARTER_LABEL.items():
tests/integration/test_filing_period_regressions.py:169:        assert labels[reprt_code] == label
tests/integration/test_filing_period_regressions.py:176:    run_id = recompute_indicators(db_conn, snapshot)
tests/integration/test_filing_period_regressions.py:181:        "SELECT COUNT(*) FROM l2_indicator_value WHERE reason_code = 'conflicting_values'"
tests/integration/test_filing_period_regressions.py:187:            "SELECT indicator_code, status, value_text FROM l2_indicator_value"
tests/integration/test_filing_period_regressions.py:188:            " WHERE indicator_code IN ('debt_to_equity_ratio', 'current_ratio',"
tests/integration/test_filing_period_regressions.py:218:        " period_role, value_semantics, period_start, period_end, duration_days)"
tests/integration/test_filing_period_regressions.py:235:    run_id = recompute_indicators(db_conn, snapshot)
tests/integration/test_filing_period_regressions.py:243:        "SELECT COUNT(*) FROM l2_indicator_value WHERE compute_run_id = ?", (run_id,)
src/mystock/screening/models.py:30:    """One comparison against one indicator value.
src/mystock/screening/models.py:35:    policy applied when the indicator has no usable value (no row or
src/mystock/screening/models.py:43:    indicator: str
src/mystock/screening/models.py:85:    indicator: str
src/mystock/screening/models.py:96:        if self.condition.indicator != self.indicator:
src/mystock/screening/models.py:97:            raise ValueError("condition.indicator must match term indicator")
src/mystock/screening/models.py:124:        "indicator": rule.indicator,
src/mystock/screening/models.py:142:                "indicator": t.indicator,
tests/integration/test_ingest_dart.py:101:            reprt_code="11011",
tests/integration/test_compute_engine.py:9:- happy path: run publishes complete + expected indicator rows/values
tests/integration/test_compute_engine.py:11:- exception injected mid-compute -> run failed, ZERO l2_indicator_value rows
tests/integration/test_compute_engine.py:28:from mystock.compute.engine import recompute_indicators
tests/integration/test_compute_engine.py:61:        "SELECT subject_kind, subject_id, indicator_code, value_text, status,"
tests/integration/test_compute_engine.py:62:        " reason_code, input_refs_json FROM l2_indicator_value WHERE compute_run_id = ?",
tests/integration/test_compute_engine.py:68:def test_run_publishes_expected_indicators(db_conn: sqlite3.Connection) -> None:
tests/integration/test_compute_engine.py:71:    run_id = recompute_indicators(db_conn, _snapshot(), now=lambda: NOW)
tests/integration/test_compute_engine.py:142:    run_id = recompute_indicators(db_conn, snapshot, now=lambda: NOW)
tests/integration/test_compute_engine.py:152:    first = recompute_indicators(db_conn, _snapshot(), now=lambda: NOW)
tests/integration/test_compute_engine.py:153:    second = recompute_indicators(db_conn, _snapshot(), now=lambda: NOW)
tests/integration/test_compute_engine.py:174:    monkeypatch.setattr("mystock.compute.engine.compute_company_indicators", boom)
tests/integration/test_compute_engine.py:176:    run_id = recompute_indicators(db_conn, _snapshot(), now=lambda: NOW)
tests/integration/test_compute_engine.py:185:            "SELECT COUNT(*) FROM l2_indicator_value WHERE compute_run_id = ?", (run_id,)
tests/integration/test_compute_engine.py:194:    run_id = recompute_indicators(db_conn, _snapshot(), now=lambda: NOW)
tests/integration/test_compute_engine.py:211:    clean_run = recompute_indicators(clean, _snapshot(), now=lambda: NOW)
tests/integration/test_compute_engine.py:223:    run_id = recompute_indicators(
tests/integration/test_compute_layer_selection.py:3:L2a: first-order indicators derived from L1b facts (financial statements AND
tests/integration/test_compute_layer_selection.py:7:L2b: second-order / non-L1b indicators. Empty in v1; compute --layer l2b
tests/integration/test_compute_layer_selection.py:8:publishes a complete run with zero indicator rows.
tests/integration/test_compute_layer_selection.py:25:    recompute_indicators,
tests/integration/test_compute_layer_selection.py:52:        "SELECT subject_kind, indicator_code FROM l2_indicator_value"
tests/integration/test_compute_layer_selection.py:89:    run_id = recompute_indicators(conn, _snapshot(), layer="l2a")
tests/integration/test_compute_layer_selection.py:92:    assert rows, "l2a run must publish indicator rows"
tests/integration/test_compute_layer_selection.py:109:    run_id = recompute_indicators(conn, _snapshot(), layer="l2b")
tests/integration/test_compute_layer_selection.py:118:    run_all = recompute_indicators(conn, _snapshot(), layer="all")
tests/integration/test_compute_layer_selection.py:119:    run_l2a = recompute_indicators(conn, _snapshot(), layer="l2a")
tests/integration/test_compute_layer_selection.py:131:    run_id = recompute_indicators(conn, _snapshot(), layer="l2a")
tests/integration/test_compute_layer_selection.py:143:    term_status = {term["indicator"]: term["status"] for term in corp1_details["terms"]}
tests/integration/test_bootstrap.py:44:def _statement_payload(corp_code: str, year: str, reprt_code: str, receipt_suffix: int) -> bytes:
tests/integration/test_bootstrap.py:57:        row["reprt_code"] = reprt_code
tests/integration/test_bootstrap.py:78:            for key in ("corp_code", "bsns_year", "reprt_code", "fs_div")
tests/integration/test_bootstrap.py:90:        slot = (params["corp_code"], params["bsns_year"], params["reprt_code"])
tests/integration/test_bootstrap.py:99:        (r["corp_code"], r["bsns_year"], r["reprt_code"], r["fs_div"]) for r in router.requests
tests/integration/test_bootstrap.py:209:    assert result.reprt_codes == REPRT_CODES
tests/integration/test_filing_discovery.py:543:    fin_params = {"corp_code": CORP, "bsns_year": "2024", "reprt_code": "11011"}
tests/integration/test_cli.py:272:        "recompute_indicators",
tests/integration/test_cli.py:288:        cli, "recompute_indicators", lambda conn, snapshot, layer="all": 3
tests/integration/test_cli.py:308:        cli, "recompute_indicators", lambda conn, snapshot, layer="all": 4
src/mystock/screening/service.py:3:Reads Layer 2 ONLY: l2_indicator_value rows from one complete l2_compute_run.
src/mystock/screening/service.py:7:    -> load corporation-subject indicator values
src/mystock/screening/service.py:52:    """One l2_indicator_value row as the engine sees it."""
src/mystock/screening/service.py:88:        "SELECT subject_id, indicator_code, status, value_text, reason_code"
src/mystock/screening/service.py:89:        " FROM l2_indicator_value"
src/mystock/screening/service.py:99:    # Compute publishes valuation indicators per security. Project each common
src/mystock/screening/service.py:105:        " iv.indicator_code, iv.status, iv.value_text, iv.reason_code"
src/mystock/screening/service.py:106:        " FROM l2_indicator_value iv"
src/mystock/screening/service.py:110:        " ORDER BY s.corporation_id, s.stock_code, iv.indicator_code",
src/mystock/screening/service.py:148:        "indicator": rule.indicator,
src/mystock/screening/service.py:156:        "reason_code": cell.reason_code if cell is not None else "no_indicator_row",
src/mystock/screening/service.py:167:        cell = cells.get(rule.indicator)
src/mystock/screening/service.py:176:        cell = cells.get(term.indicator)
src/mystock/screening/service.py:189:                "indicator": term.indicator,
src/mystock/screening/service.py:195:                "reason_code": cell.reason_code if cell is not None else "no_indicator_row",
src/mystock/domain/facts.py:43:    period_end: date
src/mystock/domain/facts.py:54:    ``close`` is always present; ``market_cap``/``listed_shares`` are None when
src/mystock/domain/facts.py:62:    listed_shares: Decimal | None
src/mystock/compute/account_mapping.py:28:from mystock.reference.canonical_metrics import load_registry
src/mystock/compute/account_mapping.py:136:    Construction loads the canonical metric registry from the package JSON
src/mystock/compute/account_mapping.py:148:        registered = frozenset(row.code for row in load_registry())
src/mystock/compute/account_mapping.py:209:                fact.period_end,
src/mystock/compute/account_mapping.py:230:                fact.period_end,
src/mystock/domain/identifiers.py:16:# DART reprt_code: 1분기 / 반기 / 3분기 / 사업보고서(annual).
tests/unit/test_universe.py:87:            " listed_shares_text, source, first_ingested_at)"
tests/unit/test_universe.py:283:def _add_indicator_run(conn: sqlite3.Connection, corp_ids: list[int]) -> None:
tests/unit/test_universe.py:304:                "INSERT INTO l2_indicator_value (compute_run_id, subject_kind, subject_id,"
tests/unit/test_universe.py:305:                " indicator_code, basis, value_text, status, reason_code, input_refs_json,"
tests/unit/test_universe.py:317:    _add_indicator_run(db_conn, [industrial_id, bank_id])
tests/unit/test_universe.py:328:    # Same perfect indicators, but the bank is universe-excluded: passed=0,
tests/integration/test_e2e.py:48:from mystock.compute.engine import recompute_indicators
tests/integration/test_e2e.py:114:        " listed_shares_text, source, first_ingested_at)"
tests/integration/test_e2e.py:164:                reprt_code="11011",
tests/integration/test_e2e.py:180:    run_id = recompute_indicators(
tests/integration/test_e2e.py:190:def _indicator(conn: sqlite3.Connection, run_id: int, corp_id: int, code: str):
tests/integration/test_e2e.py:192:        "SELECT value_text, status, reason_code FROM l2_indicator_value"
tests/integration/test_e2e.py:194:        " AND indicator_code = ?",
tests/integration/test_e2e.py:199:def test_e2e_samsung_like_hand_calculated_indicators(e2e_db) -> None:
tests/integration/test_e2e.py:203:    value_text, status, _ = _indicator(conn, run_id, samsung_id, "return_on_equity")
tests/integration/test_e2e.py:207:    value_text, status, _ = _indicator(conn, run_id, samsung_id, "debt_to_equity_ratio")
tests/integration/test_e2e.py:211:    value_text, status, _ = _indicator(conn, run_id, samsung_id, "current_ratio")
tests/integration/test_e2e.py:215:    # PER is a security-subject valuation indicator: marcap 3180억 / NI 265억 = 12.
tests/integration/test_e2e.py:217:        "SELECT value_text, status FROM l2_indicator_value"
tests/integration/test_e2e.py:219:        " AND indicator_code = 'price_to_earnings_ratio'",
tests/integration/test_e2e.py:230:    value_text, status, reason_code = _indicator(conn, run_id, bank_id, "debt_to_equity_ratio")
tests/integration/test_e2e.py:235:    # The bank still gets applicable indicators computed (ROE: 4.5M / 50M avg).
tests/integration/test_e2e.py:236:    value_text, status, _ = _indicator(conn, run_id, bank_id, "return_on_equity")
tests/integration/test_e2e.py:260:    term_outcomes = {t["indicator"]: t["outcome"] for t in json.loads(details)["terms"]}
tests/integration/test_e2e.py:350:                corp_code=corp_code, bsns_year=SMOKE_YEAR, reprt_code="11011",
src/mystock/reference/sectors.py:7:not_applicable indicators) and the universe layer
src/mystock/reference/canonical_metrics.py:21:    kind: str  # 'account' | 'indicator' | 'both'
src/mystock/reference/canonical_metrics.py:58:def load_registry() -> tuple[RegistryRow, ...]:
src/mystock/reference/canonical_metrics.py:59:    """Return the canonical registry (JSON SSOT)."""
src/mystock/compute/context.py:3:Owned by the indicators layer: the compute engine (todo 13) builds an
src/mystock/compute/context.py:5:(the per-indicator modules under l2a/ — and later l2b/ for second-order —
src/mystock/compute/context.py:31:    """Who an indicator value is about (a corporation, optionally a security)."""
src/mystock/compute/context.py:56:    formula selection is driven by ``value_semantics`` + ``period_end``, so a
src/mystock/compute/context.py:68:    period_end: date
src/mystock/compute/context.py:94:                period_end=fact.period_end,
src/mystock/compute/context.py:116:    """One computed indicator value (or an explicit non-ok status).
src/mystock/compute/context.py:147:def compute_company_indicators(
tests/integration/test_dart_client.py:376:        params={"corp_code": "00126380", "bsns_year": "2025", "reprt_code": "11011"},
tests/integration/test_dart_client.py:400:        params={"corp_code": "00126380", "bsns_year": "2025", "reprt_code": "11011"},
tests/integration/test_dart_client.py:444:def test_raw_store_identity_codec_preserves_exact_bytes(conn, tmp_path: Path) -> None:
tests/integration/test_dart_client.py:458:        codec="identity",
tests/integration/test_dart_client.py:526:    # raw preserved byte-exact under corplist/corpCode_<yyyymmdd>.zip, codec identity
tests/integration/test_dart_client.py:534:    assert row[0] == "identity"
tests/unit/test_formula_catalog.py:3:Every L1b-derived (L2a) indicator lives under
tests/unit/test_formula_catalog.py:190:                period_end=date(2025, 12, 31),
tests/unit/test_formula_catalog.py:200:                period_end=date(2025, 12, 31),
tests/unit/test_formula_catalog.py:210:                period_end=date(2024, 12, 31),
src/mystock/presentation/cli.py:10:    compute [--as-of TS]                full indicator recompute
src/mystock/presentation/cli.py:36:from mystock.compute.engine import latest_compute_run, recompute_indicators
src/mystock/presentation/cli.py:252:            for reprt_code in BOOTSTRAP_REPRT_CODES:
src/mystock/presentation/cli.py:261:                        reprt_code=reprt_code,
src/mystock/presentation/cli.py:265:                    print(f"  ! {corp_code} {year}/{reprt_code}: {exc}", file=sys.stderr)
src/mystock/presentation/cli.py:269:                    f"  {corp_code} {year}/{reprt_code}: {result.outcome}"
src/mystock/presentation/cli.py:372:                        reprt_code=filing.report_code,
src/mystock/presentation/cli.py:398:        run_id = recompute_indicators(rt.conn, snapshot, layer="all")
src/mystock/presentation/cli.py:416:    run_id = recompute_indicators(rt.conn, snapshot, layer=args.layer)
src/mystock/db/storage/schema_versions/0007_price_daily_krx_default.sql:10:-- Any leftover source='fdr' rows and the l2_indicator_value rows that cited
src/mystock/db/storage/schema_versions/0007_price_daily_krx_default.sql:24:    listed_shares_text  TEXT,               -- 상장주식수 (스냅샷분만)
src/mystock/db/storage/schema_versions/0004_krx_source.sql:57:    storage_codec       TEXT NOT NULL CHECK (storage_codec IN ('identity', 'gzip')),
tests/unit/conftest.py:41:    "l2_indicator_value",
tests/unit/conftest.py:74:        " corporation_id, stock_code, security_name, market, listed_shares_text, created_at"
tests/unit/conftest.py:94:        " marcap_text listed_shares_text source"
src/mystock/compute/engine.py:11:     compute_company_indicators (pure) evaluates the full catalog.
src/mystock/compute/engine.py:13:     l2_indicator_value row - partial publication is impossible by construction.
src/mystock/compute/engine.py:17:the error) and publishes ZERO l2_indicator_value rows. A missing value is a
src/mystock/compute/engine.py:21:path for indicator values, and the engine never reads "latest values" from
src/mystock/compute/engine.py:57:    compute_company_indicators,
src/mystock/compute/engine.py:70:# - "l2a": first-order indicators from L1b (statements + market observations)
src/mystock/compute/engine.py:71:# - "l2b": second-order / non-L1b indicators (empty in v1)
src/mystock/compute/engine.py:147:    "INSERT INTO l2_indicator_value (compute_run_id, subject_kind, subject_id,"
src/mystock/compute/engine.py:148:    " indicator_code, basis, value_text, status, reason_code, input_refs_json,"
src/mystock/compute/engine.py:206:        for result in compute_company_indicators(context, fundamental_defs):
src/mystock/compute/engine.py:218:            for result in compute_company_indicators(security_context, valuation_defs):
src/mystock/compute/engine.py:228:def recompute_indicators(
src/mystock/compute/engine.py:241:    indicators derived from L1b facts — corporation fundamentals AND
src/mystock/compute/engine.py:243:    indicators; empty in v1), or "all" (both). The requested layer is recorded
src/mystock/compute/engine.py:247:    transaction, zero l2_indicator_value rows) and the exception is swallowed
src/mystock/compute/engine.py:303:                            "error": "zero_ok_values: every computed indicator "
src/mystock/compute/engine.py:306:                            "indicator_statuses": status_counts,
tests/unit/test_formula_piotroski.py:9:from mystock.compute.context import MetricObservation, compute_company_indicators
tests/unit/test_formula_piotroski.py:229:def test_compute_company_indicators_runs_whole_catalog_b() -> None:
tests/unit/test_formula_piotroski.py:238:    results = compute_company_indicators(context, CATALOG_B)
tests/unit/test_package_layout.py:35:        "mystock.indicators",
tests/unit/test_package_layout.py:36:        "mystock.storage.naming_registry",
tests/unit/test_account_mapping.py:24:    period_end: date = date(2023, 12, 31),
tests/unit/test_account_mapping.py:40:        period_end=period_end,
tests/unit/test_account_mapping.py:143:        period_end=date(2022, 12, 31),
src/mystock/db/storage/schema_versions/0002_layer_prefixes.sql:6:--   l2_*   derived layer (compute_run, indicator_value, screen_run, screen_result)
src/mystock/db/storage/schema_versions/0002_layer_prefixes.sql:31:ALTER TABLE indicator_value RENAME TO l2_indicator_value;
src/mystock/db/storage/schema_versions/0002_layer_prefixes.sql:53:DROP INDEX ux_indicator_value_corporation;
src/mystock/db/storage/schema_versions/0002_layer_prefixes.sql:54:CREATE UNIQUE INDEX ux_l2_indicator_value_corporation
src/mystock/db/storage/schema_versions/0002_layer_prefixes.sql:55:    ON l2_indicator_value (compute_run_id, subject_id, indicator_code, basis)
src/mystock/db/storage/schema_versions/0002_layer_prefixes.sql:58:DROP INDEX ux_indicator_value_security;
src/mystock/db/storage/schema_versions/0002_layer_prefixes.sql:59:CREATE UNIQUE INDEX ux_l2_indicator_value_security
src/mystock/db/storage/schema_versions/0002_layer_prefixes.sql:60:    ON l2_indicator_value (compute_run_id, subject_id, indicator_code, basis)
tests/unit/test_screening.py:4:l2_compute_run + l2_indicator_value rows written by hand (no ingestion round-trip).
tests/unit/test_screening.py:8:- filter pass/fail against fixture indicators
tests/unit/test_screening.py:71:        " listed_shares_text, source, first_ingested_at)"
tests/unit/test_screening.py:90:def _add_indicator(
tests/unit/test_screening.py:100:        "INSERT INTO l2_indicator_value (compute_run_id, subject_kind, subject_id,"
tests/unit/test_screening.py:101:        " indicator_code, basis, value_text, status, reason_code, input_refs_json,"
tests/unit/test_screening.py:110:    """values: indicator_code -> (value_text, status)."""
tests/unit/test_screening.py:112:        _add_indicator(
tests/unit/test_screening.py:190:        if d["indicator"] == "debt_to_equity_ratio"
tests/unit/test_screening.py:324:    outcomes = {d["indicator"]: d["outcome"] for d in results[corp_id][3]["filters"]}
tests/unit/test_screening.py:360:    assert [t["indicator"] for t in details["terms"]] == [
tests/unit/test_screening.py:371:    assert [f["indicator"] for f in details["filters"]] == [
tests/unit/test_database.py:46:        " amount_text, marcap_text, listed_shares_text, source, first_ingested_at"
tests/unit/test_database.py:58:        " listed_shares_text, source, first_ingested_at FROM l1b_price_daily"
src/mystock/db/storage/schema_versions/0003_price_daily.sql:16:--   marcap / listed_shares      : backfilled from l1b_market_observation
src/mystock/db/storage/schema_versions/0003_price_daily.sql:31:    listed_shares_text  TEXT,               -- 상장주식수 (스냅샷분만)
tests/unit/test_krx_normalize.py:42:        "listed_shares_text": "5846278608",
tests/unit/test_krx_normalize.py:56:        " volume_text, amount_text, marcap_text, listed_shares_text, source,"
tests/unit/test_krx_normalize.py:70:    assert row["listed_shares_text"] == "5846278608"
tests/unit/test_domain.py:54:        period_end=date(2023, 12, 31),
tests/unit/test_domain.py:85:        listed_shares=Decimal("5969782550"),
tests/unit/test_domain.py:97:        listed_shares=None,
tests/unit/test_domain.py:100:    assert ohlcv_only.listed_shares is None
tests/unit/formula_fixtures.py:52:    period_end: date,
tests/unit/formula_fixtures.py:64:        period_end=period_end,
tests/unit/formula_fixtures.py:73:    period_end: date,
tests/unit/formula_fixtures.py:85:        period_end=period_end,
tests/unit/formula_fixtures.py:97:        listed_shares=None,
tests/unit/test_canonical_metrics.py:1:"""Canonical metrics registry tests (canonical_metrics.json SSOT).
tests/unit/test_canonical_metrics.py:13:    load_registry,
tests/unit/test_canonical_metrics.py:20:    rows = load_registry()
tests/unit/test_canonical_metrics.py:24:    assert kinds == {"account", "indicator", "both"}
tests/unit/test_canonical_metrics.py:27:def test_registry_version_constant() -> None:
tests/unit/test_canonical_metrics.py:47:def test_registry_layer_marks_l2a() -> None:

hook: PostToolUse
hook: PostToolUse Completed
hook: PreToolUse
hook: PreToolUse
hook: PreToolUse
hook: PreToolUse
hook: PreToolUse Completed
hook: PreToolUse Completed
hook: PreToolUse Completed
hook: PreToolUse Completed
exec
/bin/zsh -lc "sed -n '1,260p' docs/architecture.md; sed -n '1,240p' new/IMPLEMENTATION-PLAN.md" in /Users/planee/Automation/mystock
 succeeded in 0ms:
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
# L1b 구현 계획서

작성: 2026-08-01. 설계 근거와 결정 이유는 `PLAN-L1B.md`에, 여기는 **무엇을 어떻게 만드는가**만 적는다.

구현자는 이 문서만 보고 작업할 수 있어야 한다. 계획과 실제 데이터가 어긋나면 **추정하지 말고 멈추고 보고**할 것.

## 원칙

1. **L1a는 절대 수정하지 않는다.** 읽기만 한다.
2. **멱등**: 몇 번 돌려도 결과가 같다. L1b는 통째로 지우고 재생성 가능해야 한다.
3. **API 호출 없음.** L1a DB만 읽는다.
4. **마이그레이션 없음.** 스키마가 바뀌면 재생성한다.
5. 추정 금지. 원본에 없는 값을 만들어내지 않는다.

## 파일 구조

```
new/mystock/db/storage/layer1b.sql        스키마 (전체)
new/mystock/reference/account_map.json    계정 정규화 사전
new/mystock/db/derive/
    __init__.py
    period.py          기간 계산 (순수함수, 의존성 없음)
    corporation.py     l1b_dart_corp
    price.py           l1b_krx_price_daily
    filing.py          l1b_dart_filing
    accounts.py        l1b_dart_fs_bs / _is / _cf
new/tests/test_l1b_*.py
```

- `config.py`에 `layer1b_db` 추가 → `data/db/layer1b.db`
- `connection.py`에 `open_layer1b()` — 기존 `open_layer1a()` 패턴 그대로
- `cli.py`에 `mystock-l1 l1b build [--only corp,price,filing,accounts]`

## ★ 기간 계산 규칙 (실증 완료)

**가장 중요한 부분이고, 이미 실제 데이터로 검증했다.**

### 핵심 발견

`thstrm_nm`은 `"제 57 기"`처럼 **기수만 있고 날짜가 없다.** 기간은 반드시 계산해야 한다.

신영증권(3월 결산) 실측:

| bsns_year | reprt_code | thstrm_nm |
|---|---|---|
| 2023 | 11012 (반기) | 제 70 기 반기말 |
| 2023 | 11014 (3분기) | 제 70 기 3분기말 |
| **2024** | 11011 (사업) | **제 70 기** |
| 2024 | 11013 (1분기) | 제 71 기 1분기말 |
| **2025** | 11011 (사업) | **제 71 기** |

제70기 = 2023-04-01 ~ 2024-03-31이다. 그런데 같은 제70기인데 반기는 `bsns_year=2023`, 사업보고서는 `bsns_year=2024`다.

**결론: `bsns_year`는 회계연도 라벨이 아니라, 그 보고서 기간말(period_end)이 속한 달력연도다.**

즉 **연도는 `bsns_year`에서 그대로 가져오고, 월만 계산하면 된다.**

### 공식

`fiscal_month`는 결산월(`dart_company.acc_mt`, 1~12).

```
period_end_month = ((fiscal_month - 1 + offset) % 12) + 1

offset:  11011(사업) = 0     11013(1분기) = 3
         11012(반기) = 6     11014(3분기) = 9

period_end_year  = bsns_year          (그대로)
period_end_day   = 그 달의 말일
```

검증 (둘 다 실측과 일치):

| 결산월 | 보고서 | 계산 결과 |
|---|---|---|
| 12 (삼성전자) | 11011 / 11013 / 11012 / 11014 | 12월 / 3월 / 6월 / 9월 말 |
| 3 (신영증권) | 11011 / 11013 / 11012 / 11014 | 3월 / 6월 / 9월 / 12월 말 |

### `period_months` (표별로 다름 — 이게 핵심 함정)

| 표 | 11013(1분기) | 11012(반기) | 11014(3분기) | 11011(사업) |
|---|---|---|---|---|
| **BS** | NULL (시점) | NULL | NULL | NULL |
| **IS** | 3 | **3** | 3 | 12 |
| **CF** | 3 | **6** | **9** | 12 |

- **IS는 항상 해당 3개월**(사업보고서만 12). 반기보고서의 `thstrm`도 6개월이 아니라 2분기 3개월이다.
- **CF는 연초부터 누적**이라 3/6/9/12로 늘어난다.

삼성전자 2025 실측으로 확인: IS `79.1 + 74.6 + 86.1 = 239.8`(3분기 누적과 일치) / CF `16.6 → 33.9 → 56.5 → 85.3`(단조증가).

`period_start` = `period_end`에서 `period_months`만큼 거슬러 올라간 달의 1일. BS는 NULL.

### `period.py` 계약

```python
def period_end(bsns_year: str, reprt_code: str, fiscal_month: int) -> date
def period_months(sj_div: str, reprt_code: str) -> int | None   # BS는 None
def period_start(end: date, months: int | None) -> date | None
```

순수함수. DB·시계·네트워크 의존 없음. **12개 결산월 × 4개 보고서코드 = 48조합 전부 테스트할 것.**

알 수 없으면 추정하지 말고 예외를 던진다.

## 테이블

### 공통 규칙

- 전부 `STRICT`
- 금액은 `INTEGER`(원 단위 절대값). `fnlttSinglAcntAll`은 절대 원 단위로 오므로 스케일 환산은 **하지 않는다**
- **`currency` 컬럼을 모든 금액 테이블에 둔다** — KRW 외 USD/CNY/JPY/GBP 재무제표가 26개사 존재. **L1b에서는 환산하지 않고 원 통화 그대로 보존**한다. 나중에 L1a에 환율이 추가되면 그때 환산 계층을 얹는다. 통화가 섞였다고 행을 버리지 말 것
- 빈 문자열은 `NULL`로. `0`과 구분한다
- `layer1a.sql`의 주석 스타일(왜 이렇게 했는지)을 따른다

### `l1b_dart_corp`

출처: `dart_corp` + `dart_company` + `krx_daily_quote`

| 컬럼 | 타입 | 파생 |
|---|---|---|
| `corp_code` | TEXT PK | `dart_corp.corp_code` |
| `stock_code` | TEXT NOT NULL UNIQUE | `trim(dart_corp.stock_code)` |
| `corp_name` | TEXT NOT NULL | |
| `corp_cls` | TEXT | Y/K/N/E |
| `fiscal_month` | INTEGER NOT NULL | `dart_company.acc_mt` → 정수 |
| `induty_code` | TEXT | `dart_company.induty_code` (앞자리 0 유실 금지) |

**주의**
- `dart_company`는 fetch마다 쌓이는 이력 테이블이다. `corp_code`당 **`fetch_id`가 최대인 한 행**에서 `acc_mt`와 `induty_code`를 **함께** 가져올 것. 두 값이 서로 다른 fetch에서 오면 안 된다.
- 상장 보통주만: `trim(stock_code) <> ''` **그리고** `krx_daily_quote`에 그 종목코드가 존재. 우선주는 이 조인에서 자동으로 빠진다(미매칭 113종목이 전수 우선주임을 확인). **종목명 파싱 휴리스틱을 만들지 말 것.**

### `l1b_krx_price_daily`

출처: `krx_daily_quote` (⨝ `l1b_dart_corp`로 우선주 제외)

| 컬럼 | 타입 | 파생 |
|---|---|---|
| `stock_code` | TEXT | `isu_cd` |
| `trade_date` | TEXT | `bas_dd` YYYYMMDD → `YYYY-MM-DD` |
| `open`,`high`,`low`,`close` | INTEGER | `tdd_opnprc/hgprc/lwprc/clsprc` |
| `volume` | INTEGER | `acc_trdvol` |
| `trade_value` | INTEGER | `acc_trdval` |
| `listed_shares` | INTEGER | `list_shrs` |
| `market` | TEXT | `mkt_nm` (KOSPI/KOSDAQ) |
| `sect_tp` | TEXT | `sect_tp_nm` (관리종목·투자주의환기 — 필터용, 유지) |
| `issue_name` | TEXT | `isu_nm` |

PK `(stock_code, trade_date)`

**제외할 컬럼과 이유**
- `mktcap` — `close × listed_shares`와 2,763/2,763 완전 일치. `listed_shares`가 전 행(6,267,888) 채워져 있어 언제든 복원 가능
- `cmpprevdd_prc`, `fluc_rt` — 전일 종가에서 계산 가능

**주의**: 액면분할 시 주가가 조정되지 않은 원본이다(삼성전자 2018-05-03 `2,650,000` → 05-04 `51,900`, 50:1). 조정주가는 L1a에 데이터가 없어 L1b 범위 밖이다. 이 사실을 스키마 주석에 남길 것.

### `l1b_dart_filing`

출처: `dart_filing` (정기공시만)

| 컬럼 | 타입 | 파생 |
|---|---|---|
| `rcept_no` | TEXT PK | |
| `corp_code` | TEXT | |
| `bsns_year` | TEXT | `report_nm`에서 분류 |
| `reprt_code` | TEXT | 11011/11012/11013/11014 |
| `rcept_date` | TEXT | `rcept_dt` → `YYYY-MM-DD` |
| `is_correction` | INTEGER | 0/1 |
| `correction_kind` | TEXT | 기재정정/첨부정정/첨부추가/정정명령부과 |

`report_nm` 분류는 기존 `client.py`의 `normalize_report_name` / `classify_periodic_report`를 **재사용**한다. 새로 만들지 말 것.

### `l1b_dart_fs_bs` / `_is` / `_cf`

wide 구조. 주요 계정이 컬럼.

**공통 키 컬럼**

| 컬럼 | 설명 |
|---|---|
| `corp_code` | |
| `bsns_year`, `reprt_code` | 원본 라벨 보존 |
| `fs_div` | CFS \| OFS — **보고서 단위로 하나만 선택** |
| `period_end` | 계산값 (위 공식) |
| `period_start` | BS는 NULL |
| `period_months` | BS는 NULL. **필수 개념 — 표마다 의미가 달라서 이걸로 봉인** |
| `currency` | 원 통화 그대로. 환산 안 함 |
| `source_rcept_no` | 출처 접수번호 |
| `available_at` | **공시일** = `l1b_dart_filing.rcept_date`. 없으면 NULL |
| `has_later_correction` | 이 조합에 더 나중 정정공시가 있으면 1 |

PK: `(corp_code, bsns_year, reprt_code)`

**`available_at`이 왜 필요한가**: `period_end`만 있으면 "시장이 언제 이 숫자를 알 수 있었나"를 모른다. 2024년 실적을 결산일 직후부터 쓰면 미래정보 누출이다. 원본(`rcept_dt`)에 있는 사실이므로 지금 넣어둔다.

**`fs_div` 선택 규칙**: CFS 우선, 없으면 OFS. **계정별로 섞지 말고 보고서 전체 단위로 하나를 고른다.** 근거: 둘 다 있는 조합에서 주요계정 8,771건 중 **7,833건(89%)이 금액 상이**. 계정별 폴백은 한 행 안에 연결/별도를 섞는다.

**금액 컬럼** — `account_map.json`으로 매핑. 커버리지는 2025 사업보고서 2,837개사 기준:

- **BS**: `total_assets` 2,677 / `total_liabilities` 2,677 / `total_equity` 2,677 / `current_assets` / `current_liabilities` / `non_current_assets` / `non_current_liabilities` / `inventories` 2,234 / `trade_receivables`
- **IS**: `profit_before_tax` 2,673 / `net_income` 2,661 / `income_tax_expense` 2,607 / `operating_profit` 2,589 / `comprehensive_income` 2,580 / `revenue` 2,557 / `finance_income` 2,549 / `finance_costs` 2,507 / `eps_basic` 2,438 / `eps_diluted` / `cost_of_sales` 2,315 / `gross_profit` 2,301 / `sga`
- **CF**: `cfo` 2,670 / `cfi` 2,668 / `cff` 2,668 / `cash_begin` 2,662 / `cash_end` 2,581 / `capex` 2,312

**주의**
- **IS와 CIS를 한 테이블(`_is`)로 합친다.** 매출액이 CIS에 2,380개사, IS에 177개사로 갈려 있어 나누면 매번 UNION해야 한다. 원본 `sj_div`는 컬럼으로 보존.
- **SCE는 넣지 않는다.**
- **EPS는 원/주라 소수점이 있다.** 다른 컬럼과 타입이 다르니 별도 처리(TEXT 또는 REAL). 기본/희석을 분리한다.
- `inventories`가 NULL인 건 정상이다 — 금융회사 등 443개사(16.5%)는 재고자산이 없다. **"미보고"와 "해당없음"을 구분**할 수 있게 최소한 문서화할 것.
- 한 컬럼에 여러 `account_id`가 매칭되면 `account_map.json`의 배열 순서를 우선순위로 삼는다. 충돌 시 조용히 덮어쓰지 말 것.

## `account_map.json`

`new/mystock/reference/account_map.json`

```json
{
  "version": "1",
  "columns": {
    "total_assets": {
      "statement": "BS",
      "name_ko": "자산총계",
      "account_ids": ["ifrs-full_Assets"]
    },
    "operating_profit": {
      "statement": "IS",
      "name_ko": "영업이익",
      "account_ids": ["dart_OperatingIncomeLoss"]
    }
  }
}
```

- 구 패키지 `src/mystock/reference/canonical_metrics.json`에 계정 19종 어휘가 있다. **출발점으로 재활용**하되, 기존 `aka` 필드는 영문명과 계정코드를 쉼표로 뒤섞은 문자열(`"Assets, ifrs-full_Assets, dart_TotalAssets"`)이라 기계가 못 읽는다. 배열로 정제할 것.
- **`account_nm`은 매핑에 쓰지 않는다.** 같은 `ifrs-full_ProfitLoss`가 45가지 이름으로 나온다. `account_id`만 쓴다.
- `account_id` 센티넬(`-표준계정코드 미사용-`)은 NULL로 정규화하고 매핑 대상에서 제외.
- 이 파일의 **버전과 해시를 L1b DB 메타 테이블에 기록**한다. 매핑이 바뀌면 L2가 조용히 깨지므로.

## 구현 순서

각 단계마다 검증까지 끝내고 다음으로 간다.

hook: PostToolUse
exec
/bin/zsh -lc "sed -n '1,360p' src/mystock/compute/context.py; sed -n '1,380p' src/mystock/compute/engine.py; sed -n '1,220p' src/mystock/reference/canonical_metrics.py" in /Users/planee/Automation/mystock
 succeeded in 0ms:
"""Indicator-side contract types (design-advisory section 6).

Owned by the indicators layer: the compute engine (todo 13) builds an
IndicatorContext from snapshot-selected Layer 1 facts, formula definitions
(the per-indicator modules under l2a/ — and later l2b/ for second-order —
assembled in catalog.py)
consume it as pure functions, and the
Layer 2 writer persists IndicatorResult rows. No DB, network, or clock
access anywhere in this module.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Protocol

from mystock.compute.account_mapping import AccountResolution, CanonicalMetric
from mystock.domain.facts import MarketPoint
from mystock.domain.identifiers import (
    CorporationId,
    IndicatorStatus,
    SecurityId,
    StatementScope,
    ValueSemantics,
)


@dataclass(frozen=True)
class Subject:
    """Who an indicator value is about (a corporation, optionally a security)."""

    corporation_id: CorporationId
    security_id: SecurityId | None = None


@dataclass(frozen=True)
class SnapshotSpec:
    """Point-in-time selection policy the engine applies to build a context.

    Formulas never read this directly for values; it is carried so results can
    be traced back to the exact snapshot policy that produced the inputs.
    """

    available_as_of: datetime
    ingested_through: datetime
    scope_order: tuple[StatementScope, ...] = ("CFS", "OFS")
    restatement_policy: Literal["latest_available"] = "latest_available"


@dataclass(frozen=True)
class MetricObservation:
    """One canonical metric value resolved from Layer 1 facts.

    ``period_role`` (current/comparative column label) is provenance only:
    formula selection is driven by ``value_semantics`` + ``period_end``, so a
    mislabeled role can never silently promote a comparative row. The compute
    engine is expected to snapshot-select one filing per period upstream; two
    observations claiming different values for the same metric and period end
    are malformed input, not a choice to be made here.
    """

    metric: CanonicalMetric
    value: Decimal
    value_semantics: ValueSemantics
    period_role: str
    period_start: date | None
    period_end: date
    currency: str
    receipt_no: str  # filing rcept_no: revision token + provenance


def metric_observations(
    resolutions: Iterable[AccountResolution],
) -> tuple[MetricObservation, ...]:
    """Project AccountResolver output into MetricObservations.

    Unresolved facts are skipped here; the resolver already reported each one
    with an explicit reason_code. Pure - usable by the engine and tests.
    """

    observations: list[MetricObservation] = []
    for resolution in resolutions:
        if resolution.status != "resolved" or resolution.metric is None:
            continue
        fact = resolution.fact
        observations.append(
            MetricObservation(
                metric=resolution.metric,
                value=fact.amount,
                value_semantics=fact.value_semantics,
                period_role=fact.period_role,
                period_start=fact.period_start,
                period_end=fact.period_end,
                currency=fact.currency,
                receipt_no=fact.receipt_no,
            )
        )
    return tuple(observations)


@dataclass(frozen=True)
class IndicatorContext:
    """Everything a pure formula is allowed to see for one company."""

    subject: Subject
    industry_code: str | None  # KSIC; divisions 64-66 classify as financial
    fiscal_month: int | None
    snapshot: SnapshotSpec
    metrics: tuple[MetricObservation, ...]
    market: tuple[MarketPoint, ...] = ()


@dataclass(frozen=True)
class IndicatorResult:
    """One computed indicator value (or an explicit non-ok status).

    ``value`` is set iff status == "ok"; missing data is never coerced to
    zero. ``evidence_ids`` are the receipt numbers of the input facts (Layer 1
    provenance; the engine can join them to l1b_account_value ids at write time).
    """

    subject: Subject
    code: str
    formula_version: str
    effective_date: date
    basis: str  # catalog A is always "annual"
    value: Decimal | None
    unit: str
    status: IndicatorStatus
    reason_code: str | None
    evidence_ids: tuple[str, ...]


class IndicatorDefinition(Protocol):
    """Contract every formula implements (design-advisory section 6)."""

    @property
    def code(self) -> str: ...

    @property
    def version(self) -> str: ...

    def compute(self, context: IndicatorContext) -> IndicatorResult: ...


def compute_company_indicators(
    context: IndicatorContext,
    definitions: Iterable[IndicatorDefinition],
) -> tuple[IndicatorResult, ...]:
    """Pure: apply every definition to one company's context, in order.

    Unexpected exceptions propagate: only recognized absence or
    inapplicability may become a non-ok IndicatorResult (the engine treats an
    exception as a failed run, never as a missing value).
    """

    return tuple(definition.compute(context) for definition in definitions)
"""Compute engine (plan todo 13): snapshot selection + atomic l2_compute_run publish.

Pipeline per run:
  1. Layer1Reader selects L1 facts under the SnapshotSpec: only filings with
     accepted_at <= available_as_of (look-ahead prevention) AND ingested
     (created_at) <= ingested_through, latest filing per
     (corporation, business_year, report_code) honoring scope_order
     (restatement_policy="latest_available": an amendment accepted before
     as_of replaces the original; one accepted after as_of never leaks in).
  2. AccountResolver (pure, versioned) resolves canonical metrics;
     compute_company_indicators (pure) evaluates the full catalog.
  3. ONE transaction publishes l2_compute_run(status="complete") + every
     l2_indicator_value row - partial publication is impossible by construction.

Failure doctrine: an unexpected exception anywhere in selection/compute marks
the WHOLE run failed (one l2_compute_run row, status="failed", detail_json with
the error) and publishes ZERO l2_indicator_value rows. A missing value is a
status, never an exception and never a zero.

Scope constraints (plan): old runs are never UPDATEd, there is no manual-edit
path for indicator values, and the engine never reads "latest values" from
previous runs - every run is a full deterministic recompute from L1.

Subject kinds (DDL partial unique indexes + CHECK constraints):
  - fundamentals -> subject_kind="corporation", subject_id=corporation.id
  - valuation (price_to_earnings_ratio/price_to_book_ratio/
    price_to_sales_ratio/price_to_cash_flow_ratio, the only market-data
    consumers) ->
    subject_kind="security", subject_id=security.id, one set per linked
    security. A corporation with no linked security gets fundamentals only;
    a corporation with no profile computes with industry_code=None
    (non-financial) - malformed/missing reference data never crashes a run.
"""

import hashlib
import json
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Final, Literal

from mystock.compute.account_mapping import ACCOUNT_MAP_VERSION, AccountResolver
from mystock.compute.catalog import (
    ALL_DEFINITIONS,
    FORMULA_SET_VERSION,
    L2A_CODES,
    L2B_CODES,
    VALUATION_CODES,
)
from mystock.compute.context import (
    IndicatorContext,
    IndicatorDefinition,
    IndicatorResult,
    SnapshotSpec,
    Subject,
    compute_company_indicators,
    metric_observations,
)
from mystock.compute.reader import Layer1Reader
from mystock.compute.timestamps import iso
from mystock.domain.facts import FinancialFact
from mystock.domain.identifiers import (
    ComputeRunId,
    CorporationId,
    SecurityId,
)

# L2a/L2b split by input source:
# - "l2a": first-order indicators from L1b (statements + market observations)
# - "l2b": second-order / non-L1b indicators (empty in v1)
# - "all": both layers (same as l2a while L2b is empty)
LayerSelection = Literal["all", "l2a", "l2b"]

assert VALUATION_CODES <= L2A_CODES  # price_to_* are L1b-derived → L2a
assert not (L2A_CODES & L2B_CODES)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _input_fingerprint(
    snapshot: SnapshotSpec,
    facts: dict[CorporationId, tuple[FinancialFact, ...]],
    value_ids: dict[tuple[int, str], tuple[int, ...]],
    market_ids: dict[SecurityId, dict[date, tuple[int, ...]]],
) -> str:
    """sha256 over the exact selected L1 inputs + policy + versions.

    Identical selections produce identical fingerprints; a rerun over the same
    L1 state is detectable, and any new amendment/market row that enters the
    selection changes it. Non-selected rows never influence the hash.
    """
    payload = {
        "available_as_of": iso(snapshot.available_as_of),
        "ingested_through": iso(snapshot.ingested_through),
        "scope_order": list(snapshot.scope_order),
        "restatement_policy": snapshot.restatement_policy,
        "formula_set_version": FORMULA_SET_VERSION,
        "account_map_version": ACCOUNT_MAP_VERSION,
        "account_value_ids": sorted(v for ids in value_ids.values() for v in ids),
        "price_daily_rowids": sorted(
            v for dates in market_ids.values() for ids in dates.values() for v in ids
        ),
        "subjects": sorted(int(corp) for corp in facts),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _selection_policy_json(snapshot: SnapshotSpec, layer: LayerSelection) -> str:
    return json.dumps(
        {
            "available_as_of": iso(snapshot.available_as_of),
            "ingested_through": iso(snapshot.ingested_through),
            "scope_order": list(snapshot.scope_order),
            "restatement_policy": snapshot.restatement_policy,
            "layer": layer,
        },
        sort_keys=True,
    )


def _value_row(
    run_id: int,
    result: IndicatorResult,
    subject_kind: str,
    subject_id: int,
    input_refs: dict[str, list[int]],
    created_at: str,
) -> tuple[object, ...]:
    return (
        run_id,
        subject_kind,
        subject_id,
        result.code,
        result.basis,
        str(result.value) if result.status == "ok" and result.value is not None else None,
        result.status,
        result.reason_code,
        json.dumps(input_refs, sort_keys=True),
        created_at,
    )


_VALUE_INSERT: Final = (
    "INSERT INTO l2_indicator_value (compute_run_id, subject_kind, subject_id,"
    " indicator_code, basis, value_text, status, reason_code, input_refs_json,"
    " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)

_RUN_INSERT: Final = (
    "INSERT INTO l2_compute_run (available_as_of, ingested_through,"
    " formula_set_version, account_map_version, selection_policy_json,"
    " input_fingerprint, status, detail_json, started_at, finished_at)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def _compute_all(
    reader: Layer1Reader,
    resolver: AccountResolver,
    definitions: tuple[IndicatorDefinition, ...],
    snapshot: SnapshotSpec,
) -> tuple[list[tuple[str, int, IndicatorResult, dict[str, list[int]]]], str]:
    """Pure-of-writes phase: select, resolve, compute. Returns rows + fingerprint."""
    profiles = reader.load_profile()
    securities = reader.load_securities()
    facts_by_corp, value_ids = reader.load_financial_facts(snapshot)
    market_by_security, market_ids = reader.load_market_points(snapshot)

    fundamental_defs = tuple(d for d in definitions if d.code not in VALUATION_CODES)
    valuation_defs = tuple(d for d in definitions if d.code in VALUATION_CODES)

    rows: list[tuple[str, int, IndicatorResult, dict[str, list[int]]]] = []
    for corp_id in sorted(facts_by_corp):
        facts = facts_by_corp[corp_id]
        observations = metric_observations(resolver.resolve(facts))
        profile = profiles.get(corp_id)
        subject = Subject(corporation_id=corp_id)

        def refs(
            result: IndicatorResult,
            market: list[int] | None = None,
            corp: CorporationId = corp_id,
        ) -> dict[str, list[int]]:
            account_refs = sorted(
                {
                    value_id
                    for receipt in result.evidence_ids
                    for value_id in value_ids.get((corp, receipt), ())
                }
            )
            return {
                "account_value_ids": account_refs,
                "price_daily_rowids": market or [],
            }

        context = IndicatorContext(
            subject=subject,
            industry_code=profile.industry_code if profile else None,
            fiscal_month=profile.fiscal_month if profile else None,
            snapshot=snapshot,
            metrics=observations,
        )
        for result in compute_company_indicators(context, fundamental_defs):
            rows.append(("corporation", int(corp_id), result, refs(result)))

        for security_id in securities.get(corp_id, ()):
            security_context = IndicatorContext(
                subject=Subject(corporation_id=corp_id, security_id=security_id),
                industry_code=profile.industry_code if profile else None,
                fiscal_month=profile.fiscal_month if profile else None,
                snapshot=snapshot,
                metrics=observations,
                market=market_by_security.get(security_id, ()),
            )
            for result in compute_company_indicators(security_context, valuation_defs):
                market_refs = sorted(
                    market_ids.get(security_id, {}).get(result.effective_date, ())
                )
                rows.append(("security", int(security_id), result, refs(result, market_refs)))

    fingerprint = _input_fingerprint(snapshot, facts_by_corp, value_ids, market_ids)
    return rows, fingerprint


def recompute_indicators(
    conn: sqlite3.Connection,
    snapshot: SnapshotSpec,
    *,
    reader: Layer1Reader | None = None,
    resolver: AccountResolver | None = None,
    definitions: Iterable[IndicatorDefinition] | None = None,
    layer: LayerSelection = "all",
    now: Callable[[], datetime] = _utc_now,
) -> ComputeRunId:
    """Run one full recompute and publish it atomically. Returns the run id.

    ``layer`` selects which definition layer is published: "l2a" (first-order
    indicators derived from L1b facts — corporation fundamentals AND
    security-subject valuation ratios), "l2b" (second-order / non-L1b
    indicators; empty in v1), or "all" (both). The requested layer is recorded
    in l2_compute_run.selection_policy_json.

    On ANY unexpected exception the run is recorded as failed (separate
    transaction, zero l2_indicator_value rows) and the exception is swallowed
    into detail_json - callers distinguish outcomes via l2_compute_run.status.
    """
    reader = reader if reader is not None else Layer1Reader(conn)
    resolver = resolver if resolver is not None else AccountResolver()
    catalog = tuple(definitions) if definitions is not None else ALL_DEFINITIONS
    if layer != "all":
        wanted: frozenset[str] = L2A_CODES if layer == "l2a" else L2B_CODES
        catalog = tuple(d for d in catalog if d.code in wanted)
    started_at = iso(now())

    try:
        rows, fingerprint = _compute_all(reader, resolver, catalog, snapshot)
    except Exception as exc:  # noqa: BLE001 - run-level failure is the contract
        with conn:
            cursor = conn.execute(
                _RUN_INSERT,
                (
                    iso(snapshot.available_as_of),
                    iso(snapshot.ingested_through),
                    FORMULA_SET_VERSION,
                    ACCOUNT_MAP_VERSION,
                    _selection_policy_json(snapshot, layer),
                    "0" * 64,  # no trustworthy fingerprint for a failed run
                    "failed",
                    json.dumps({"error": f"{type(exc).__name__}: {exc}"}),
                    started_at,
                    iso(now()),
                ),
            )
        return ComputeRunId(cursor.lastrowid)

    created_at = iso(now())
    ok_count = sum(1 for _, _, result, _ in rows if result.status == "ok")
    if rows and ok_count == 0:
        # Loud failure, not a silent no-op: subjects were selected and every
        # definition ran, yet nothing produced a usable value - something
        # upstream (ingestion provenance, account map, selection) is broken.
        # A run with NO selected subjects at all stays 'complete' (empty
        # universe is a legitimate empty result, not wrong output).
        status_counts: dict[str, int] = {}
        for _, _, result, _ in rows:
            status_counts[result.status] = status_counts.get(result.status, 0) + 1
        with conn:
            cursor = conn.execute(
                _RUN_INSERT,
                (
                    iso(snapshot.available_as_of),
                    iso(snapshot.ingested_through),
                    FORMULA_SET_VERSION,
                    ACCOUNT_MAP_VERSION,
                    _selection_policy_json(snapshot, layer),
                    fingerprint,
                    "failed",
                    json.dumps(
                        {
                            "error": "zero_ok_values: every computed indicator "
                            "returned a non-ok status; refusing to publish an "
                            "all-empty run as complete",
                            "indicator_statuses": status_counts,
                        },
                        sort_keys=True,
                    ),
                    started_at,
                    created_at,
                ),
            )
        return ComputeRunId(cursor.lastrowid)

    with conn:  # single transaction: the run and all its values commit together
        cursor = conn.execute(
            _RUN_INSERT,
            (
                iso(snapshot.available_as_of),
                iso(snapshot.ingested_through),
                FORMULA_SET_VERSION,
                ACCOUNT_MAP_VERSION,
                _selection_policy_json(snapshot, layer),
                fingerprint,
                "complete",
                None,
                started_at,
                created_at,
            ),
        )
        run_id = int(cursor.lastrowid)
        conn.executemany(
            _VALUE_INSERT,
            [
                _value_row(run_id, result, kind, subject_id, refs, created_at)
                for kind, subject_id, result, refs in rows
            ],
        )
    return ComputeRunId(run_id)


# ------------------------------------------------- CLI read helpers (todo 16)


@dataclass(frozen=True)
class ComputeRunInfo:
    """One l2_compute_run row as the CLI displays it."""

    id: int
    available_as_of: str
    status: str
    input_fingerprint: str
    started_at: str
    finished_at: str
    detail_json: str | None


def latest_compute_run(
    conn: sqlite3.Connection, run_id: int | None = None
) -> ComputeRunInfo | None:
    """The requested run, else the most recent l2_compute_run; None if none exist."""
    if run_id is not None:
        row = conn.execute(
            "SELECT id, available_as_of, status, input_fingerprint, started_at,"
            " finished_at, detail_json FROM l2_compute_run WHERE id = ?",
            (run_id,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT id, available_as_of, status, input_fingerprint, started_at,"
            " finished_at, detail_json FROM l2_compute_run ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if row is None:
        return None
    return ComputeRunInfo(
        id=row[0],
        available_as_of=row[1],
        status=row[2],
        input_fingerprint=row[3],
"""Canonical metric names: JSON is the single source of truth.

SSOT file: ``src/mystock/reference/canonical_metrics.json`` (git-tracked).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Final, NamedTuple

DEFAULT_JSON_PATH: Final = Path(__file__).resolve().parent / "canonical_metrics.json"

REGISTRY_VERSION: Final = "1"


class RegistryRow(NamedTuple):
    """One canonical metric. ``None`` mirrors a JSON null."""

    code: str
    kind: str  # 'account' | 'indicator' | 'both'
    name_ko: str
    name_en: str
    aka: str
    statement_kind: str | None
    unit: str | None
    layer: str = "l2a"  # 'l2a' | 'l2b'


def _load_json(path: Path = DEFAULT_JSON_PATH) -> tuple[RegistryRow, ...]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    version = str(raw.get("version", ""))
    if version != REGISTRY_VERSION:
        raise RuntimeError(
            f"canonical_metrics.json version {version!r} != {REGISTRY_VERSION!r}"
        )
    rows: list[RegistryRow] = []
    for item in raw["metrics"]:
        rows.append(
            RegistryRow(
                code=item["code"],
                kind=item["kind"],
                name_ko=item["name_ko"],
                name_en=item["name_en"],
                aka=item.get("aka") or "",
                statement_kind=item.get("statement_kind"),
                unit=item.get("unit"),
                layer=item.get("layer") or "l2a",
            )
        )
    return tuple(rows)


# Module-level freeze: import-time load of the package JSON.
CANONICAL_REGISTRY: Final[tuple[RegistryRow, ...]] = _load_json()


def load_registry() -> tuple[RegistryRow, ...]:
    """Return the canonical registry (JSON SSOT)."""
    return CANONICAL_REGISTRY

hook: PostToolUse
exec
/bin/zsh -lc "sed -n '1,280p' src/mystock/db/storage/schema_versions/0001_initial.sql; sed -n '1,260p' src/mystock/db/storage/schema_versions/0007_price_daily_krx_default.sql; sed -n '1,240p' src/mystock/compute/l2a/formula/price/valuation/price_to_earnings_ratio.py; sed -n '1,200p' src/mystock/compute/l2a/formula/statements/profitability/return_on_equity.py" in /Users/planee/Automation/mystock
 succeeded in 0ms:
-- 0001_initial.sql
-- Full schema for the dart-screener storage foundation.
-- Adapts design-advisory §3 with raw_response replaced by raw_file (plan D7):
-- payload bytes live as files under data/l1_raw/; this table stores provenance,
-- the file path, and sha256 over the UNCOMPRESSED bytes.
--
-- Conventions:
-- - All tables STRICT; amounts are canonical Decimal TEXT (SQLite has no decimal).
-- - Timestamps are ISO-8601 TEXT (UTC, e.g. 2026-07-30T12:34:56.789Z).
-- - raw_file is immutable: BEFORE UPDATE/DELETE triggers forbid mutation.

-- Migration bookkeeping. Created by the first migration; the runner inserts one
-- row per applied file (version + sha256 of file bytes) in the same transaction.
CREATE TABLE schema_migration (
    version     TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    applied_at  TEXT NOT NULL
) STRICT;

-- Persistent per-source daily API budget (KST dates), DART hard limit 20k/day.
CREATE TABLE api_quota_day (
    source          TEXT NOT NULL CHECK (source IN ('dart', 'market')),
    quota_date      TEXT NOT NULL,                  -- KST calendar date YYYY-MM-DD
    reserved_calls  INTEGER NOT NULL DEFAULT 0 CHECK (reserved_calls >= 0),
    hard_limit      INTEGER NOT NULL CHECK (hard_limit > 0),
    PRIMARY KEY (source, quota_date)
) STRICT;

-- One row per ingestion batch/process run (corplist pull, bootstrap loop, ...).
CREATE TABLE ingestion_run (
    id          INTEGER PRIMARY KEY,
    source      TEXT NOT NULL CHECK (source IN ('dart', 'market')),
    kind        TEXT NOT NULL,                      -- e.g. corplist, company, financials, filings, snapshot, ohlcv
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    outcome     TEXT,                               -- complete | failed | quota_exhausted
    detail_json TEXT
) STRICT;

-- L1a: raw response file registry. Payload bytes are on disk; sha256 is over
-- the original (pre-compression) bytes. request_json is the sanitized request
-- params (API key removed). Immutable via triggers below.
CREATE TABLE raw_file (
    id                  INTEGER PRIMARY KEY,
    ingestion_run_id    INTEGER NOT NULL REFERENCES ingestion_run (id),
    source              TEXT NOT NULL CHECK (source IN ('dart', 'market')),
    endpoint            TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    revision_token      TEXT,                       -- e.g. rcept_no; bypasses cache when new
    request_json        TEXT NOT NULL,              -- sanitized params; crtfc_key never stored
    requested_at        TEXT NOT NULL,
    received_at         TEXT NOT NULL,
    http_status         INTEGER NOT NULL,
    vendor_status       TEXT,                       -- DART envelope status (000/013/020/...)
    vendor_message      TEXT,
    storage_codec       TEXT NOT NULL CHECK (storage_codec IN ('identity', 'gzip')),
    file_path           TEXT NOT NULL,
    payload_sha256      TEXT NOT NULL
) STRICT;

CREATE TRIGGER raw_file_no_update
BEFORE UPDATE ON raw_file
BEGIN
    SELECT RAISE (ABORT, 'raw_file is immutable: UPDATE forbidden');
END;

CREATE TRIGGER raw_file_no_delete
BEFORE DELETE ON raw_file
BEGIN
    SELECT RAISE (ABORT, 'raw_file is immutable: DELETE forbidden');
END;

-- L1b: one normalization attempt per raw file + normalizer version (append-only;
-- renormalization uses a new normalizer_version, never updates the old run).
CREATE TABLE normalization_run (
    id                 INTEGER PRIMARY KEY,
    raw_file_id        INTEGER NOT NULL REFERENCES raw_file (id),
    normalizer_version TEXT NOT NULL,
    outcome            TEXT NOT NULL CHECK (outcome IN ('data', 'no_data', 'error')),
    detail_json        TEXT,
    started_at         TEXT NOT NULL,
    finished_at        TEXT,
    UNIQUE (raw_file_id, normalizer_version)
) STRICT;

-- A legal entity reporting to DART. corp_code is the DART 8-char code.
CREATE TABLE corporation (
    id         INTEGER PRIMARY KEY,
    corp_code  TEXT NOT NULL UNIQUE CHECK (length(corp_code) = 8),
    corp_name  TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;

-- Latest-known profile from DART company.json (one row per corporation).
-- industry_code = induty_code (KSIC); fiscal_month = acc_mt (결산월).
CREATE TABLE corporation_profile (
    corporation_id INTEGER PRIMARY KEY REFERENCES corporation (id),
    corp_class     TEXT,                            -- Y(유가) K(코스닥) N(코넥스) E(기타)
    industry_code  TEXT,
    fiscal_month   INTEGER CHECK (fiscal_month BETWEEN 1 AND 12),
    updated_at     TEXT NOT NULL
) STRICT;

-- A traded share class. Kept separate from corporation: preferred shares and
-- multiple share classes of one corporation are distinct securities.
-- corporation_id is NULL for securities not yet linked (e.g. new listings
-- discovered via market snapshots).
CREATE TABLE security (
    id                 INTEGER PRIMARY KEY,
    corporation_id     INTEGER REFERENCES corporation (id),
    stock_code         TEXT NOT NULL UNIQUE,        -- 6-char KRX code
    security_name      TEXT NOT NULL,
    market             TEXT,                        -- KOSPI | KOSDAQ | ...
    listed_shares_text TEXT,                        -- latest snapshot value; history in market_observation
    created_at         TEXT NOT NULL
) STRICT;

-- A DART filing (접수). Append-only by receipt_no: amendments insert new rows,
-- never update. statement_scope records the CFS/OFS scope finally chosen for
-- this filing's financials (CFS first, OFS only on 013 fallback; never mixed).
CREATE TABLE filing (
    id                INTEGER PRIMARY KEY,
    corporation_id    INTEGER NOT NULL REFERENCES corporation (id),
    receipt_no        TEXT NOT NULL UNIQUE,         -- rcept_no
    business_year     TEXT NOT NULL,                -- bsns_year label (not a period; see report_period)
    report_code       TEXT NOT NULL CHECK (report_code IN ('11013', '11012', '11014', '11011')),
    report_name       TEXT,
    statement_scope   TEXT CHECK (statement_scope IN ('CFS', 'OFS')),
    accepted_at       TEXT,                         -- rcept_dt
    is_amendment      INTEGER NOT NULL DEFAULT 0 CHECK (is_amendment IN (0, 1)),
    amends_receipt_no TEXT,                         -- heuristic link to the amended filing, NULL if unknown
    created_at        TEXT NOT NULL
) STRICT;

-- One column of one statement within a filing. The DART response emits
-- thstrm/frmtrm/bfefrmtrm (+ thstrm_add) columns with different semantics;
-- each becomes a separate report_period row so meaning is never lost.
-- value_semantics: BS=instant; IS/CF thstrm_amount=quarter (분기보고서) or
-- annual (사업보고서); thstrm_add_amount=ytd; comparative columns keep their
-- own periods via period_role='comparative'.
CREATE TABLE report_period (
    id              INTEGER PRIMARY KEY,
    filing_id       INTEGER NOT NULL REFERENCES filing (id),
    statement_kind  TEXT NOT NULL,                  -- BS | IS | CIS | CF | SCE (sj_div)
    source_column   TEXT NOT NULL,                  -- thstrm_amount | thstrm_add_amount | frmtrm_amount | ...
    period_role     TEXT NOT NULL,                  -- current | comparative
    value_semantics TEXT NOT NULL CHECK (value_semantics IN ('instant', 'quarter', 'ytd', 'annual', 'unknown')),
    period_start    TEXT,                           -- NULL for instant
    period_end      TEXT NOT NULL,
    duration_days   INTEGER                         -- NULL for instant
) STRICT;

-- Long-form normalized fact: one account value per row. Original text is kept
-- verbatim; amount_text is the canonical Decimal string (commas/blanks stripped),
-- unit_multiplier scales it to currency units (e.g. 1000 for 천원). NULL amount
-- means the source cell was empty/unparseable - never coerced to zero.
CREATE TABLE account_value (
    id                INTEGER PRIMARY KEY,
    report_period_id  INTEGER NOT NULL REFERENCES report_period (id),
    row_ordinal       INTEGER NOT NULL,             -- row order within the statement
    statement_scope   TEXT NOT NULL CHECK (statement_scope IN ('CFS', 'OFS')),
    source_account_id TEXT,                         -- NULL when '-표준계정코드 미사용-'
    account_name      TEXT NOT NULL,                -- account_nm as reported
    account_detail    TEXT,                         -- account_detail as reported
    source_value_text TEXT,                         -- verbatim cell text
    amount_text       TEXT,                         -- canonical Decimal string
    currency          TEXT,                         -- e.g. KRW
    unit_multiplier   INTEGER                       -- e.g. 1, 1000, 1000000
) STRICT;

-- Append-only market data point. Duplicates on (security_id, trade_date) are
-- allowed and distinguished by observed_at; readers take the latest observed_at.
CREATE TABLE market_observation (
    id                 INTEGER PRIMARY KEY,
    security_id        INTEGER NOT NULL REFERENCES security (id),
    trade_date         TEXT NOT NULL,
    close_text         TEXT,
    market_cap_text    TEXT,
    listed_shares_text TEXT,
    currency           TEXT NOT NULL DEFAULT 'KRW',
    observed_at        TEXT NOT NULL
) STRICT;

-- L2: one atomic indicator publication. New snapshot = new row; old runs are
-- never updated. input_fingerprint hashes the selected L1 fact ids so identical
-- inputs are detectable.
CREATE TABLE compute_run (
    id                   INTEGER PRIMARY KEY,
    available_as_of      TEXT NOT NULL,             -- only filings accepted by this time
    ingested_through     TEXT NOT NULL,             -- ingestion cutoff
    formula_set_version  TEXT NOT NULL,
    account_map_version  TEXT NOT NULL,
    selection_policy_json TEXT NOT NULL,            -- scope_order, restatement policy, ...
    input_fingerprint    TEXT NOT NULL,
    status               TEXT NOT NULL CHECK (status IN ('complete', 'failed')),
    detail_json          TEXT,
    started_at           TEXT NOT NULL,
    finished_at          TEXT
) STRICT;

-- One indicator value for one subject within one compute_run. value_text is a
-- canonical Decimal string; NULL when status != 'ok'. Missing data is a status,
-- never a zero.
CREATE TABLE indicator_value (
    id              INTEGER PRIMARY KEY,
    compute_run_id  INTEGER NOT NULL REFERENCES compute_run (id),
    subject_kind    TEXT NOT NULL CHECK (subject_kind IN ('corporation', 'security')),
    subject_id      INTEGER NOT NULL,
    indicator_code  TEXT NOT NULL,
    basis           TEXT NOT NULL,                  -- v1: always 'annual'
    value_text      TEXT,
    status          TEXT NOT NULL CHECK (status IN ('ok', 'missing', 'not_applicable', 'invalid_input')),
    reason_code     TEXT,
    input_refs_json TEXT,                           -- L1 fact ids the value derives from
    created_at      TEXT NOT NULL
) STRICT;

-- One value per (subject, indicator, basis) per run, enforced per subject kind.
CREATE UNIQUE INDEX ux_indicator_value_corporation
    ON indicator_value (compute_run_id, subject_id, indicator_code, basis)
    WHERE subject_kind = 'corporation';

CREATE UNIQUE INDEX ux_indicator_value_security
    ON indicator_value (compute_run_id, subject_id, indicator_code, basis)
    WHERE subject_kind = 'security';

-- One screening execution against one compute_run. The spec is persisted as
-- canonical JSON + sha256 so results are reproducible and comparable.
CREATE TABLE screen_run (
    id            INTEGER PRIMARY KEY,
    compute_run_id INTEGER NOT NULL REFERENCES compute_run (id),
    spec_name     TEXT NOT NULL,
    spec_json     TEXT NOT NULL,
    spec_sha256   TEXT NOT NULL,
    created_at    TEXT NOT NULL
) STRICT;

-- Per-corporation outcome of a screen_run. passed corporations get a rank and
-- score; details_json records filter/term decisions and missing-data reasons.
CREATE TABLE screen_result (
    id             INTEGER PRIMARY KEY,
    screen_run_id  INTEGER NOT NULL REFERENCES screen_run (id),
    corporation_id INTEGER NOT NULL REFERENCES corporation (id),
    passed         INTEGER NOT NULL CHECK (passed IN (0, 1)),
    rank           INTEGER,
    score_text     TEXT,
    details_json   TEXT
) STRICT;
-- 0007: fix l1b_price_daily.source's stale default (DDL only).
--
-- source's default was still 'fdr', a leftover from before the KRX
-- migration; code has always inserted 'krx' explicitly so the default was
-- dead, but SQLite has no ALTER COLUMN SET DEFAULT, so this rebuilds the
-- table. No FK references l1b_price_daily, so the rebuild is safe here -
-- unlike 0006's l1a_raw_file rebuild, which was blocked by
-- l1a_normalization_run's FK into it.
--
-- Any leftover source='fdr' rows and the l2_indicator_value rows that cited
-- them are purged separately, before this file runs, with exact JSON parsing
-- rather than fragile in-SQL string matching against input_refs_json.

CREATE TABLE l1b_price_daily_new (
    security_id         INTEGER NOT NULL REFERENCES l1b_security (id),
    trade_date          TEXT NOT NULL,
    open_text           TEXT,
    high_text           TEXT,
    low_text            TEXT,
    close_text          TEXT,
    volume_text         TEXT,               -- 거래량
    amount_text         TEXT,               -- 거래대금 (없으면 NULL)
    marcap_text         TEXT,               -- 시가총액 (당일 스냅샷분만, 과거는 NULL - pykrx 도입 전까지)
    listed_shares_text  TEXT,               -- 상장주식수 (스냅샷분만)
    source              TEXT NOT NULL DEFAULT 'krx',
    first_ingested_at   TEXT NOT NULL,
    PRIMARY KEY (security_id, trade_date)
) STRICT;

INSERT INTO l1b_price_daily_new SELECT * FROM l1b_price_daily;

DROP TABLE l1b_price_daily;
ALTER TABLE l1b_price_daily_new RENAME TO l1b_price_daily;

CREATE INDEX ix_l1b_price_daily_trade_date ON l1b_price_daily (trade_date);
"""Price-to-earnings = 최신 시총 / 최근 annual 당기순이익.

Latest market cap / latest annual (or instant) denominator - CURRENT
point-in-time only. Market-cap selection and the valuation denominator policy
(zero OR negative -> missing) live in compute/terms.py
(ValuationDefinition); this module only wires the denominator term.
"""

from mystock.compute.definitions import ValuationDefinition
from mystock.compute.terms import Term

DEFINITION = ValuationDefinition(
    code="price_to_earnings_ratio", denominator=Term("net_income", "flow_annual")
)

compute = DEFINITION.compute
"""Return on equity = 당기순이익 / 평균자본 (annual).

Pure calculator: the compute engine feeds an IndicatorContext in, this module
returns the IndicatorResult. Term-resolution semantics (period selection,
averaging, zero/missing policy) live in compute/terms.py.
"""

from mystock.compute.definitions import RatioDefinition
from mystock.compute.terms import Term

DEFINITION = RatioDefinition(
    code="return_on_equity",
    numerator=Term("net_income", "flow_annual"),
    denominator=Term("total_equity", "instant_average"),
)

compute = DEFINITION.compute

hook: PostToolUse
hook: PostToolUse Completed
exec
/bin/zsh -lc "sed -n '1,260p' new/mystock/db/derive/period.py; sed -n '1,320p' new/mystock/db/derive/filing.py; sed -n '1,180p' new/tests/test_l1b_period.py; sed -n '1,180p' new/tests/test_l1b_filing.py" in /Users/planee/Automation/mystock
hook: PostToolUse Completed
 succeeded in 0ms:
"""Pure fiscal-period calculations used by the L1b financial tables."""

from __future__ import annotations

import calendar
from datetime import date

_OFFSETS = {"11011": 0, "11013": 3, "11012": 6, "11014": 9}


def period_end(bsns_year: str, reprt_code: str, fiscal_month: int) -> date:
    """Return the period end date for a DART report.

    ``bsns_year`` is the calendar year containing the report's period end,
    not necessarily the start year of a non-December fiscal year.
    """
    if reprt_code not in _OFFSETS:
        raise ValueError(f"unknown DART report code: {reprt_code!r}")
    if (
        not isinstance(fiscal_month, int)
        or isinstance(fiscal_month, bool)
        or not 1 <= fiscal_month <= 12
    ):
        raise ValueError(f"fiscal_month must be an integer in 1..12: {fiscal_month!r}")
    try:
        year = int(bsns_year)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid bsns_year: {bsns_year!r}") from exc
    if len(str(bsns_year)) != 4 or year < 1:
        raise ValueError(f"invalid bsns_year: {bsns_year!r}")
    month = ((fiscal_month - 1 + _OFFSETS[reprt_code]) % 12) + 1
    return date(year, month, calendar.monthrange(year, month)[1])


def period_months(sj_div: str, reprt_code: str) -> int | None:
    """Return duration semantics for a statement/report pair.

    Balance sheets are point-in-time (``None``); IS/CIS interim values are
    independent three-month quarters while CF is year-to-date.
    """
    if reprt_code not in _OFFSETS:
        raise ValueError(f"unknown DART report code: {reprt_code!r}")
    if sj_div == "BS":
        return None
    if sj_div in {"IS", "CIS"}:
        return 12 if reprt_code == "11011" else 3
    if sj_div == "CF":
        return {"11013": 3, "11012": 6, "11014": 9, "11011": 12}[reprt_code]
    raise ValueError(f"unknown statement division: {sj_div!r}")


def period_start(end: date, months: int | None) -> date | None:
    """Return the first day of the period ending at ``end``."""
    if months is None:
        return None
    if not isinstance(months, int) or isinstance(months, bool) or months <= 0:
        raise ValueError(f"months must be a positive integer or None: {months!r}")
    zero_based = end.year * 12 + end.month - 1 - (months - 1)
    year, month0 = divmod(zero_based, 12)
    return date(year, month0 + 1, 1)
"""Derive periodic filing facts from L1a's immutable filing list."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from mystock.db.derive import attached_layer1a
from mystock.db.ingestion.dart.client import classify_periodic_report, normalize_report_name

_CORRECTION_RE = re.compile(r"^\[([^\]]+)\]")
_CORRECTION_KINDS = {"기재정정", "첨부정정", "첨부추가", "정정명령부과"}


def _date_iso(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip()
    if len(value) == 8 and value.isdigit():
        return f"{value[:4]}-{value[4:6]}-{value[6:8]}"
    raise ValueError(f"invalid DART receipt date: {value!r}")


def _classify(report_nm: str | None) -> tuple[str, str, int, str | None] | None:
    canonical, had_prefix = normalize_report_name(report_nm or "")
    classified = classify_periodic_report(canonical)
    if classified is None:
        # Keep the existing classifier's contract: unknown report suffixes
        # are not periodic financial filings and are excluded, not guessed.
        return None
    reprt_code, bsns_year = classified
    match = _CORRECTION_RE.match((report_nm or "").strip())
    kind = match.group(1) if match and match.group(1) in _CORRECTION_KINDS else None
    return bsns_year, reprt_code, int(had_prefix), kind


def derive_filing(l1b_conn: sqlite3.Connection, layer1a_db_path: Path | str) -> int:
    """Rebuild ``l1b_dart_filing`` with only periodic reports.

    Non-periodic disclosures are intentionally omitted.  Correction prefixes
    are classified using the existing DART client helpers, preserving all four
    supported correction kinds.
    """
    with attached_layer1a(l1b_conn, layer1a_db_path), l1b_conn:
        rows = l1b_conn.execute(
            "SELECT rcept_no, corp_code, report_nm, rcept_dt FROM l1a.dart_filing"
        ).fetchall()
        l1b_conn.execute("DELETE FROM l1b_dart_filing")
        inserted = 0
        for row in rows:
            classified = _classify(row["report_nm"])
            if classified is None:
                continue
            if not row["rcept_no"] or not row["corp_code"]:
                raise ValueError(
                    f"periodic filing is missing required identity: "
                    f"rcept_no={row['rcept_no']!r}, corp_code={row['corp_code']!r}, "
                    f"report_nm={row['report_nm']!r}"
                )
            year, code, corrected, kind = classified
            l1b_conn.execute(
                """INSERT INTO l1b_dart_filing
                   (rcept_no, corp_code, bsns_year, reprt_code, rcept_date,
                    is_correction, correction_kind)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (row["rcept_no"], row["corp_code"], year, code,
                 _date_iso(row["rcept_dt"]), corrected, kind),
            )
            inserted += 1
        return inserted
"""Exhaustive fiscal-month/report-code coverage for L1b period math."""

from calendar import monthrange
from datetime import date

import pytest

from mystock.db.derive.period import period_end, period_months, period_start


@pytest.mark.parametrize("fiscal_month", range(1, 13))
@pytest.mark.parametrize(
    "reprt_code,offset", [("11011", 0), ("11013", 3), ("11012", 6), ("11014", 9)]
)
def test_all_48_period_end_combinations(fiscal_month: int, reprt_code: str, offset: int) -> None:
    month = ((fiscal_month - 1 + offset) % 12) + 1
    expected = date(2025, month, monthrange(2025, month)[1])
    assert period_end("2025", reprt_code, fiscal_month) == expected


@pytest.mark.parametrize("code,months", [("11013", 3), ("11012", 3), ("11014", 3), ("11011", 12)])
def test_is_period_months(code: str, months: int) -> None:
    assert period_months("IS", code) == months
    assert period_months("CIS", code) == months


@pytest.mark.parametrize("code,months", [("11013", 3), ("11012", 6), ("11014", 9), ("11011", 12)])
def test_cf_period_months(code: str, months: int) -> None:
    assert period_months("CF", code) == months


def test_balance_sheet_is_point_in_time() -> None:
    end = date(2025, 6, 30)
    assert period_months("BS", "11012") is None
    assert period_start(end, None) is None


def test_unknown_values_raise() -> None:
    with pytest.raises(ValueError):
        period_end("2025", "99999", 12)
    with pytest.raises(ValueError):
        period_months("SCE", "11011")
from mystock.db.derive.filing import _classify


def test_all_correction_kinds_are_classified() -> None:
    for kind in ("기재정정", "첨부정정", "첨부추가", "정정명령부과"):
        result = _classify(f"[{kind}] 사업보고서 (2025.12)")
        assert result == ("2025", "11011", 1, kind)


def test_unsupported_periodic_month_is_excluded() -> None:
    assert _classify("분기보고서 (2025.06)") is None

hook: PostToolUse
hook: PostToolUse Completed
hook: PostToolUse Completed
hook: PreToolUse
hook: PreToolUse
hook: PreToolUse
hook: PreToolUse
hook: PreToolUse Completed
hook: PreToolUse Completed
hook: PreToolUse Completed
hook: PreToolUse Completed
exec
/bin/zsh -lc "sed -n '1,340p' new/mystock/db/storage/layer1b.sql" in /Users/planee/Automation/mystock
exec
/bin/zsh -lc "sed -n '1,260p' new/IMPLEMENTATION-PLAN.md; sed -n '1,320p' new/PLAN-L1B.md" in /Users/planee/Automation/mystock
exec
/bin/zsh -lc "sed -n '1,360p' new/mystock/db/derive/filing.py; sed -n '1,260p' new/mystock/db/derive/accounts.py" in /Users/planee/Automation/mystock
 succeeded in 0ms:
-- Layer 1b: derived from Layer 1a, types and identifiers pinned down.
--
-- Design rules:
--   * numeric fields are CAST to INTEGER - Layer 1a keeps everything TEXT;
--     this is where "220000" becomes an actual number
--   * a field that's a pure function of other kept fields is dropped, not
--     copied - see the per-table notes below for what was verified
--   * no migrations, no triggers: this database is rebuildable from
--     layer1a.db at any time (see mystock/db/derive/), so it must be safe
--     to delete
--
-- See PLAN-L1B.md for the reasoning and the measurements behind each
-- decision below (this is stage 1 of that plan: price + corp roster only).

-- KRX daily quotes, common-stock issues only.
--
-- Dropped columns (all derivable from what's kept here - see PLAN-L1B.md
-- for the measurements):
--   mktcap          close_price * listed_shares - verified an exact match
--                   on every issue on a sample day (2,763/2,763)
--   cmpprevdd_prc   yesterday's close_price for the same stock_code, minus
--                   today's - computable from the row before this one
--   fluc_rt         the same difference, as a percentage
--
-- Preferred stock is excluded by construction, not by a name heuristic: a
-- row is kept only when its isu_cd matches a trimmed dart_corp.stock_code.
-- The handful of KRX issues that never match are, in full, preferred shares
-- (…우/우B and two 전환 issues) - confirmed by inspection, not assumed.
CREATE TABLE IF NOT EXISTS l1b_krx_price_daily (
    stock_code     TEXT    NOT NULL,  -- KRX isu_cd == DART stock_code, trimmed
    trade_date     TEXT    NOT NULL,  -- YYYY-MM-DD, from bas_dd (YYYYMMDD)
    isu_nm         TEXT    NOT NULL,
    mkt_nm         TEXT    NOT NULL,  -- KOSPI | KOSDAQ
    sect_tp_nm     TEXT    NOT NULL,  -- '' for plain KOSPI; 관리종목/투자주의환기/etc - screening filter
    close_price    INTEGER NOT NULL,
    open_price     INTEGER NOT NULL,
    high_price     INTEGER NOT NULL,
    low_price      INTEGER NOT NULL,
    volume         INTEGER NOT NULL,
    trading_value  INTEGER NOT NULL,
    listed_shares  INTEGER NOT NULL,
    PRIMARY KEY (stock_code, trade_date)
) STRICT;

CREATE INDEX IF NOT EXISTS ix_l1b_krx_price_daily_trade_date
    ON l1b_krx_price_daily (trade_date);


-- Listed, common-stock DART issuers - the identifiers L2's period math and
-- screening need. "Listed" here means matched against the most recent KRX
-- trading day (dart_corp itself has no listing-date field, so "currently on
-- the exchange" is the only test available); dart_corp's 118,578 rows
-- (mostly unlisted subsidiaries, funds, etc.) reduce to ~2,650 this way.
--
-- fiscal_month comes from dart_company.acc_mt: not every company closes its
-- books in December, and L2's period math silently breaks for the ones that
-- don't (see PLAN-L1B.md's "함정" section) - hence NOT NULL.
--
-- induty_code (업종코드, 2-5 digits; kept as TEXT so a leading zero survives)
-- is here for industry-based screening (e.g. excluding financials).
--
-- dart_company accumulates a new row every fetch (its history is the point
-- - see layer1a.sql), so fiscal_month and induty_code are both read from
-- the SAME latest row per corp_code (MAX(fetch_id)); pulling them from two
-- different fetches would let them describe two different points in time.
CREATE TABLE IF NOT EXISTS l1b_dart_corp (
    corp_code      TEXT    PRIMARY KEY,
    stock_code     TEXT    NOT NULL UNIQUE,  -- trimmed; the l1b_krx_price_daily join key
    corp_name      TEXT    NOT NULL,
    corp_cls       TEXT    NOT NULL,  -- Y|K|N|E (dart_company.corp_cls)
    fiscal_month   INTEGER NOT NULL,  -- 1-12, from dart_company.acc_mt
    induty_code    TEXT    NOT NULL
) STRICT;

-- Periodic DART filings only.  Correction rows remain separate so the
-- financial derivation can expose whether a later correction exists without
-- pretending that the API response is necessarily the corrected payload.
CREATE TABLE IF NOT EXISTS l1b_dart_filing (
    rcept_no       TEXT PRIMARY KEY,
    corp_code      TEXT NOT NULL,
    bsns_year      TEXT NOT NULL,
    reprt_code     TEXT NOT NULL,
    rcept_date     TEXT,
    is_correction  INTEGER NOT NULL CHECK (is_correction IN (0, 1)),
    correction_kind TEXT
) STRICT;

CREATE INDEX IF NOT EXISTS ix_l1b_dart_filing_combo
    ON l1b_dart_filing (corp_code, bsns_year, reprt_code, rcept_date);

-- Mapping metadata is part of the reproducible L1b build.  The account map
-- bytes are hashed so a changed vocabulary cannot silently feed old L2 runs.
CREATE TABLE IF NOT EXISTS meta_l1b (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
) STRICT;

-- Wide, current-period balance-sheet facts.  NULL means the source did not
-- report or map the account; for example inventories are genuinely absent for
-- many financial companies and are not filled with zero.
CREATE TABLE IF NOT EXISTS l1b_dart_fs_bs (
    corp_code                 TEXT NOT NULL,
    bsns_year                 TEXT NOT NULL,
    reprt_code                TEXT NOT NULL,
    fs_div                    TEXT NOT NULL CHECK (fs_div IN ('CFS', 'OFS')),
    period_end                TEXT NOT NULL,
    period_start              TEXT,
    period_months             INTEGER,
    currency                  TEXT,
    total_assets              INTEGER,
    total_liabilities         INTEGER,
    total_equity              INTEGER,
    current_assets             INTEGER,
    current_liabilities       INTEGER,
    non_current_assets        INTEGER,
    non_current_liabilities   INTEGER,
    inventories               INTEGER,
    trade_receivables         INTEGER,
    source_rcept_no           TEXT,
    available_at              TEXT,
    has_later_correction      INTEGER NOT NULL CHECK (has_later_correction IN (0, 1)),
    mapping_conflicts_json    TEXT,
    PRIMARY KEY (corp_code, bsns_year, reprt_code)
) STRICT;

-- IS and CIS are intentionally unified: DART companies place revenue and
-- profit lines in either statement division.  sj_div records which one won.
CREATE TABLE IF NOT EXISTS l1b_dart_fs_is (
    corp_code                 TEXT NOT NULL,
    bsns_year                 TEXT NOT NULL,
    reprt_code                TEXT NOT NULL,
    fs_div                    TEXT NOT NULL CHECK (fs_div IN ('CFS', 'OFS')),
    sj_div                    TEXT NOT NULL CHECK (sj_div IN ('IS', 'CIS')),
    period_end                TEXT NOT NULL,
    period_start              TEXT NOT NULL,
    period_months             INTEGER NOT NULL,
    currency                  TEXT,
    profit_before_tax         INTEGER,
    net_income                INTEGER,
    income_tax_expense        INTEGER,
    operating_profit          INTEGER,
    comprehensive_income     INTEGER,
    revenue                   INTEGER,
    finance_income            INTEGER,
    finance_costs             INTEGER,
    eps_basic                 REAL,
    eps_diluted               REAL,
    cost_of_sales             INTEGER,
    gross_profit               INTEGER,
    sga                       INTEGER,
    source_rcept_no           TEXT,
    available_at              TEXT,
    has_later_correction      INTEGER NOT NULL CHECK (has_later_correction IN (0, 1)),
    mapping_conflicts_json    TEXT,
    PRIMARY KEY (corp_code, bsns_year, reprt_code)
) STRICT;

-- Cash-flow values are year-to-date for interim reports (3/6/9 months).
CREATE TABLE IF NOT EXISTS l1b_dart_fs_cf (
    corp_code                 TEXT NOT NULL,
    bsns_year                 TEXT NOT NULL,
    reprt_code                TEXT NOT NULL,
    fs_div                    TEXT NOT NULL CHECK (fs_div IN ('CFS', 'OFS')),
    period_end                TEXT NOT NULL,
    period_start              TEXT NOT NULL,
    period_months             INTEGER NOT NULL,
    currency                  TEXT,
    cfo                       INTEGER,
    cfi                       INTEGER,
    cff                       INTEGER,
    cash_begin                INTEGER,
    cash_end                  INTEGER,
    capex                     INTEGER,
    source_rcept_no           TEXT,
    available_at              TEXT,
    has_later_correction      INTEGER NOT NULL CHECK (has_later_correction IN (0, 1)),
    mapping_conflicts_json    TEXT,
    PRIMARY KEY (corp_code, bsns_year, reprt_code)
) STRICT;

 succeeded in 0ms:
# L1b 구현 계획서

작성: 2026-08-01. 설계 근거와 결정 이유는 `PLAN-L1B.md`에, 여기는 **무엇을 어떻게 만드는가**만 적는다.

구현자는 이 문서만 보고 작업할 수 있어야 한다. 계획과 실제 데이터가 어긋나면 **추정하지 말고 멈추고 보고**할 것.

## 원칙

1. **L1a는 절대 수정하지 않는다.** 읽기만 한다.
2. **멱등**: 몇 번 돌려도 결과가 같다. L1b는 통째로 지우고 재생성 가능해야 한다.
3. **API 호출 없음.** L1a DB만 읽는다.
4. **마이그레이션 없음.** 스키마가 바뀌면 재생성한다.
5. 추정 금지. 원본에 없는 값을 만들어내지 않는다.

## 파일 구조

```
new/mystock/db/storage/layer1b.sql        스키마 (전체)
new/mystock/reference/account_map.json    계정 정규화 사전
new/mystock/db/derive/
    __init__.py
    period.py          기간 계산 (순수함수, 의존성 없음)
    corporation.py     l1b_dart_corp
    price.py           l1b_krx_price_daily
    filing.py          l1b_dart_filing
    accounts.py        l1b_dart_fs_bs / _is / _cf
new/tests/test_l1b_*.py
```

- `config.py`에 `layer1b_db` 추가 → `data/db/layer1b.db`
- `connection.py`에 `open_layer1b()` — 기존 `open_layer1a()` 패턴 그대로
- `cli.py`에 `mystock-l1 l1b build [--only corp,price,filing,accounts]`

## ★ 기간 계산 규칙 (실증 완료)

**가장 중요한 부분이고, 이미 실제 데이터로 검증했다.**

### 핵심 발견

`thstrm_nm`은 `"제 57 기"`처럼 **기수만 있고 날짜가 없다.** 기간은 반드시 계산해야 한다.

신영증권(3월 결산) 실측:

| bsns_year | reprt_code | thstrm_nm |
|---|---|---|
| 2023 | 11012 (반기) | 제 70 기 반기말 |
| 2023 | 11014 (3분기) | 제 70 기 3분기말 |
| **2024** | 11011 (사업) | **제 70 기** |
| 2024 | 11013 (1분기) | 제 71 기 1분기말 |
| **2025** | 11011 (사업) | **제 71 기** |

제70기 = 2023-04-01 ~ 2024-03-31이다. 그런데 같은 제70기인데 반기는 `bsns_year=2023`, 사업보고서는 `bsns_year=2024`다.

**결론: `bsns_year`는 회계연도 라벨이 아니라, 그 보고서 기간말(period_end)이 속한 달력연도다.**

즉 **연도는 `bsns_year`에서 그대로 가져오고, 월만 계산하면 된다.**

### 공식

`fiscal_month`는 결산월(`dart_company.acc_mt`, 1~12).

```
period_end_month = ((fiscal_month - 1 + offset) % 12) + 1

offset:  11011(사업) = 0     11013(1분기) = 3
         11012(반기) = 6     11014(3분기) = 9

period_end_year  = bsns_year          (그대로)
period_end_day   = 그 달의 말일
```

검증 (둘 다 실측과 일치):

| 결산월 | 보고서 | 계산 결과 |
|---|---|---|
| 12 (삼성전자) | 11011 / 11013 / 11012 / 11014 | 12월 / 3월 / 6월 / 9월 말 |
| 3 (신영증권) | 11011 / 11013 / 11012 / 11014 | 3월 / 6월 / 9월 / 12월 말 |

### `period_months` (표별로 다름 — 이게 핵심 함정)

| 표 | 11013(1분기) | 11012(반기) | 11014(3분기) | 11011(사업) |
|---|---|---|---|---|
| **BS** | NULL (시점) | NULL | NULL | NULL |
| **IS** | 3 | **3** | 3 | 12 |
| **CF** | 3 | **6** | **9** | 12 |

- **IS는 항상 해당 3개월**(사업보고서만 12). 반기보고서의 `thstrm`도 6개월이 아니라 2분기 3개월이다.
- **CF는 연초부터 누적**이라 3/6/9/12로 늘어난다.

삼성전자 2025 실측으로 확인: IS `79.1 + 74.6 + 86.1 = 239.8`(3분기 누적과 일치) / CF `16.6 → 33.9 → 56.5 → 85.3`(단조증가).

`period_start` = `period_end`에서 `period_months`만큼 거슬러 올라간 달의 1일. BS는 NULL.

### `period.py` 계약

```python
def period_end(bsns_year: str, reprt_code: str, fiscal_month: int) -> date
def period_months(sj_div: str, reprt_code: str) -> int | None   # BS는 None
def period_start(end: date, months: int | None) -> date | None
```

순수함수. DB·시계·네트워크 의존 없음. **12개 결산월 × 4개 보고서코드 = 48조합 전부 테스트할 것.**

알 수 없으면 추정하지 말고 예외를 던진다.

## 테이블

### 공통 규칙

- 전부 `STRICT`
- 금액은 `INTEGER`(원 단위 절대값). `fnlttSinglAcntAll`은 절대 원 단위로 오므로 스케일 환산은 **하지 않는다**
- **`currency` 컬럼을 모든 금액 테이블에 둔다** — KRW 외 USD/CNY/JPY/GBP 재무제표가 26개사 존재. **L1b에서는 환산하지 않고 원 통화 그대로 보존**한다. 나중에 L1a에 환율이 추가되면 그때 환산 계층을 얹는다. 통화가 섞였다고 행을 버리지 말 것
- 빈 문자열은 `NULL`로. `0`과 구분한다
- `layer1a.sql`의 주석 스타일(왜 이렇게 했는지)을 따른다

### `l1b_dart_corp`

출처: `dart_corp` + `dart_company` + `krx_daily_quote`

| 컬럼 | 타입 | 파생 |
|---|---|---|
| `corp_code` | TEXT PK | `dart_corp.corp_code` |
| `stock_code` | TEXT NOT NULL UNIQUE | `trim(dart_corp.stock_code)` |
| `corp_name` | TEXT NOT NULL | |
| `corp_cls` | TEXT | Y/K/N/E |
| `fiscal_month` | INTEGER NOT NULL | `dart_company.acc_mt` → 정수 |
| `induty_code` | TEXT | `dart_company.induty_code` (앞자리 0 유실 금지) |

**주의**
- `dart_company`는 fetch마다 쌓이는 이력 테이블이다. `corp_code`당 **`fetch_id`가 최대인 한 행**에서 `acc_mt`와 `induty_code`를 **함께** 가져올 것. 두 값이 서로 다른 fetch에서 오면 안 된다.
- 상장 보통주만: `trim(stock_code) <> ''` **그리고** `krx_daily_quote`에 그 종목코드가 존재. 우선주는 이 조인에서 자동으로 빠진다(미매칭 113종목이 전수 우선주임을 확인). **종목명 파싱 휴리스틱을 만들지 말 것.**

### `l1b_krx_price_daily`

출처: `krx_daily_quote` (⨝ `l1b_dart_corp`로 우선주 제외)

| 컬럼 | 타입 | 파생 |
|---|---|---|
| `stock_code` | TEXT | `isu_cd` |
| `trade_date` | TEXT | `bas_dd` YYYYMMDD → `YYYY-MM-DD` |
| `open`,`high`,`low`,`close` | INTEGER | `tdd_opnprc/hgprc/lwprc/clsprc` |
| `volume` | INTEGER | `acc_trdvol` |
| `trade_value` | INTEGER | `acc_trdval` |
| `listed_shares` | INTEGER | `list_shrs` |
| `market` | TEXT | `mkt_nm` (KOSPI/KOSDAQ) |
| `sect_tp` | TEXT | `sect_tp_nm` (관리종목·투자주의환기 — 필터용, 유지) |
| `issue_name` | TEXT | `isu_nm` |

PK `(stock_code, trade_date)`

**제외할 컬럼과 이유**
- `mktcap` — `close × listed_shares`와 2,763/2,763 완전 일치. `listed_shares`가 전 행(6,267,888) 채워져 있어 언제든 복원 가능
- `cmpprevdd_prc`, `fluc_rt` — 전일 종가에서 계산 가능

**주의**: 액면분할 시 주가가 조정되지 않은 원본이다(삼성전자 2018-05-03 `2,650,000` → 05-04 `51,900`, 50:1). 조정주가는 L1a에 데이터가 없어 L1b 범위 밖이다. 이 사실을 스키마 주석에 남길 것.

### `l1b_dart_filing`

출처: `dart_filing` (정기공시만)

| 컬럼 | 타입 | 파생 |
|---|---|---|
| `rcept_no` | TEXT PK | |
| `corp_code` | TEXT | |
| `bsns_year` | TEXT | `report_nm`에서 분류 |
| `reprt_code` | TEXT | 11011/11012/11013/11014 |
| `rcept_date` | TEXT | `rcept_dt` → `YYYY-MM-DD` |
| `is_correction` | INTEGER | 0/1 |
| `correction_kind` | TEXT | 기재정정/첨부정정/첨부추가/정정명령부과 |

`report_nm` 분류는 기존 `client.py`의 `normalize_report_name` / `classify_periodic_report`를 **재사용**한다. 새로 만들지 말 것.

### `l1b_dart_fs_bs` / `_is` / `_cf`

wide 구조. 주요 계정이 컬럼.

**공통 키 컬럼**

| 컬럼 | 설명 |
|---|---|
| `corp_code` | |
| `bsns_year`, `reprt_code` | 원본 라벨 보존 |
| `fs_div` | CFS \| OFS — **보고서 단위로 하나만 선택** |
| `period_end` | 계산값 (위 공식) |
| `period_start` | BS는 NULL |
| `period_months` | BS는 NULL. **필수 개념 — 표마다 의미가 달라서 이걸로 봉인** |
| `currency` | 원 통화 그대로. 환산 안 함 |
| `source_rcept_no` | 출처 접수번호 |
| `available_at` | **공시일** = `l1b_dart_filing.rcept_date`. 없으면 NULL |
| `has_later_correction` | 이 조합에 더 나중 정정공시가 있으면 1 |

PK: `(corp_code, bsns_year, reprt_code)`

**`available_at`이 왜 필요한가**: `period_end`만 있으면 "시장이 언제 이 숫자를 알 수 있었나"를 모른다. 2024년 실적을 결산일 직후부터 쓰면 미래정보 누출이다. 원본(`rcept_dt`)에 있는 사실이므로 지금 넣어둔다.

**`fs_div` 선택 규칙**: CFS 우선, 없으면 OFS. **계정별로 섞지 말고 보고서 전체 단위로 하나를 고른다.** 근거: 둘 다 있는 조합에서 주요계정 8,771건 중 **7,833건(89%)이 금액 상이**. 계정별 폴백은 한 행 안에 연결/별도를 섞는다.

**금액 컬럼** — `account_map.json`으로 매핑. 커버리지는 2025 사업보고서 2,837개사 기준:

- **BS**: `total_assets` 2,677 / `total_liabilities` 2,677 / `total_equity` 2,677 / `current_assets` / `current_liabilities` / `non_current_assets` / `non_current_liabilities` / `inventories` 2,234 / `trade_receivables`
- **IS**: `profit_before_tax` 2,673 / `net_income` 2,661 / `income_tax_expense` 2,607 / `operating_profit` 2,589 / `comprehensive_income` 2,580 / `revenue` 2,557 / `finance_income` 2,549 / `finance_costs` 2,507 / `eps_basic` 2,438 / `eps_diluted` / `cost_of_sales` 2,315 / `gross_profit` 2,301 / `sga`
- **CF**: `cfo` 2,670 / `cfi` 2,668 / `cff` 2,668 / `cash_begin` 2,662 / `cash_end` 2,581 / `capex` 2,312

**주의**
- **IS와 CIS를 한 테이블(`_is`)로 합친다.** 매출액이 CIS에 2,380개사, IS에 177개사로 갈려 있어 나누면 매번 UNION해야 한다. 원본 `sj_div`는 컬럼으로 보존.
- **SCE는 넣지 않는다.**
- **EPS는 원/주라 소수점이 있다.** 다른 컬럼과 타입이 다르니 별도 처리(TEXT 또는 REAL). 기본/희석을 분리한다.
- `inventories`가 NULL인 건 정상이다 — 금융회사 등 443개사(16.5%)는 재고자산이 없다. **"미보고"와 "해당없음"을 구분**할 수 있게 최소한 문서화할 것.
- 한 컬럼에 여러 `account_id`가 매칭되면 `account_map.json`의 배열 순서를 우선순위로 삼는다. 충돌 시 조용히 덮어쓰지 말 것.

## `account_map.json`

`new/mystock/reference/account_map.json`

```json
{
  "version": "1",
  "columns": {
    "total_assets": {
      "statement": "BS",
      "name_ko": "자산총계",
      "account_ids": ["ifrs-full_Assets"]
    },
    "operating_profit": {
      "statement": "IS",
      "name_ko": "영업이익",
      "account_ids": ["dart_OperatingIncomeLoss"]
    }
  }
}
```

- 구 패키지 `src/mystock/reference/canonical_metrics.json`에 계정 19종 어휘가 있다. **출발점으로 재활용**하되, 기존 `aka` 필드는 영문명과 계정코드를 쉼표로 뒤섞은 문자열(`"Assets, ifrs-full_Assets, dart_TotalAssets"`)이라 기계가 못 읽는다. 배열로 정제할 것.
- **`account_nm`은 매핑에 쓰지 않는다.** 같은 `ifrs-full_ProfitLoss`가 45가지 이름으로 나온다. `account_id`만 쓴다.
- `account_id` 센티넬(`-표준계정코드 미사용-`)은 NULL로 정규화하고 매핑 대상에서 제외.
- 이 파일의 **버전과 해시를 L1b DB 메타 테이블에 기록**한다. 매핑이 바뀌면 L2가 조용히 깨지므로.

## 구현 순서

각 단계마다 검증까지 끝내고 다음으로 간다.

### 1단계 — 기반 ✅ 완료 (2026-08-01 밤, Sonnet 구현)

`layer1b.sql`(`l1b_krx_price_daily`, `l1b_dart_corp`) + `mystock/db/derive/`(`__init__.py`의 `attached_layer1a` 컨텍스트매니저 + `corporation.py` + `price.py`) + `config.py`/`connection.py`/`cli.py` 배선(`mystock-l1 l1b build [--only price,corp]`) + 테스트(`test_layer1b_derive.py`).

구현은 계획과 한 가지 개선점만 다르다: L1a↔L1b 조인을 Python으로 안 하고 **`ATTACH DATABASE`로 SQL 한 방에 `INSERT ... SELECT ... ON CONFLICT DO UPDATE`** 처리 — 계획서보다 더 깔끔해서 그대로 채택.

**검증 결과 (전부 통과, 83개 테스트 + ruff 포함)**

| 항목 | 결과 |
|---|---|
| `l1b_dart_corp` 행수 | **2,650** (예상과 정확히 일치) |
| `fiscal_month` 범위 | 전부 1~12, NULL 없음 |
| 비12월 결산 개수 | 52개 (사업 12,598 / 06·03 16씩 / 09 5 / 11 4 / 08·02 3씩 / 04·01 2씩 / 05 1). 계획서의 "130개사 근처"는 **재무제표 보유 2,940개사 기준**(과거 상장 포함)이었고, `l1b_dart_corp`은 **현재 KRX 거래 중인 2,650개사**로 범위가 좁아 52개가 맞다 — 같은 필터로 L1a를 재조회해 정확히 일치함을 확인. 계획서 추정치가 부정확했던 것이지 구현 문제 아님 |
| `induty_code` 빈 값 | 0 / 2,650 |
| 최근일 종목수 (우선주 제외 확인) | `l1b_krx_price_daily` 2,650 = `l1b_dart_corp` 2,650 (정합) |
| 타입 변환 무손실 | **전수 대조 완전 일치** — 종가 합계 139,154,653,210, 거래량 합계 4,184,978,524,258, 행수 5,961,432 모두 L1a(우선주 제외 기준)와 동일 |

**커밋 대기 중** — Sonnet 작업 결과를 아직 커밋하지 않음(사용자 확인 후 커밋 예정).

# Layer 1b 설계 계획

작성: 2026-08-01 밤. L1a 완료 직후 수립. 구현 전 단계 — 이 문서는 "무엇을 왜 그렇게 만들기로 했는가"의 근거 기록이다.

## 목적

L1a(무손실 원본) → **L1b(타입·기간·식별자가 확정된 사실)** → L2(계산만).

L1b가 하는 일은 두 가지뿐이다:
1. **불필요한 것 걷어내기** — 파생 가능한 필드, 계산에 안 쓰는 표, 비상장/우선주
2. **갭 메우기** — 기간 의미 확정, 결산월 반영, 계정명 정규화

L2가 "계산만" 하게 만드는 것이 성공 기준이다. L2에서 `if sj_div == 'CF': ...` 같은 분기가 필요하면 L1b가 일을 덜 한 것이다.

## 저장 위치

`data/db/layer1b.db` — **별도 파일**. L1a에서 언제든 재생성 가능하므로 통째로 지우고 다시 만드는 게 안전하고, L1a 오염 위험도 없다. 조인이 필요하면 `ATTACH`. 마이그레이션 없음(L1a와 같은 철학).

## 실측 근거

### 걷어낼 것

| 대상 | 실측 | 조치 |
|---|---|---|
| `dart_corp` 118,578행 | 상장사는 2,650개뿐 | 비상장 11.6만개 제외 |
| `mktcap` | 종가×상장주식수 **2,763/2,763 완전 일치** | 제거 (파생 가능) |
| `cmpprevdd_prc`, `fluc_rt` | 전일 종가에서 계산 가능 | 제거 (파생 가능) |
| `sj_div='SCE'` (자본변동표) | 573,665행 — **단일 최대** | 제외 (지표 계산에 안 씀) |
| 우선주 | 최근일 미매칭 113종목 **전수가 우선주** | 제외 |
| `account_id` 센티넬 | 150,234 / 1,746,141 (8.6%) | NULL로 정규화 |

우선주 제외는 휴리스틱이 불필요하다: **DART `stock_code`에 매칭되는 종목만 적재**하면 자동으로 걸러진다(미매칭 113개가 전부 우선주임을 전수 확인. 111개는 `…우/우B`, 나머지 2개는 `CJ4우(전환)`, `DL이앤씨2우(전환)`).

### 메울 갭

| 갭 | 실측 | L1b 조치 |
|---|---|---|
| 기간 의미 | 아래 "함정" 절 참고 | `period_months` 필수 컬럼 |
| 비12월 결산 | **130개사** (3월 47, 6월 41, 9월 11…) | `fiscal_month`로 실제 날짜 계산 |
| 계정명 난립 | 같은 `account_id`에 이름 **11~45가지** | `account_id`를 정식 키로 |
| 통화 | CNY 4,850 / USD 7,477 / JPY 1,278 / GBP 113 | `currency` 컬럼 유지 |
| CFS/OFS 중복 | 둘 다 있는 조합 176개 (전체 34,346 중) | CFS 우선, OFS 폴백 |

재무제표 보유 2,940개사 **전부 `acc_mt`(결산월) 보유** → 기간 확정 가능.

## ★ 핵심 함정: 같은 `thstrm_amount`인데 표마다 의미가 다르다

삼성전자 2025년 실측:

| 보고서 | 현금흐름표 `thstrm` | 손익 `thstrm` | 손익 `thstrm_add` |
|---|---|---|---|
| 1분기 | 16.6조 | 79.1조 | 79.1조 |
| 반기 | 33.9조 | 74.6조 | 153.7조 |
| 3분기 | 56.5조 | 86.1조 | 239.8조 |
| 사업보고서 | 85.3조 | 333.6조 | — |

- **현금흐름표**: 단조 증가 → **연초부터 누적(YTD)**. `thstrm_add`는 전 분기 **0건**(아예 안 옴)
- **손익계산서**: `thstrm`은 **해당 3개월** (79.1+74.6+86.1 = 239.8 = 3분기 누적 ✓)
- **재무상태표**: 시점 잔액

CF의 "1분기 16.6조"를 3개월치로 착각하면 계산이 전부 틀어진다. **`period_months`를 필수 컬럼으로 두어 스키마 차원에서 봉인한다.**

## 결정사항

| # | 결정 | 근거 |
|---|---|---|
| 1 | SCE 제외, BS/IS/CIS/CF만 | 573,665행인데 지표 계산에 안 씀. 필요해지면 L1a에서 재생성 |
| 2 | 우선주 제외 | 재무제표와 엮을 수 없음. 매칭 실패가 곧 필터 |
| 3 | 정정본 선택은 L1b가 담당 | L2는 계산만 해야 함 |
| 4 | **wide (주요계정 = 컬럼)** | 갭 파악이 눈에 보임. 계정은 거의 불변 |
| 5 | **당기 칸만** (전기/전전기 제외) | 과거값은 그 당시 보고서에 있음. 정정 시 불일치 위험 |
| 6 | 손익은 **3개월치(`thstrm`)만** | 분기가 독립적이라 TTM을 L2에서 바로 합산 |

결정 5의 함의: 2023년 보고서의 '전전기'로 2021년 데이터를 얻을 수 있었지만 **의도적으로 포기**한다. 같은 기간 값이 보고서마다 다르게 들어오는(정정) 혼란보다, 한 기간당 한 출처가 낫다.

결정 6의 함의: 손익은 3개월, 현금흐름은 누적이라 **두 표의 `period_months`가 서로 다르다**. 이건 버그가 아니라 원본이 그런 것이고, 그래서 컬럼으로 명시한다.

## 테이블 (`계층_소스_대상` 명명)

```
l1b_krx_price_daily    일별시세 (복사 + 타입 확정)
l1b_dart_corp          상장 보통주 기업 + 결산월
l1b_dart_filing        정기공시 + 정정
l1b_dart_fs_bs         재무상태표  — period_end만 (시점)
l1b_dart_fs_is         손익계산서  — IS+CIS 통합, period_months=3 (분기) 또는 12 (연간)
l1b_dart_fs_cf         현금흐름표  — period_months=3/6/9/12 (누적)
```

표를 나누는 이유: **BS는 시점, IS·CF는 기간**이라 필요한 기간 컬럼 자체가 다르다. 한 테이블에 두면 BS 행은 `period_start`가 영원히 NULL이 된다.

IS와 CIS를 **한 테이블로 합치는** 이유: 매출액이 **CIS에 2,380개사, IS에 177개사**로 갈려 있다(회사마다 어디 넣는지 다름). 나누면 L2가 매번 UNION해야 한다. 원래 `sj_div`는 컬럼으로 보존.

### 공통 키
```
corp_code, bsns_year, reprt_code, fs_div(CFS|OFS), currency,
source_rcept_no, has_later_correction
```

### 컬럼 후보 (커버리지는 2025 사업보고서 2,837개사 기준)

**BS** — `total_assets` 2,677 / `total_liabilities` 2,677 / `total_equity` 2,677 /
`current_assets` / `current_liabilities` / `non_current_assets` / `non_current_liabilities` /
`inventories` / `trade_receivables`

**IS** — `profit_before_tax` 2,673 / `net_income` 2,661 / `income_tax_expense` 2,607 /
`operating_profit` 2,589 / `comprehensive_income` 2,580 / `revenue` 2,557 /
`finance_income` 2,549 / `finance_costs` 2,507 / `eps` 2,438 /
`cost_of_sales` 2,315 / `gross_profit` 2,301 / `sga`

**CF** — `cfo` 2,670 / `cfi` 2,668 / `cff` 2,668 /
`cash_begin` 2,662 / `cash_end` 2,581 / `capex` 2,312

커버리지 81~94%. `eps`는 단위가 원/주(소수점 있음)라 다른 컬럼과 타입이 다름 — 주의.

## 계정 정규화 JSON

`new/mystock/reference/account_map.json`

구 패키지 `src/mystock/reference/canonical_metrics.json`에 계정 19종 어휘가 이미 있어 **출발점으로 재활용**한다. 다만 기존 `aka` 필드가 영문명과 계정코드를 쉼표로 뒤섞은 문자열(`"Assets, ifrs-full_Assets, dart_TotalAssets"`)이라 기계가 못 읽으니 배열로 정제한다:

```json
{
  "version": "1",
  "columns": {
    "total_assets": {
      "statement": "BS", "name_ko": "자산총계",
      "account_ids": ["ifrs-full_Assets"]
    },
    "operating_profit": {
      "statement": "IS", "name_ko": "영업이익",
      "account_ids": ["dart_OperatingIncomeLoss"]
    }
  }
}
```

`account_nm`은 **정규화에 쓰지 않는다** — 같은 `ifrs-full_ProfitLoss`가 "당기순이익", "VIII. 당기순이익(손실)", "Ⅶ.당기순이익(손실)", "연결당기순이익" 등 45가지로 나온다. 이름 정규화는 승산이 없고, `account_id`는 이미 90~94% 커버된다. `account_nm`은 참고용으로만 보존.

## 폴더 구조

```
new/mystock/db/storage/layer1b.sql       스키마
new/mystock/reference/account_map.json   계정 정규화 사전
new/mystock/db/derive/                   L1a → L1b (API 호출 없음, 멱등)
    period.py        ★ 순수함수: (bsns_year, reprt_code, fiscal_month) → 실제 날짜
    corporation.py
    price.py
    filing.py
    accounts.py      ★ account_id → 컬럼 매핑 후 wide 적재
```

CLI: `mystock-l1 l1b build [--only price,accounts]`

## 구현 순서

| 단계 | 내용 | 검증 |
|---|---|---|
| 1 | `layer1b.sql` + `l1b_krx_price_daily` + `l1b_dart_corp` | 행수·합계가 L1a와 일치 |
| 2 | **`period.py`** 기간 계산 순수함수 | 비12월 결산 130개사 테스트 |
| 3 | `l1b_dart_filing` | 정정 체인 |
| 4 | `account_map.json` + `l1b_dart_fs_bs/is/cf` | 계정별 커버리지가 위 표와 일치 |

2단계를 먼저 순수 함수로 못 박고 테스트를 붙인 뒤 4단계에 들어간다.

### 2단계가 까다로운 이유

`bsns_year`는 라벨일 뿐이라 실제 기간을 알려면 결산월이 필요하다:
- 12월 결산 · 2025 사업보고서 → `2025-01-01 ~ 2025-12-31`
- **3월 결산** · 2025 1분기보고서 → 회계연도가 2025-04부터라 1분기말은 **`2025-06-30`**

## 외부 리뷰 결과 반영 (2026-08-01 밤, 코덱스 gpt-5.6-sol + Z.ai glm-5.2)

두 리뷰어에게 독립적으로 설계 리뷰를 받고, 주장을 전부 L1a DB로 검증한 뒤 반영했다.

### 반영 확정 (추가/수정)

| 항목 | 근거 | 조치 |
|---|---|---|
| **`available_at` 필수** | 재무 사실에 "시장이 언제 알 수 있었나"가 없으면 과거 시점 분석에서 미래정보 누출. `dart_filing.rcept_dt`에 이미 있는데 계획에서 빠졌었음 | 모든 재무 테이블에 필수 컬럼 |
| **`induty_code` 추가** | `dart_company`에 이미 있고 **3,981개사 전수 보유**. 업종 기반 필터(금융업 제외 등)에 필수 | `l1b_dart_corp`에 추가 |
| **CFS/OFS를 보고서 단위로 고정** | 둘 다 있는 조합에서 주요계정 8,771건 비교 → **7,833건(89%) 금액 상이**. 계정별 폴백 시 한 보고서 안에 연결/별도가 섞임 | 보고서 전체 단위로 하나만 선택 |
| **NULL 의미 구분** | 재고자산 보유 2,234 / 자산 2,677 → **443개사(16.5%)가 "해당없음"**(금융회사 등). 미보고와 해당없음을 NULL 하나로 뭉개면 평균/커버리지가 왜곡 | 미보고 vs 미매핑 최소 구분 |
| **EPS 기본/희석 분리** | 단일 `eps` 컬럼은 모호 | 두 컬럼으로 |
| **`account_map.json` 버전·해시 기록** | 매핑이 바뀌면 L2가 조용히 깨짐 | DB 메타에 버전+해시 |
| **외화는 환산하지 않고 플래그** | USD 12개사·CNY 11·JPY 2·GBP 1 = **26개사뿐**. 환율 소스 도입은 과잉 | `currency_mismatch`로 계산 대상 제외 |

### 유지한 결정 — 결정 4(당기 칸만)

두 리뷰 모두 "전기/전전기를 버리면 2023년 ROE·ROA·자산회전율이 계산 불가"라며 반대했다(평균 자산 `(기초+기말)/2`에 전기 BS가 필요). 실측도 근거가 있다 — 2023 사업보고서에 2022년 비교치가 **2,625개사**, 2021년이 **2,450개사** 들어있다.

**그럼에도 결정 4를 유지한다.** 이유:
1. 반대 근거가 전부 **계산 편의** 논리인데, 사용자 방침은 "계산은 나중, 지금은 L1b 자체에 집중"이다.
2. **L1b는 L1a에서 언제든 통째로 재생성 가능**하다. 비교치를 지금 안 싣는 건 **버리는 게 아니라 미루는 것**이고, 원본은 L1a에 그대로 있다.
3. 2016~2022년 백필이 진행되면 각 기간이 자기 출처를 갖게 되어 이 논점 자체가 사라진다.

**단, 재검토 조건을 명시해둔다**: 2016~2022 백필을 하지 않기로 확정되거나, 평균 BS가 필요한 지표를 실제로 만들게 되면 이 결정을 다시 열어야 한다. 그때는 비교치를 별도 테이블(`reported_at`·출처 칸 포함)에 담는 방식이 유력하다 — 메인 테이블은 당기만 유지하므로 원래 의도와 충돌하지 않는다.

### L1a 백로그로 이관 (L1b가 고칠 수 없음)

- **코퍼레이트 액션 / 조정주가** — 실측: 삼성전자 2018-05-03 종가 `2,650,000원`/`128,386,494주` → 05-04 `51,900원`/`6,419,324,700주` (50:1 액면분할). 조정 없이 수익률을 계산하면 **-98% 폭락**으로 보인다. 다만 **L1a에 데이터 자체가 없어** 새 수집이 필요하다. 백테스트·모멘텀·변동성 지표를 만들 때 반드시 선행되어야 함. **현재 범위(현재 시점 스크리닝)에서는 블로커 아님.**
- **배당 / 감사의견 / 자기주식** — L1a에 없음. 지표 범위를 정한 뒤 수집 여부 결정.

### 기각한 지적 (실측으로 반박)

- **"단위(천원/백만원) 스케일 미처리로 silent bug"** (Z.ai가 최우선으로 꼽음) — `fnlttSinglAcntAll`는 **절대 원 단위**로 반환한다. 삼성전자 매출 `333,605,938,000,000`(333.6조), 자산총계 범위 3천만~797조로 자연스럽다. `layer1a.sql`에도 `currency ... not a scale unit`이라고 이미 적혀 있다. 다른 DART 경로(XBRL 원본/대량다운로드)와 혼동한 것으로 보임.
- **"과거 시가총액 복원 불가"** — `list_shrs`가 **6,267,888행 전부** 채워져 있어 이미 해결된 문제.

### 정정본에 대한 코덱스 지적 (수용)

"L1b가 최신 정정본을 **선택**한다"는 표현은 과하다. L1a에 판별 정보가 없으므로(다중 `rcept_no` 조합 0건) 할 수 있는 건 `correction_state = clean | possibly_stale` **판정**까지다. 확정하려면 정정공시 원문/XBRL을 별도 수집해야 한다. 계획의 `has_later_correction` 플래그가 정직한 한계선이 맞다.

## 미결정 / 주의

- `sga`(판관비) 커버리지 미확인 — 4단계에서 확인 후 컬럼 포함 여부 결정
- `eps` 단위가 원/주라 정수 아님 — 타입 별도 처리 필요
- 재무제표는 **2023~2026년만** 보유(사용자가 매일 수동 백필 중). L1b도 그 범위만 채워짐
- `has_later_correction` 플래그는 "정정공시가 나중에 있다"만 알려줄 뿐, 우리 값이 정정 전인지 후인지는 **알 수 없다**(DART API가 정정 후에도 같은 `rcept_no` 반환 — HANDOFF.md 참고)

 succeeded in 0ms:
"""Derive periodic filing facts from L1a's immutable filing list."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from mystock.db.derive import attached_layer1a
from mystock.db.ingestion.dart.client import classify_periodic_report, normalize_report_name

_CORRECTION_RE = re.compile(r"^\[([^\]]+)\]")
_CORRECTION_KINDS = {"기재정정", "첨부정정", "첨부추가", "정정명령부과"}


def _date_iso(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip()
    if len(value) == 8 and value.isdigit():
        return f"{value[:4]}-{value[4:6]}-{value[6:8]}"
    raise ValueError(f"invalid DART receipt date: {value!r}")


def _classify(report_nm: str | None) -> tuple[str, str, int, str | None] | None:
    canonical, had_prefix = normalize_report_name(report_nm or "")
    classified = classify_periodic_report(canonical)
    if classified is None:
        # Keep the existing classifier's contract: unknown report suffixes
        # are not periodic financial filings and are excluded, not guessed.
        return None
    reprt_code, bsns_year = classified
    match = _CORRECTION_RE.match((report_nm or "").strip())
    kind = match.group(1) if match and match.group(1) in _CORRECTION_KINDS else None
    return bsns_year, reprt_code, int(had_prefix), kind


def derive_filing(l1b_conn: sqlite3.Connection, layer1a_db_path: Path | str) -> int:
    """Rebuild ``l1b_dart_filing`` with only periodic reports.

    Non-periodic disclosures are intentionally omitted.  Correction prefixes
    are classified using the existing DART client helpers, preserving all four
    supported correction kinds.
    """
    with attached_layer1a(l1b_conn, layer1a_db_path), l1b_conn:
        rows = l1b_conn.execute(
            "SELECT rcept_no, corp_code, report_nm, rcept_dt FROM l1a.dart_filing"
        ).fetchall()
        l1b_conn.execute("DELETE FROM l1b_dart_filing")
        inserted = 0
        for row in rows:
            classified = _classify(row["report_nm"])
            if classified is None:
                continue
            if not row["rcept_no"] or not row["corp_code"]:
                raise ValueError(
                    f"periodic filing is missing required identity: "
                    f"rcept_no={row['rcept_no']!r}, corp_code={row['corp_code']!r}, "
                    f"report_nm={row['report_nm']!r}"
                )
            year, code, corrected, kind = classified
            l1b_conn.execute(
                """INSERT INTO l1b_dart_filing
                   (rcept_no, corp_code, bsns_year, reprt_code, rcept_date,
                    is_correction, correction_kind)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (row["rcept_no"], row["corp_code"], year, code,
                 _date_iso(row["rcept_dt"]), corrected, kind),
            )
            inserted += 1
        return inserted
"""Derive wide L1b financial statements from L1a account rows.

Only ``account_id`` participates in mapping.  The first ID in
``account_map.json`` wins; equal-priority rows with different values are
recorded in ``mapping_conflicts_json`` instead of being silently overwritten.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from mystock.db.derive import attached_layer1a
from mystock.db.derive.period import period_end, period_months, period_start

_ROOT = Path(__file__).resolve().parents[2]
_MAP_PATH = _ROOT / "reference" / "account_map.json"

_BS_COLUMNS = (
    "total_assets", "total_liabilities", "total_equity", "current_assets",
    "current_liabilities", "non_current_assets", "non_current_liabilities",
    "inventories", "trade_receivables",
)
_IS_COLUMNS = (
    "profit_before_tax", "net_income", "income_tax_expense", "operating_profit",
    "comprehensive_income", "revenue", "finance_income", "finance_costs",
    "eps_basic", "eps_diluted", "cost_of_sales", "gross_profit", "sga",
)
_CF_COLUMNS = ("cfo", "cfi", "cff", "cash_begin", "cash_end", "capex")
def _load_map(path: Path = _MAP_PATH) -> tuple[dict[str, Any], str, str]:
    raw = path.read_bytes()
    obj = json.loads(raw)
    version = str(obj.get("version", ""))
    columns = obj.get("columns")
    if not version or not isinstance(columns, dict):
        raise ValueError("account_map.json must contain version and columns")
    for name, spec in columns.items():
        if not isinstance(spec, dict) or not isinstance(spec.get("account_ids"), list):
            raise ValueError(f"invalid account map entry: {name}")
    return obj, version, hashlib.sha256(raw).hexdigest()


def _amount(value: str | None, *, decimal: bool = False) -> int | float | None:
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if not text or text in {"-", "—"}:
        return None
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    try:
        number = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"invalid numeric amount: {value!r}") from None
    if decimal:
        return float(number)
    if number != number.to_integral_value():
        raise ValueError(f"fractional amount is not valid for integer field: {value!r}")
    return int(number)


def _iso_date(value: str | None) -> str | None:
    if value and len(value) == 8 and value.isdigit():
        return f"{value[:4]}-{value[4:6]}-{value[6:8]}"
    return value or None


def _ord(row: sqlite3.Row) -> tuple[int, int]:
    try:
        return (0, int(row["ord"]))
    except (TypeError, ValueError):
        return (1, 0)


def _mapped(
    rows: list[sqlite3.Row], name: str, spec: dict[str, Any]
) -> tuple[Any, str | None, list[Any]]:
    ids = [
        str(value)
        for value in spec["account_ids"]
        if value and value != "-표준계정코드 미사용-"
    ]
    candidates = [row for row in rows if row["account_id"] in ids]
    if not candidates:
        return None, None, []
    # account-ID priority is authoritative; IS is preferred over CIS only as a
    # deterministic tie-break when both divisions expose the same ID.
    candidates.sort(
        key=lambda row: (
            ids.index(row["account_id"]),
            0 if row["sj_div"] == "IS" else 1,
            _ord(row),
            row["response_pos"],
        )
    )
    first = candidates[0]
    decimal = name in {"eps_basic", "eps_diluted"}
    try:
        value = _amount(first["thstrm_amount"], decimal=decimal)
    except ValueError as exc:
        raise ValueError(
            "invalid thstrm_amount for "
            f"account_id={first['account_id']!r}, corp_code={first['corp_code']!r}, "
            f"bsns_year={first['bsns_year']!r}, reprt_code={first['reprt_code']!r}"
        ) from exc
    same_priority = [r for r in candidates if r["account_id"] == first["account_id"]]
    values = []
    for row in same_priority:
        try:
            parsed = _amount(row["thstrm_amount"], decimal=decimal)
        except ValueError as exc:
            raise ValueError(
                "invalid thstrm_amount for "
                f"account_id={row['account_id']!r}, corp_code={row['corp_code']!r}, "
                f"bsns_year={row['bsns_year']!r}, reprt_code={row['reprt_code']!r}"
            ) from exc
        if parsed not in values:
            values.append(parsed)
    conflict = values if len(values) > 1 else []
    return value, first["sj_div"], conflict


def _available_metadata(conn: sqlite3.Connection) -> dict[str, tuple[str | None, int]]:
    rows = conn.execute(
        "SELECT rcept_no, corp_code, bsns_year, reprt_code, rcept_date, "
        "is_correction FROM l1b_dart_filing"
    ).fetchall()
    grouped: dict[tuple[str, str, str], list[sqlite3.Row]] = {}
    for row in rows:
        grouped.setdefault((row["corp_code"], row["bsns_year"], row["reprt_code"]), []).append(row)
    out: dict[str, tuple[str | None, int]] = {}
    for group in grouped.values():
        corrections = [r for r in group if r["is_correction"]]
        for row in group:
            available = row["rcept_date"]
            later = any(
                (c["rcept_date"], c["rcept_no"]) > (available, row["rcept_no"])
                for c in corrections
                if c["rcept_date"] is not None and available is not None
            )
            out[row["rcept_no"]] = (available, int(later))
    return out


def _derive_one(
    conn: sqlite3.Connection,
    rows: list[sqlite3.Row],
    mapping: dict[str, Any],
    filing_meta: dict[str, tuple[str | None, int]],
    table: str,
    columns: tuple[str, ...],
    statement: str,
) -> int:
    if not rows:
        return 0
    first = rows[0]
    fiscal_month = first["fiscal_month"]
    if fiscal_month is None:
        corp = conn.execute(
            "SELECT fiscal_month FROM l1b_dart_corp WHERE corp_code = ?",
            (first["corp_code"],),
        ).fetchone()
        fiscal_month = corp["fiscal_month"] if corp else None
    if fiscal_month is None:
        raise ValueError(
            "missing fiscal month for financial facts: "
            f"corp_code={first['corp_code']!r}, bsns_year={first['bsns_year']!r}, "
            f"reprt_code={first['reprt_code']!r}, fs_div={first['fs_div']!r}"
        )
    end = period_end(first["bsns_year"], first["reprt_code"], int(fiscal_month))
    months = period_months(statement, first["reprt_code"])
    start = period_start(end, months)
    missing_receipt = [r["response_pos"] for r in rows if not r["rcept_no"]]
    if missing_receipt:
        raise ValueError(
            "financial row missing source receipt: "
            f"corp_code={first['corp_code']!r}, bsns_year={first['bsns_year']!r}, "
            f"reprt_code={first['reprt_code']!r}, fs_div={first['fs_div']!r}, "
            f"response_pos={missing_receipt!r}"
        )
    receipts = {r["rcept_no"] for r in rows}
    if len(receipts) != 1:
        raise ValueError(
            "conflicting source receipts for financial facts: "
            f"corp_code={first['corp_code']!r}, bsns_year={first['bsns_year']!r}, "
            f"reprt_code={first['reprt_code']!r}, fs_div={first['fs_div']!r}, "
            f"receipts={sorted(receipts)!r}"
        )
    source = rows[0]["rcept_no"]
    available, later = filing_meta.get(source, (None, 0))
    values: dict[str, Any] = {}
    conflicts: dict[str, Any] = {}
    chosen_div = statement
    for name in columns:
        spec = mapping["columns"].get(name)
        if not spec:
            raise ValueError(f"account map is missing required column: {name}")
        value, sj_div, conflict = _mapped(rows, name, spec)
        values[name] = value
        if statement == "IS" and sj_div:
            chosen_div = sj_div
        if conflict:
            raise ValueError(
                f"conflicting values for {name} at "
                f"corp_code={first['corp_code']!r}, bsns_year={first['bsns_year']!r}, "
                f"reprt_code={first['reprt_code']!r}, fs_div={first['fs_div']!r}: {conflict!r}"
            )
    currencies = [r["currency"].strip() for r in rows if r["currency"] and r["currency"].strip()]
    currency = currencies[0] if currencies else None
    if len(set(currencies)) > 1:
        raise ValueError(
            f"conflicting currencies at corp_code={first['corp_code']!r}, "
            f"bsns_year={first['bsns_year']!r}, reprt_code={first['reprt_code']!r}: "
            f"{sorted(set(currencies))!r}"
        )
    row_values: list[Any] = [
        first["corp_code"], first["bsns_year"], first["reprt_code"], first["fs_div"]
    ]
    if statement == "IS":
        row_values.append(chosen_div)
    row_values.extend([end.isoformat(), start.isoformat() if start else None, months, currency])
    row_values.extend(values.get(name) for name in columns)
    row_values.extend(
        [
            source,
            available,
            later,
            json.dumps(conflicts, ensure_ascii=False, sort_keys=True)
            if conflicts
            else None,
        ]
    )
    placeholders = ",".join("?" for _ in row_values)
    names = ["corp_code", "bsns_year", "reprt_code", "fs_div"]
    if statement == "IS":
        names.append("sj_div")
    names.extend(
        [
            "period_end", "period_start", "period_months", "currency", *columns,
            "source_rcept_no", "available_at", "has_later_correction",
            "mapping_conflicts_json",
        ]
    )
    conn.execute(
        f"INSERT OR REPLACE INTO {table} ({','.join(names)}) VALUES ({placeholders})",
        row_values,
    )
    return 1


def derive_accounts(
    l1b_conn: sqlite3.Connection,
    layer1a_db_path: Path | str,
    account_map_path: Path | str | None = None,
) -> int:
    """Build wide BS/IS/CF facts and record account-map version/hash."""

hook: PostToolUse
hook: PostToolUse
hook: PostToolUse
exec
/bin/zsh -lc "sed -n '1,280p' src/mystock/compute/definitions.py; sed -n '1,360p' src/mystock/compute/terms.py; sed -n '1,280p' src/mystock/domain/facts.py" in /Users/planee/Automation/mystock
 succeeded in 0ms:
"""Shared formula shapes built on the term-resolution engine in compute/terms.py.

Each per-indicator module under compute/l2a/formula/ (and, later,
compute/l2b/) instantiates exactly one of these five dataclasses with its own
code/terms; the shapes themselves are the semantics engine and are never
duplicated in the indicator modules:

- RatioDefinition: numerator term / denominator term (zero/negative
  denominator policy, optional financial-sector not_applicable gate).
- GrowthDefinition: YoY growth of an annual flow.
- CagrDefinition: compound annual growth rate of an annual flow over N years.
- CashLevelDefinition: latest annual cash-flow level, passed through as-is
  (not a ratio).
- ValuationDefinition: latest market cap / latest annual denominator
  (CURRENT point-in-time only; DELIBERATELY different zero/negative
  denominator policy from ordinary ratios - see the class docstring).

Term evaluation, prior-period lookup, duration compatibility, and
IndicatorResult assembly all come from compute/terms.py; this module adds no
new resolution semantics of its own.

No DB, network, clock, or file IO anywhere in this module.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from mystock.compute.account_mapping import CanonicalMetric
from mystock.compute.context import IndicatorContext, IndicatorResult, MetricObservation
from mystock.compute.terms import (
    BASIS_ANNUAL,
    CAGR_GAP_MARGIN_DAYS,
    FORMULA_SET_VERSION,
    LAYER_L2A,
    PRIOR_GAP_MAX_DAYS,
    PRIOR_GAP_MIN_DAYS,
    REASON_CONFLICTING_VALUES,
    REASON_INCOMPATIBLE_DURATION,
    REASON_INVALID_MARKET_CAP,
    REASON_MISSING_MARKET_DATA,
    REASON_MISSING_METRIC,
    REASON_MISSING_PRIOR_PERIOD,
    REASON_NEGATIVE_DENOMINATOR,
    REASON_NEGATIVE_FLOW_VALUE,
    REASON_NOT_APPLICABLE_SECTOR,
    REASON_ZERO_DENOMINATOR,
    UNIT_RATIO,
    IndicatorLayer,
    Term,
    annual_flows,
    build_result,
    durations_compatible,
    end_at_gap,
    eval_term,
    pick,
)
from mystock.domain.identifiers import IndicatorStatus
from mystock.reference.sectors import classify_sector


@dataclass(frozen=True)
class RatioDefinition:
    """Ratio indicator: code = numerator term / denominator term."""

    code: str
    numerator: Term
    denominator: Term
    financial_applicable: bool = True
    version: str = FORMULA_SET_VERSION
    layer: IndicatorLayer = LAYER_L2A

    @property
    def terms(self) -> tuple[Term, ...]:
        return (self.numerator, self.denominator)

    def compute(self, context: IndicatorContext) -> IndicatorResult:
        if (
            not self.financial_applicable
            and classify_sector(context.industry_code) == "financial"
        ):
            return self._result(context, None, "not_applicable", REASON_NOT_APPLICABLE_SECTOR, ())

        numerator = eval_term(context, self.numerator)
        if numerator.status != "ok":
            return self._result(
                context, None, numerator.status, numerator.reason_code, numerator.evidence
            )
        denominator = eval_term(context, self.denominator)
        if denominator.status != "ok":
            return self._result(
                context, None, denominator.status, denominator.reason_code, denominator.evidence
            )
        evidence = numerator.evidence + denominator.evidence
        assert numerator.value is not None and denominator.value is not None  # status == "ok"
        if denominator.value == 0:
            return self._result(context, None, "missing", REASON_ZERO_DENOMINATOR, evidence)
        if denominator.value < 0:
            return self._result(
                context, None, "invalid_input", REASON_NEGATIVE_DENOMINATOR, evidence
            )
        return self._result(context, numerator.value / denominator.value, "ok", None, evidence)

    def _result(
        self,
        context: IndicatorContext,
        value: Decimal | None,
        status: IndicatorStatus,
        reason_code: str | None,
        evidence: tuple[MetricObservation, ...],
    ) -> IndicatorResult:
        return IndicatorResult(
            subject=context.subject,
            code=self.code,
            formula_version=self.version,
            effective_date=self._effective_date(context, evidence),
            basis=BASIS_ANNUAL,
            value=value,
            unit=UNIT_RATIO,
            status=status,
            reason_code=reason_code,
            evidence_ids=tuple(sorted({o.receipt_no for o in evidence})),
        )

    def _effective_date(
        self, context: IndicatorContext, evidence: tuple[MetricObservation, ...]
    ) -> date:
        """Fiscal year end the value describes; snapshot date if unknowable."""
        if evidence:
            return max(o.period_end for o in evidence)
        relevant = [
            o
            for o in context.metrics
            if o.metric in (self.numerator.metric, self.denominator.metric)
        ]
        if relevant:
            return max(o.period_end for o in relevant)
        return context.snapshot.available_as_of.date()


@dataclass(frozen=True)
class GrowthDefinition:
    """YoY growth of an annual flow: (current - prior) / prior.

    prior = the annual flow whose period end is 300-400 days before the
    current end (the same annual period one year earlier; quarter/half-year
    ends can never land in that window, and a fiscal-month change pushes the
    previous end outside it -> missing/missing_prior_period). Duration
    compatibility: both periods must be full-year durations within
    DURATION_TOLERANCE_DAYS of each other - a short/long transition period
    (fiscal-month change) -> missing/incompatible_duration, never a naive
    comparison. prior == 0 -> missing/zero_denominator; prior < 0 ->
    invalid_input/negative_denominator (growth against a loss-making base
    flips the sign and is not meaningful).
    """

    code: str
    metric: CanonicalMetric
    version: str = FORMULA_SET_VERSION
    layer: IndicatorLayer = LAYER_L2A

    @property
    def terms(self) -> tuple[Term, ...]:
        return (Term(self.metric, "flow_annual"),)

    def compute(self, context: IndicatorContext) -> IndicatorResult:
        def result(
            value: Decimal | None,
            status: IndicatorStatus,
            reason_code: str | None,
            evidence: tuple[MetricObservation, ...] = (),
        ) -> IndicatorResult:
            return build_result(
                context,
                code=self.code,
                version=self.version,
                value=value,
                unit=UNIT_RATIO,
                status=status,
                reason_code=reason_code,
                evidence=evidence,
                metrics=(self.metric,),
            )

        flows = annual_flows(context, self.metric)
        if not flows:
            return result(None, "missing", REASON_MISSING_METRIC)
        current, reason = pick(flows, max(o.period_end for o in flows))
        if current is None:
            return result(None, "invalid_input", reason)
        prior_end = end_at_gap(flows, current.period_end, PRIOR_GAP_MIN_DAYS, PRIOR_GAP_MAX_DAYS)
        if prior_end is None:
            return result(None, "missing", REASON_MISSING_PRIOR_PERIOD, (current,))
        prior, reason = pick(flows, prior_end)
        if prior is None:
            return result(None, "invalid_input", reason, (current,))
        evidence = (prior, current)
        if not durations_compatible(current, prior):
            return result(None, "missing", REASON_INCOMPATIBLE_DURATION, evidence)
        if prior.value == 0:
            return result(None, "missing", REASON_ZERO_DENOMINATOR, evidence)
        if prior.value < 0:
            return result(None, "invalid_input", REASON_NEGATIVE_DENOMINATOR, evidence)
        return result((current.value - prior.value) / prior.value, "ok", None, evidence)


@dataclass(frozen=True)
class CagrDefinition:
    """Compound annual growth rate: (current / base) ** (1 / years) - 1.

    base = the annual flow ~years*365 days before the current end (window of
    CAGR_GAP_MARGIN_DAYS; adjacent-year flows can never intrude). Same
    duration-compatibility rule as YoY. base == 0 -> missing/zero_denominator,
    base < 0 -> invalid_input/negative_denominator, current < 0 ->
    invalid_input/negative_flow_value (a negative flow such as negative
    revenue is malformed AND would make the fractional power undefined - it
    must never reach Decimal.__pow__ as decimal.InvalidOperation).
    current == 0 yields exactly -1 (total decline), which is well-defined.
    """

    code: str
    metric: CanonicalMetric
    years: int
    version: str = FORMULA_SET_VERSION
    layer: IndicatorLayer = LAYER_L2A

    @property
    def terms(self) -> tuple[Term, ...]:
        return (Term(self.metric, "flow_annual"),)

    def compute(self, context: IndicatorContext) -> IndicatorResult:
        def result(
            value: Decimal | None,
            status: IndicatorStatus,
            reason_code: str | None,
            evidence: tuple[MetricObservation, ...] = (),
        ) -> IndicatorResult:
            return build_result(
                context,
                code=self.code,
                version=self.version,
                value=value,
                unit=UNIT_RATIO,
                status=status,
                reason_code=reason_code,
                evidence=evidence,
                metrics=(self.metric,),
            )

        flows = annual_flows(context, self.metric)
        if not flows:
            return result(None, "missing", REASON_MISSING_METRIC)
        current, reason = pick(flows, max(o.period_end for o in flows))
        if current is None:
            return result(None, "invalid_input", reason)
        base_end = end_at_gap(
            flows,
            current.period_end,
            self.years * 365 - CAGR_GAP_MARGIN_DAYS,
            self.years * 365 + CAGR_GAP_MARGIN_DAYS,
        )
        if base_end is None:
            return result(None, "missing", REASON_MISSING_PRIOR_PERIOD, (current,))
        base, reason = pick(flows, base_end)
        if base is None:
            return result(None, "invalid_input", reason, (current,))
        evidence = (base, current)
        if not durations_compatible(current, base):
            return result(None, "missing", REASON_INCOMPATIBLE_DURATION, evidence)
        if base.value == 0:
            return result(None, "missing", REASON_ZERO_DENOMINATOR, evidence)
        if base.value < 0:
            return result(None, "invalid_input", REASON_NEGATIVE_DENOMINATOR, evidence)
        if current.value < 0:
            return result(None, "invalid_input", REASON_NEGATIVE_FLOW_VALUE, evidence)
        ratio = current.value / base.value
        return result(ratio ** (Decimal(1) / self.years) - 1, "ok", None, evidence)


@dataclass(frozen=True)
"""Shared term-resolution semantics engine for all indicator modules.

The per-indicator modules under compute/l2a/formula/ (and, later, compute/l2b/)
contain ONLY each indicator's own formula wiring (which canonical metrics,
with which period semantics); everything about HOW a term is resolved against
snapshot-selected observations lives here, exactly once:

- term kinds: flow_annual (income/cash-flow annual columns), instant_current
  (latest balance-sheet instant), instant_average ((prior annual end +
  current annual end) / 2, prior end = the instant 300-400 days before the
  current end, so quarter ~92d / half-year ~184d instants can never qualify);
- prior-period lookup windows (YoY 300-400d, CAGR years*365 +- 45d) and
  full-year duration compatibility (+-3 days; unknown duration fails closed);
- the zero/missing policy: missing is never coerced to zero, denominator 0 ->
  missing/zero_denominator, negative denominator -> invalid_input/
  negative_denominator (valuation multiples deliberately map BOTH to missing
  - negative earnings/equity are legitimate economic states);
- the status taxonomy (ok/missing/invalid_input/not_applicable) and stable
  reason codes persisted in l2_indicator_value.reason_code;
- IndicatorResult assembly with the provenance doctrine (evidence receipt
  ids, effective_date fallback chain).

The five *Definition formula shapes built on top of this engine (Ratio,
Growth, Cagr, CashLevel, Valuation) live in compute/definitions.py.

No DB, network, clock, or file IO anywhere in this module.

Conventions:
- Values are dimensionless fractions (unit "ratio"): 0.15 means 15%.
- Two observations claiming different values for one metric and period end
  -> invalid_input/conflicting_values; never a silent pick.
- sector=financial (KSIC 64-66) -> debt_to_equity_ratio, current_ratio and
  interest_coverage_ratio are not_applicable (dedicated definitions are v2).
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final, Literal

from mystock.compute.account_mapping import CanonicalMetric
from mystock.compute.context import (
    IndicatorContext,
    IndicatorResult,
    MetricObservation,
)
from mystock.domain.identifiers import IndicatorStatus

FORMULA_SET_VERSION: Final = "1"
BASIS_ANNUAL: Final = "annual"
UNIT_RATIO: Final = "ratio"
UNIT_SCORE: Final = "score"
UNIT_BOOLEAN: Final = "boolean"

# L2a/L2b split by input source, not by formula family:
# - "l2a": first-order indicators derived from L1b facts (financial statements
#   AND market observations already normalized into L1b — including price_to_*).
# - "l2b": second-order / non-L1b inputs (derivatives of L2 indicators, external
#   series, etc.). Empty in v1; reserved package under compute/l2b/.
IndicatorLayer = Literal["l2a", "l2b"]
LAYER_L2A: Final[IndicatorLayer] = "l2a"
LAYER_L2B: Final[IndicatorLayer] = "l2b"

# Stable reason codes persisted in l2_indicator_value.reason_code.
REASON_MISSING_METRIC: Final = "missing_metric"
REASON_MISSING_PRIOR_PERIOD: Final = "missing_prior_period"
REASON_ZERO_DENOMINATOR: Final = "zero_denominator"
REASON_NEGATIVE_DENOMINATOR: Final = "negative_denominator"
REASON_CONFLICTING_VALUES: Final = "conflicting_values"
REASON_NOT_APPLICABLE_SECTOR: Final = "not_applicable_sector"
REASON_INCOMPATIBLE_DURATION: Final = "incompatible_duration"
REASON_MISSING_MARKET_DATA: Final = "missing_market_data"
REASON_INVALID_MARKET_CAP: Final = "invalid_market_cap"
REASON_NEGATIVE_FLOW_VALUE: Final = "negative_flow_value"

# A fiscal year is 365/366 days; this window tolerates fiscal-month changes
# while excluding quarterly (~92d) and semiannual (~184d) instants.
PRIOR_GAP_MIN_DAYS: Final = 300
PRIOR_GAP_MAX_DAYS: Final = 400

# YoY/CAGR compare full-year periods only: a leap year shifts a fiscal-year
# duration by one day; anything more is a fiscal-month change (transition
# period) and makes the comparison invalid.
DURATION_TOLERANCE_DAYS: Final = 3
# An N-year span is N*365 plus at most one leap day per 4 years; +-45 days
# tolerates fiscal-month shifts while keeping adjacent-year flows (gaps of
# ~365/730 days) far outside the window.
CAGR_GAP_MARGIN_DAYS: Final = 45

TermKind = Literal["flow_annual", "instant_current", "instant_average"]


@dataclass(frozen=True)
class Term:
    """One input term: which canonical metric, and how to pick its value."""

    metric: CanonicalMetric
    kind: TermKind


@dataclass(frozen=True)
class TermValue:
    """Outcome of evaluating a term: a value + evidence, or a non-ok status."""

    value: Decimal | None
    status: IndicatorStatus
    reason_code: str | None
    evidence: tuple[MetricObservation, ...]


def pick(
    observations: tuple[MetricObservation, ...], period_end: date
) -> tuple[MetricObservation | None, str | None]:
    """Pick the observation at ``period_end``; conflict on differing values."""
    at_date = [o for o in observations if o.period_end == period_end]
    if not at_date:
        return None, None
    if len({o.value for o in at_date}) > 1:
        return None, REASON_CONFLICTING_VALUES
    return at_date[0], None


def eval_term(context: IndicatorContext, term: Term) -> TermValue:
    """Resolve one term against the context's metric observations."""
    semantics = "annual" if term.kind == "flow_annual" else "instant"
    observations = tuple(
        o for o in context.metrics if o.metric == term.metric and o.value_semantics == semantics
    )
    if not observations:
        return TermValue(None, "missing", REASON_MISSING_METRIC, ())
    current_end = max(o.period_end for o in observations)
    current, reason = pick(observations, current_end)
    if current is None:
        return TermValue(None, "invalid_input", reason, ())
    if term.kind != "instant_average":
        return TermValue(current.value, "ok", None, (current,))

    prior_ends = {
        o.period_end
        for o in observations
        if PRIOR_GAP_MIN_DAYS <= (current_end - o.period_end).days <= PRIOR_GAP_MAX_DAYS
    }
    if not prior_ends:
        # Prior annual end balance is required for the average; never assume
        # the current balance stands alone, never substitute zero.
        return TermValue(None, "missing", REASON_MISSING_PRIOR_PERIOD, (current,))
    prior, reason = pick(observations, max(prior_ends))
    if prior is None:
        return TermValue(None, "invalid_input", reason, (current,))
    average = (prior.value + current.value) / 2  # exact in Decimal (halving)
    return TermValue(average, "ok", None, (prior, current))


def annual_flows(
    context: IndicatorContext, metric: CanonicalMetric
) -> tuple[MetricObservation, ...]:
    """All annual flow observations of one metric (quarter/ytd never used)."""
    return tuple(
        o for o in context.metrics if o.metric == metric and o.value_semantics == "annual"
    )


def end_at_gap(
    observations: tuple[MetricObservation, ...],
    current_end: date,
    min_gap_days: int,
    max_gap_days: int,
) -> date | None:
    """Latest period end in [min_gap, max_gap] days before ``current_end``."""
    ends = {
        o.period_end
        for o in observations
        if min_gap_days <= (current_end - o.period_end).days <= max_gap_days
    }
    return max(ends) if ends else None


def duration_days(observation: MetricObservation) -> int | None:
    if observation.period_start is None:
        return None
    return (observation.period_end - observation.period_start).days


def durations_compatible(current: MetricObservation, prior: MetricObservation) -> bool:
    """Both periods full-year within tolerance; unknown duration fails closed."""
    current_days = duration_days(current)
    prior_days = duration_days(prior)
    if current_days is None or prior_days is None:
        # Cannot prove full-year comparability -> treat as incompatible.
        return False
    return abs(current_days - prior_days) <= DURATION_TOLERANCE_DAYS


def build_result(
    context: IndicatorContext,
    *,
    code: str,
    version: str,
    value: Decimal | None,
    unit: str,
    status: IndicatorStatus,
    reason_code: str | None,
    evidence: tuple[MetricObservation, ...] = (),
    evidence_ids: tuple[str, ...] | None = None,
    metrics: tuple[CanonicalMetric, ...] = (),
    effective_date: date | None = None,
) -> IndicatorResult:
    """Assemble an IndicatorResult with the shared provenance doctrine.

    ``evidence_ids`` default to the distinct receipt numbers of ``evidence``;
    Piotroski items pass pre-collected receipt ids instead. ``effective_date``
    defaults to the latest evidence period end, then the latest period end of
    ``metrics``, then the snapshot date.
    """
    if evidence_ids is None:
        evidence_ids = tuple(sorted({o.receipt_no for o in evidence}))
    if effective_date is None:
        if evidence:
            effective_date = max(o.period_end for o in evidence)
        else:
            relevant = [o for o in context.metrics if o.metric in metrics]
            effective_date = (
                max(o.period_end for o in relevant)
                if relevant
                else context.snapshot.available_as_of.date()
            )
    return IndicatorResult(
        subject=context.subject,
        code=code,
        formula_version=version,
        effective_date=effective_date,
        basis=BASIS_ANNUAL,
        value=value,
        unit=unit,
        status=status,
        reason_code=reason_code,
        evidence_ids=evidence_ids,
    )


__all__ = [
    "CAGR_GAP_MARGIN_DAYS",
    "DURATION_TOLERANCE_DAYS",
    "PRIOR_GAP_MAX_DAYS",
    "PRIOR_GAP_MIN_DAYS",
    "BASIS_ANNUAL",
    "FORMULA_SET_VERSION",
    "UNIT_BOOLEAN",
    "UNIT_RATIO",
    "UNIT_SCORE",
    "Term",
    "TermValue",
    "annual_flows",
    "build_result",
    "durations_compatible",
    "end_at_gap",
    "eval_term",
    "pick",
]
"""Canonical domain records shared across layers (design-advisory section 6).

Frozen dataclasses (not pydantic models): these are internal records created by
ingestion normalization and consumed by compute/screening. Amounts are
Decimal, never float; missing values stay None and are never coerced to zero.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from mystock.domain.identifiers import (
    CorporationId,
    ReportCode,
    SecurityId,
    StatementScope,
    ValueSemantics,
)


@dataclass(frozen=True)
class FinancialFact:
    """One normalized account value from a DART financial statement.

    ``amount`` is canonical: parsed from ``source_value_text`` and scaled by
    ``unit_multiplier`` (DART reports amounts in 원/천원/백만원). The raw text is
    kept for audit; comparatives (전기/전전기 columns) are separate facts with
    ``period_role="comparative"``.
    """

    corporation_id: CorporationId
    receipt_no: str  # filing rcept_no: revision token + provenance
    report_code: ReportCode
    business_year: int
    statement_scope: StatementScope
    statement_kind: str  # sj_div: BS / IS / CIS / CF / SCE
    source_account_id: str | None  # 표준계정코드; None for "-표준계정코드 미사용-"
    account_name: str
    account_detail: str | None
    value_semantics: ValueSemantics
    period_role: str  # "current" (당기) or "comparative" (전기/전전기)
    period_start: date | None  # None for instant (balance sheet) facts
    period_end: date
    amount: Decimal
    currency: str
    unit_multiplier: int
    source_value_text: str | None  # raw text as received (commas/blanks intact)


@dataclass(frozen=True)
class MarketPoint:
    """One end-of-day price observation for a security (from l1b_price_daily).

    ``close`` is always present; ``market_cap``/``listed_shares`` are None when
    the underlying row lacks them.
    """

    security_id: SecurityId
    trade_date: date
    close: Decimal
    market_cap: Decimal | None
    listed_shares: Decimal | None
    currency: str = "KRW"


@dataclass(frozen=True)
class CorporationProfile:
    """Company overview from DART company.json (one row per corporation)."""

    corporation_id: CorporationId
    corp_code: str  # DART 8-char corporation code
    name: str
    corp_class: str | None  # corp_cls: Y=KOSPI, K=KOSDAQ, E=기타, N=비상장
    industry_code: str | None  # induty_code (KSIC); 64-66 = financial sector
    fiscal_month: int | None  # acc_mt (결산월)

hook: PostToolUse
hook: PostToolUse Completed
hook: PostToolUse Completed
hook: PostToolUse Completed
hook: PostToolUse Completed
codex
아래 권고는 제시된 실측값과 현재 `new/mystock` 구현을 기준으로 한 보수적 v1 설계입니다. 특히 현재 `new/mystock/db/derive/accounts.py`는 EPS를 `float`로 파싱하므로, 결정 3과 직접 충돌합니다.

## A. 연율화 규칙

### 1. 권고 설계

지표 레지스트리에 다음 필드를 추가합니다.

```json
{
  "code": "return_on_equity",
  "period_policy": "annual_only",
  "flow_semantics": "annual",
  "annualization_mode": "none",
  "period_alignment": "same_period_end",
  "stock_policy": "average_prior_annual",
  "interim_result": "not_applicable"
}
```

필드 의미는 다음과 같습니다.

- `period_policy`: `annual_only | same_period | ttm_quarters`
- `flow_semantics`: `annual | standalone_quarter | ytd`
- `annualization_mode`: `none | scale_to_12m | ttm_sum`
- `period_alignment`: `same_period_end | same_start_end`
- `stock_policy`: `current | average_prior_annual`
- `interim_result`: `not_applicable | eligible`

v1 계산 정책은 다음으로 고정하는 것을 권합니다.

| 지표 유형 | v1 정책 |
|---|---|
| ROE, ROA, 총자산회전율 | 사업보고서만. 연간 flow ÷ 연말 또는 평균 stock |
| 매출총이익률, 영업이익률, 순이익률 | `same_period` 허용. 분기 단독 flow끼리 계산하며 연율화하지 않음 |
| OCF/순이익 | 양쪽이 동일한 기간 의미일 때만 계산. v1은 사업보고서만 |
| TTM 지표 | v1 미지원 |

분기/반기 flow를 단순히 `×4`, `×2` 하는 규칙은 기본값으로 채택하지 않습니다. 계절성이 큰 한국 기업에서는 연율화 값이 실제 연간 수익성과 다를 수 있습니다.

TTM을 도입하려면 L1b에 다음 조건을 만족하는 별도 flow 사실이 있어야 합니다.

- `value_semantics = standalone_quarter`
- 4개 연속 분기 모두 존재
- 각 분기의 `period_start`, `period_end`가 정확히 연결됨
- Q4가 별도 행으로 없다면 사업연간 − Q1 − Q2 − Q3으로 L1b에서 먼저 파생
- 어느 하나라도 누락되면 `missing`, 계산하지 않음

CF와 IS를 결합하는 지표는 반드시 `period_start`, `period_end`, `period_months`, `value_semantics`가 모두 일치해야 합니다. 현재 구조에서 CF는 YTD이고 IS는 3개월 단독이므로 중간보고서 OCF/순이익은 계산하지 않습니다. `blocked_cross_statement_mismatch`가 아니라 정책상 제외라면 최종 결과는 `not_applicable / cross_statement_period_mismatch`가 적절합니다.

### 2. 근거

- 현재 IS의 반기·3분기 `thstrm_amount`는 3개월 단독값입니다.
- CF의 중간값은 6개월·9개월 YTD입니다.
- 따라서 `cfo_ytd / net_income_quarter`는 기간이 다른 잘못된 비율입니다.
- 마진은 분자와 분모가 같은 기간이면 연율화 계수가 상쇄됩니다.
- ROE·ROA는 flow와 stock을 결합하므로 단순 분기 연율화보다 연간 또는 TTM이 의미상 안전합니다.

현재 `src/mystock/compute/terms.py`가 `flow_annual` 중심으로 동작하는 것도 이 v1 정책과 잘 맞습니다.

### 3. 남는 위험

- 사업보고서만 사용하면 최근 분기 정보를 반영하지 못합니다.
- `same_period` 지표와 `annual_only` 지표가 같은 테이블에 저장되면 사용자가 비교 기준을 혼동할 수 있습니다. 결과 키 또는 컬럼에 `basis = annual | quarter | ttm`를 반드시 포함해야 합니다.
- 향후 TTM을 추가할 때 Q4 파생 규칙과 원본 receipt provenance를 별도로 검증해야 합니다.

## B. 단방향 모듈 배치

### 1. 권고 설계

레이어중립 순수 모듈을 다음에 둡니다.

```text
src/mystock/domain/period.py
src/mystock/domain/report_identity.py
```

배치는 다음과 같습니다.

```text
domain.period
domain.report_identity
        ↑
db.derive
compute
```

- `db/derive/period.py`의 순수 함수는 `domain/period.py`로 이동
- `new/mystock/db/derive/filing.py`가 현재 `db.ingestion.dart.client`에서 분류 함수를 가져오는 구조는 제거
- `normalize_report_name`, `classify_periodic_report`, 결산월 기반 expected code 판정은 `domain/report_identity.py`로 이동
- ingestion, L1b derive, compute가 모두 해당 domain 모듈을 import
- domain은 SQLite, 파일, 네트워크, 환경변수, 시계에 접근하지 않음

별도 `mystock/shared` 패키지는 권하지 않습니다. 시간이 지나면 DB 접근이나 설정 객체가 들어가는 잡동사니 패키지가 되기 쉽습니다. 이미 `domain`이 순수 기반 패키지이므로 그 안에 명시적으로 배치하는 편이 낫습니다.

### 2. 근거

보고서 정체성은 L1b와 L2a가 공동으로 사용하는 순수 규칙입니다. L2a가 L1b를 import하거나 L1b가 L2a를 import하면 결정 2를 위반합니다.

현재 `new/mystock/db/derive/filing.py`의 ingestion client 의존성은 같은 `db` 하위라도 순수 판정 로직의 위치가 높습니다. 분류 규칙을 domain으로 내리면 의존성 방향과 재사용성이 동시에 해결됩니다.

순수성 강제는 세 겹으로 두는 것이 현실적입니다.

- AST 테스트: `sqlite3`, `pathlib`, `httpx`, `requests`, `os`, `time`, `mystock.db`, `mystock.compute` import 금지
- 호출 검사: `open`, `connect`, `date.today`, `datetime.now` 등 금지
- import graph 테스트: `domain → db/compute` 역방향 edge가 없는지 검사

### 3. 남는 위험

- `domain`에 업무 규칙을 과도하게 넣으면 domain이 거대해질 수 있습니다. 순수 입력·출력과 불변 데이터만 허용해야 합니다.
- 보고서명 분류와 DART API 응답 파싱이 강하게 결합되면 다시 ingestion으로 규칙이 올라갈 수 있으므로, 함수 입력을 일반 문자열·식별자·날짜로 제한해야 합니다.

## C. 최신성 게이트 기본 실패 모드

### 1. 권고 설계

“전체 이력의 차단 건수 > 0이면 실패”가 아니라, 먼저 지표별 대상 집합을 확정한 뒤 그 대상에 대해서만 fail-fast를 적용합니다.

기본 명령은 다음 정책을 사용합니다.

- 기본 범위: `scope = latest_by_definition`
- `annual_only` 지표: 각 법인의 최신 사업보고서 슬롯만 선택
- `same_period` 지표: 각 법인의 최신 period-end 슬롯만 선택
- 이력 재계산: `scope = all_periods`를 명시해야 함
- 선택된 대상 중 하나라도 `blocked_*`이면 발행하지 않음
- 선택되지 않은 과거 anomaly는 현재 실행을 차단하지 않음

정정공시의 최신 payload가 없으면 해당 슬롯이 최신 대상일 때 계속 차단합니다. 이는 우회하지 않습니다.

baseline을 쓰더라도 단순히 “차단 건수 증가분”만 비교해서는 안 됩니다. baseline은 다음처럼 정확한 anomaly fingerprint를 저장해야 합니다.

```text
baseline_id
l1b_input_fingerprint
anomaly_key
anomaly_evidence_json
policy_version
approved_at
```

`anomaly_key`는 법인·보고기간·보고서코드·receipt 후보·관측 identity를 canonical JSON으로 직렬화한 SHA-256이어야 합니다. 자동 baseline 생성은 금지하고, 명시적 승인 명령으로만 추가합니다.

### 2. 근거

163건과 27건이 전체 이력에 상존한다는 이유만으로 모든 실행을 실패시키면, 새 데이터에 문제가 생겼는지와 과거의 이미 알려진 anomaly를 구분할 수 없습니다.

반대로 최신 대상만 고르면 과거의 무관한 anomaly는 실행을 막지 않으면서도, 실제로 현재 계산하려는 슬롯의 정정·identity 문제는 fail-fast로 유지할 수 있습니다.

baseline은 조작 또는 잘못된 초기 승인 위험이 있으므로 “건수”가 아니라 “정확한 anomaly 내용”을 고정해야 합니다.

### 3. 남는 위험

- 최신 슬롯 자체에 27개 anomaly가 포함되어 있으면 기본 명령도 실패해야 합니다. 이 경우 실패는 설계 결함이 아니라 최신 데이터의 미해결 문제입니다.
- baseline이 정확해도 사람이 잘못 승인하면 위험합니다. 승인자·정책 버전·L1b fingerprint를 함께 기록해야 합니다.
- `rcept_no` 접두부로 시간순을 판단하면 안 됩니다. `rcept_date`가 없거나 불명확하면 `blocked_receipt_invalid`로 처리해야 합니다.

## D. PER/PBR 시장결합 입력 계약

### 1. 권고 설계

제시한 식은 다음 조건에서만 허용합니다.

```text
market_value = close_price × listed_shares
PER = market_value ÷ annual_net_income
```

입력 계약은 다음과 같이 고정합니다.

- `stock_code`는 `l1b_dart_corp.stock_code`와 정확히 일치
- 가격과 `listed_shares`는 동일한 `trade_date` 행에서 취득
- `trade_date < source_available_at`
- 재무값은 동일한 `corp_code`, 동일한 `fs_div`, 동일한 통화
- 순이익은 12개월 사업보고서 또는 명시적 TTM
- 순이익이 0 이하이면 `not_applicable / non_positive_earnings`
- 가격·주식수 누락이면 `missing_market_data`
- 통화 불일치·주식수 0·식별자 불일치는 `invalid_input`

현재 `net_income`가 지배주주 귀속 순이익인지 보장되지 않는다면 표준 PER이라고 부르면 안 됩니다. 가능하면 L1b에 다음 필드를 추가합니다.

```text
net_income_attributable_to_owners
```

그 보장이 없으면 지표명을 `market_cap_to_net_income` 또는 `per_approximation`으로 낮추는 것이 맞습니다.

조인 경로는 다음 하나로 고정합니다.

```text
l1b_dart_fs_is.corp_code
  -> l1b_dart_corp.corp_code
  -> l1b_dart_corp.stock_code
  -> l1b_krx_price_daily.stock_code
```

시장일 선택은 runner/reader가 담당합니다. `available_at`이 날짜 단위뿐이므로 같은 날짜의 종가도 공시 이후 가격이라고 증명할 수 없습니다. 따라서 안전한 기본값은 `trade_date < available_at`입니다.

formula는 순수 함수로 유지하되, runner가 look-ahead 검사를 통과한 입력만 전달해야 합니다. 계약 테스트에는 미래 가격이 formula에 들어오면 실패하는 케이스를 추가합니다.

### 2. 근거

`close × listed_shares ÷ net_income`은 EPS의 REAL 문제를 피할 수 있습니다. 하지만 이는 “KRX가 제공한 해당 종목의 상장주식수와 순이익으로 산출한 시가총액 배수”이지, 자동으로 표준 PER이 되는 것은 아닙니다.

특히 다음은 현재 스키마만으로 보장되지 않습니다.

- 자기주식 제외 여부
- 지배주주 귀속 순이익 여부
- 기간 중 가중평균 주식수와 기말 상장주식수의 차이
- 보통주와 순이익의 귀속 주체 일치

또한 현재 `l1b_dart_corp`는 KRX에 존재하는 보통주 중심이므로, 비상장·상장폐지 법인의 과거 valuation은 별도 범위로 제한해야 합니다.

### 3. 남는 위험

- 주식분할 전후 가격이 조정되지 않은 데이터이므로 시계열 valuation 비교는 왜곡될 수 있습니다.
- `listed_shares`의 자기주식 의미를 KRX 계약으로 확인하지 못하면 표준 PER 명칭을 유지할 수 없습니다.
- stock code 변경·상장폐지 이력은 현재 `corp_code → stock_code` 단일 매핑으로 표현되지 않습니다.

## E. 27개 identity conflict 처리

### 1. 권고 설계

우선 L1a에서 다음 가설을 순서대로 검증해야 합니다.

1. `report_nm` 분류 오류  
   원문 보고서명에서 계산한 `bsns_year/reprt_code`와 `dart_financial_row`의 실제 `bsns_year/reprt_code`를 직접 비교합니다.

2. receipt와 payload 연결 오류  
   재무행의 `rcept_no`가 실제 raw 파일의 요청 파라미터·`revision_token`·payload 내부 값과 일치하는지 확인합니다. 같은 receipt에 여러 payload hash가 있는지도 봅니다.

3. 정정공시 분류 문제  
   `is_correction`, `correction_kind`, `rcept_date`를 기준으로 원공시·첨부정정·기재정정을 재구성합니다. receipt 번호 접두부는 사용하지 않습니다.

4. `dart_company` 이력 시점 문제  
   현재 최신 `acc_mt`가 아니라 해당 filing 시점의 profile이 존재하는지 확인합니다. 결산월 변경이 있었는지 봅니다.

5. CFS/OFS 또는 IS/CIS 혼합 문제  
   동일 조합에서 statement division, source receipt, `thstrm_nm`, 기간 필드를 비교합니다. 계정별로 서로 다른 보고서를 섞은 흔적이 있으면 identity detector와 별도로 cross-statement anomaly로 분리합니다.

6. API 재호출·캐시 문제  
   동일 요청의 `requested_at`, `received_at`, payload hash를 비교합니다. 재호출 성공을 최신성 증거로 취급하지 않습니다.

원인 미상 상태에서는 `l1b_dart_identity_conflict` 같은 별도 파생 테이블을 둡니다.

```text
conflict_key TEXT PRIMARY KEY
corp_code
bsns_year
requested_reprt_code
observed_reprt_code
source_rcept_no
fiscal_month
expected_period_end
evidence_json
l1a_input_fingerprint
detector_version
resolution_status
```

`resolution_status = unresolved`인 행은 계속 `blocked_identity_conflict`입니다. 27개를 “정상 예외”로 fixture에 박지 않습니다.

테스트 fixture는 현상 보존용이 아니라 detector 계약용으로 사용합니다.

- 현재 데이터에서는 동일한 anomaly fingerprint가 검출되는지 테스트
- 원인이 해소된 뒤에는 해당 fingerprint가 사라지는지 테스트
- anomaly를 정상으로 승인하는 테스트는 만들지 않음

### 2. 근거

27개는 비12월 결산이나 연도 suffix 문제로 설명되지 않았으므로, 현재 상태를 정상 규칙으로 고정하면 잘못된 원인을 영구화합니다.

원인 규명에 필요한 raw 증거와 L1b 계산 차단 상태를 분리하면, L2는 L1b의 conflict 상태만 읽고 raw payload를 다시 읽지 않아도 됩니다.

### 3. 남는 위험

- L1b가 rebuildable이므로 anomaly 테이블도 매번 재생성됩니다. 해결 이력은 `detector_version`, `l1b_input_fingerprint`, 별도 승인 manifest로 추적해야 합니다.
- 정정공시가 실제로 재무값을 바꾸지 않는 경우에도 현재 정책에서는 과잉 차단됩니다. 이는 의도된 보수 정책이지만 운영상 별도 경보와 계산 차단을 구분할 필요가 있습니다.

## 사용자 결정 1~4 중 재고가 필요한 것

- 결정 1: 재고할 필요 없습니다. L2는 L1b만 읽어야 합니다.
- 결정 2: 재고할 필요 없습니다. 다만 순수 규칙을 `domain/period.py`, `domain/report_identity.py`로 이동해야 합니다.
- 결정 3: 재고가 필요합니다. EPS를 쓰지 않는 방향은 타당하지만, `close × listed_shares ÷ net_income`을 표준 PER이라고 부르려면 귀속 순이익·주식수 의미가 추가로 보장되어야 합니다. 또한 현재 EPS float 파싱은 제거해야 합니다.
- 결정 4: 문구를 좁혀야 합니다. “모든 중간 flow를 단순 연율화”가 아니라, 지표별로 `annual_only`, `same_period`, `ttm_quarters`를 레지스트리에 선언하는 정책이어야 합니다.
hook: Stop
hook: Stop Completed
tokens used
58,471
아래 권고는 제시된 실측값과 현재 `new/mystock` 구현을 기준으로 한 보수적 v1 설계입니다. 특히 현재 `new/mystock/db/derive/accounts.py`는 EPS를 `float`로 파싱하므로, 결정 3과 직접 충돌합니다.

## A. 연율화 규칙

### 1. 권고 설계

지표 레지스트리에 다음 필드를 추가합니다.

```json
{
  "code": "return_on_equity",
  "period_policy": "annual_only",
  "flow_semantics": "annual",
  "annualization_mode": "none",
  "period_alignment": "same_period_end",
  "stock_policy": "average_prior_annual",
  "interim_result": "not_applicable"
}
```

필드 의미는 다음과 같습니다.

- `period_policy`: `annual_only | same_period | ttm_quarters`
- `flow_semantics`: `annual | standalone_quarter | ytd`
- `annualization_mode`: `none | scale_to_12m | ttm_sum`
- `period_alignment`: `same_period_end | same_start_end`
- `stock_policy`: `current | average_prior_annual`
- `interim_result`: `not_applicable | eligible`

v1 계산 정책은 다음으로 고정하는 것을 권합니다.

| 지표 유형 | v1 정책 |
|---|---|
| ROE, ROA, 총자산회전율 | 사업보고서만. 연간 flow ÷ 연말 또는 평균 stock |
| 매출총이익률, 영업이익률, 순이익률 | `same_period` 허용. 분기 단독 flow끼리 계산하며 연율화하지 않음 |
| OCF/순이익 | 양쪽이 동일한 기간 의미일 때만 계산. v1은 사업보고서만 |
| TTM 지표 | v1 미지원 |

분기/반기 flow를 단순히 `×4`, `×2` 하는 규칙은 기본값으로 채택하지 않습니다. 계절성이 큰 한국 기업에서는 연율화 값이 실제 연간 수익성과 다를 수 있습니다.

TTM을 도입하려면 L1b에 다음 조건을 만족하는 별도 flow 사실이 있어야 합니다.

- `value_semantics = standalone_quarter`
- 4개 연속 분기 모두 존재
- 각 분기의 `period_start`, `period_end`가 정확히 연결됨
- Q4가 별도 행으로 없다면 사업연간 − Q1 − Q2 − Q3으로 L1b에서 먼저 파생
- 어느 하나라도 누락되면 `missing`, 계산하지 않음

CF와 IS를 결합하는 지표는 반드시 `period_start`, `period_end`, `period_months`, `value_semantics`가 모두 일치해야 합니다. 현재 구조에서 CF는 YTD이고 IS는 3개월 단독이므로 중간보고서 OCF/순이익은 계산하지 않습니다. `blocked_cross_statement_mismatch`가 아니라 정책상 제외라면 최종 결과는 `not_applicable / cross_statement_period_mismatch`가 적절합니다.

### 2. 근거

- 현재 IS의 반기·3분기 `thstrm_amount`는 3개월 단독값입니다.
- CF의 중간값은 6개월·9개월 YTD입니다.
- 따라서 `cfo_ytd / net_income_quarter`는 기간이 다른 잘못된 비율입니다.
- 마진은 분자와 분모가 같은 기간이면 연율화 계수가 상쇄됩니다.
- ROE·ROA는 flow와 stock을 결합하므로 단순 분기 연율화보다 연간 또는 TTM이 의미상 안전합니다.

현재 `src/mystock/compute/terms.py`가 `flow_annual` 중심으로 동작하는 것도 이 v1 정책과 잘 맞습니다.

### 3. 남는 위험

- 사업보고서만 사용하면 최근 분기 정보를 반영하지 못합니다.
- `same_period` 지표와 `annual_only` 지표가 같은 테이블에 저장되면 사용자가 비교 기준을 혼동할 수 있습니다. 결과 키 또는 컬럼에 `basis = annual | quarter | ttm`를 반드시 포함해야 합니다.
- 향후 TTM을 추가할 때 Q4 파생 규칙과 원본 receipt provenance를 별도로 검증해야 합니다.

## B. 단방향 모듈 배치

### 1. 권고 설계

레이어중립 순수 모듈을 다음에 둡니다.

```text
src/mystock/domain/period.py
src/mystock/domain/report_identity.py
```

배치는 다음과 같습니다.

```text
domain.period
domain.report_identity
        ↑
db.derive
compute
```

- `db/derive/period.py`의 순수 함수는 `domain/period.py`로 이동
- `new/mystock/db/derive/filing.py`가 현재 `db.ingestion.dart.client`에서 분류 함수를 가져오는 구조는 제거
- `normalize_report_name`, `classify_periodic_report`, 결산월 기반 expected code 판정은 `domain/report_identity.py`로 이동
- ingestion, L1b derive, compute가 모두 해당 domain 모듈을 import
- domain은 SQLite, 파일, 네트워크, 환경변수, 시계에 접근하지 않음

별도 `mystock/shared` 패키지는 권하지 않습니다. 시간이 지나면 DB 접근이나 설정 객체가 들어가는 잡동사니 패키지가 되기 쉽습니다. 이미 `domain`이 순수 기반 패키지이므로 그 안에 명시적으로 배치하는 편이 낫습니다.

### 2. 근거

보고서 정체성은 L1b와 L2a가 공동으로 사용하는 순수 규칙입니다. L2a가 L1b를 import하거나 L1b가 L2a를 import하면 결정 2를 위반합니다.

현재 `new/mystock/db/derive/filing.py`의 ingestion client 의존성은 같은 `db` 하위라도 순수 판정 로직의 위치가 높습니다. 분류 규칙을 domain으로 내리면 의존성 방향과 재사용성이 동시에 해결됩니다.

순수성 강제는 세 겹으로 두는 것이 현실적입니다.

- AST 테스트: `sqlite3`, `pathlib`, `httpx`, `requests`, `os`, `time`, `mystock.db`, `mystock.compute` import 금지
- 호출 검사: `open`, `connect`, `date.today`, `datetime.now` 등 금지
- import graph 테스트: `domain → db/compute` 역방향 edge가 없는지 검사

### 3. 남는 위험

- `domain`에 업무 규칙을 과도하게 넣으면 domain이 거대해질 수 있습니다. 순수 입력·출력과 불변 데이터만 허용해야 합니다.
- 보고서명 분류와 DART API 응답 파싱이 강하게 결합되면 다시 ingestion으로 규칙이 올라갈 수 있으므로, 함수 입력을 일반 문자열·식별자·날짜로 제한해야 합니다.

## C. 최신성 게이트 기본 실패 모드

### 1. 권고 설계

“전체 이력의 차단 건수 > 0이면 실패”가 아니라, 먼저 지표별 대상 집합을 확정한 뒤 그 대상에 대해서만 fail-fast를 적용합니다.

기본 명령은 다음 정책을 사용합니다.

- 기본 범위: `scope = latest_by_definition`
- `annual_only` 지표: 각 법인의 최신 사업보고서 슬롯만 선택
- `same_period` 지표: 각 법인의 최신 period-end 슬롯만 선택
- 이력 재계산: `scope = all_periods`를 명시해야 함
- 선택된 대상 중 하나라도 `blocked_*`이면 발행하지 않음
- 선택되지 않은 과거 anomaly는 현재 실행을 차단하지 않음

정정공시의 최신 payload가 없으면 해당 슬롯이 최신 대상일 때 계속 차단합니다. 이는 우회하지 않습니다.

baseline을 쓰더라도 단순히 “차단 건수 증가분”만 비교해서는 안 됩니다. baseline은 다음처럼 정확한 anomaly fingerprint를 저장해야 합니다.

```text
baseline_id
l1b_input_fingerprint
anomaly_key
anomaly_evidence_json
policy_version
approved_at
```

`anomaly_key`는 법인·보고기간·보고서코드·receipt 후보·관측 identity를 canonical JSON으로 직렬화한 SHA-256이어야 합니다. 자동 baseline 생성은 금지하고, 명시적 승인 명령으로만 추가합니다.

### 2. 근거

163건과 27건이 전체 이력에 상존한다는 이유만으로 모든 실행을 실패시키면, 새 데이터에 문제가 생겼는지와 과거의 이미 알려진 anomaly를 구분할 수 없습니다.

반대로 최신 대상만 고르면 과거의 무관한 anomaly는 실행을 막지 않으면서도, 실제로 현재 계산하려는 슬롯의 정정·identity 문제는 fail-fast로 유지할 수 있습니다.

baseline은 조작 또는 잘못된 초기 승인 위험이 있으므로 “건수”가 아니라 “정확한 anomaly 내용”을 고정해야 합니다.

### 3. 남는 위험

- 최신 슬롯 자체에 27개 anomaly가 포함되어 있으면 기본 명령도 실패해야 합니다. 이 경우 실패는 설계 결함이 아니라 최신 데이터의 미해결 문제입니다.
- baseline이 정확해도 사람이 잘못 승인하면 위험합니다. 승인자·정책 버전·L1b fingerprint를 함께 기록해야 합니다.
- `rcept_no` 접두부로 시간순을 판단하면 안 됩니다. `rcept_date`가 없거나 불명확하면 `blocked_receipt_invalid`로 처리해야 합니다.

## D. PER/PBR 시장결합 입력 계약

### 1. 권고 설계

제시한 식은 다음 조건에서만 허용합니다.

```text
market_value = close_price × listed_shares
PER = market_value ÷ annual_net_income
```

입력 계약은 다음과 같이 고정합니다.

- `stock_code`는 `l1b_dart_corp.stock_code`와 정확히 일치
- 가격과 `listed_shares`는 동일한 `trade_date` 행에서 취득
- `trade_date < source_available_at`
- 재무값은 동일한 `corp_code`, 동일한 `fs_div`, 동일한 통화
- 순이익은 12개월 사업보고서 또는 명시적 TTM
- 순이익이 0 이하이면 `not_applicable / non_positive_earnings`
- 가격·주식수 누락이면 `missing_market_data`
- 통화 불일치·주식수 0·식별자 불일치는 `invalid_input`

현재 `net_income`가 지배주주 귀속 순이익인지 보장되지 않는다면 표준 PER이라고 부르면 안 됩니다. 가능하면 L1b에 다음 필드를 추가합니다.

```text
net_income_attributable_to_owners
```

그 보장이 없으면 지표명을 `market_cap_to_net_income` 또는 `per_approximation`으로 낮추는 것이 맞습니다.

조인 경로는 다음 하나로 고정합니다.

```text
l1b_dart_fs_is.corp_code
  -> l1b_dart_corp.corp_code
  -> l1b_dart_corp.stock_code
  -> l1b_krx_price_daily.stock_code
```

시장일 선택은 runner/reader가 담당합니다. `available_at`이 날짜 단위뿐이므로 같은 날짜의 종가도 공시 이후 가격이라고 증명할 수 없습니다. 따라서 안전한 기본값은 `trade_date < available_at`입니다.

formula는 순수 함수로 유지하되, runner가 look-ahead 검사를 통과한 입력만 전달해야 합니다. 계약 테스트에는 미래 가격이 formula에 들어오면 실패하는 케이스를 추가합니다.

### 2. 근거

`close × listed_shares ÷ net_income`은 EPS의 REAL 문제를 피할 수 있습니다. 하지만 이는 “KRX가 제공한 해당 종목의 상장주식수와 순이익으로 산출한 시가총액 배수”이지, 자동으로 표준 PER이 되는 것은 아닙니다.

특히 다음은 현재 스키마만으로 보장되지 않습니다.

- 자기주식 제외 여부
- 지배주주 귀속 순이익 여부
- 기간 중 가중평균 주식수와 기말 상장주식수의 차이
- 보통주와 순이익의 귀속 주체 일치

또한 현재 `l1b_dart_corp`는 KRX에 존재하는 보통주 중심이므로, 비상장·상장폐지 법인의 과거 valuation은 별도 범위로 제한해야 합니다.

### 3. 남는 위험

- 주식분할 전후 가격이 조정되지 않은 데이터이므로 시계열 valuation 비교는 왜곡될 수 있습니다.
- `listed_shares`의 자기주식 의미를 KRX 계약으로 확인하지 못하면 표준 PER 명칭을 유지할 수 없습니다.
- stock code 변경·상장폐지 이력은 현재 `corp_code → stock_code` 단일 매핑으로 표현되지 않습니다.

## E. 27개 identity conflict 처리

### 1. 권고 설계

우선 L1a에서 다음 가설을 순서대로 검증해야 합니다.

1. `report_nm` 분류 오류  
   원문 보고서명에서 계산한 `bsns_year/reprt_code`와 `dart_financial_row`의 실제 `bsns_year/reprt_code`를 직접 비교합니다.

2. receipt와 payload 연결 오류  
   재무행의 `rcept_no`가 실제 raw 파일의 요청 파라미터·`revision_token`·payload 내부 값과 일치하는지 확인합니다. 같은 receipt에 여러 payload hash가 있는지도 봅니다.

3. 정정공시 분류 문제  
   `is_correction`, `correction_kind`, `rcept_date`를 기준으로 원공시·첨부정정·기재정정을 재구성합니다. receipt 번호 접두부는 사용하지 않습니다.

4. `dart_company` 이력 시점 문제  
   현재 최신 `acc_mt`가 아니라 해당 filing 시점의 profile이 존재하는지 확인합니다. 결산월 변경이 있었는지 봅니다.

5. CFS/OFS 또는 IS/CIS 혼합 문제  
   동일 조합에서 statement division, source receipt, `thstrm_nm`, 기간 필드를 비교합니다. 계정별로 서로 다른 보고서를 섞은 흔적이 있으면 identity detector와 별도로 cross-statement anomaly로 분리합니다.

6. API 재호출·캐시 문제  
   동일 요청의 `requested_at`, `received_at`, payload hash를 비교합니다. 재호출 성공을 최신성 증거로 취급하지 않습니다.

원인 미상 상태에서는 `l1b_dart_identity_conflict` 같은 별도 파생 테이블을 둡니다.

```text
conflict_key TEXT PRIMARY KEY
corp_code
bsns_year
requested_reprt_code
observed_reprt_code
source_rcept_no
fiscal_month
expected_period_end
evidence_json
l1a_input_fingerprint
detector_version
resolution_status
```

`resolution_status = unresolved`인 행은 계속 `blocked_identity_conflict`입니다. 27개를 “정상 예외”로 fixture에 박지 않습니다.

테스트 fixture는 현상 보존용이 아니라 detector 계약용으로 사용합니다.

- 현재 데이터에서는 동일한 anomaly fingerprint가 검출되는지 테스트
- 원인이 해소된 뒤에는 해당 fingerprint가 사라지는지 테스트
- anomaly를 정상으로 승인하는 테스트는 만들지 않음

### 2. 근거

27개는 비12월 결산이나 연도 suffix 문제로 설명되지 않았으므로, 현재 상태를 정상 규칙으로 고정하면 잘못된 원인을 영구화합니다.

원인 규명에 필요한 raw 증거와 L1b 계산 차단 상태를 분리하면, L2는 L1b의 conflict 상태만 읽고 raw payload를 다시 읽지 않아도 됩니다.

### 3. 남는 위험

- L1b가 rebuildable이므로 anomaly 테이블도 매번 재생성됩니다. 해결 이력은 `detector_version`, `l1b_input_fingerprint`, 별도 승인 manifest로 추적해야 합니다.
- 정정공시가 실제로 재무값을 바꾸지 않는 경우에도 현재 정책에서는 과잉 차단됩니다. 이는 의도된 보수 정책이지만 운영상 별도 경보와 계산 차단을 구분할 필요가 있습니다.

## 사용자 결정 1~4 중 재고가 필요한 것

- 결정 1: 재고할 필요 없습니다. L2는 L1b만 읽어야 합니다.
- 결정 2: 재고할 필요 없습니다. 다만 순수 규칙을 `domain/period.py`, `domain/report_identity.py`로 이동해야 합니다.
- 결정 3: 재고가 필요합니다. EPS를 쓰지 않는 방향은 타당하지만, `close × listed_shares ÷ net_income`을 표준 PER이라고 부르려면 귀속 순이익·주식수 의미가 추가로 보장되어야 합니다. 또한 현재 EPS float 파싱은 제거해야 합니다.
- 결정 4: 문구를 좁혀야 합니다. “모든 중간 flow를 단순 연율화”가 아니라, 지표별로 `annual_only`, `same_period`, `ttm_quarters`를 레지스트리에 선언하는 정책이어야 합니다.
