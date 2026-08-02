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
