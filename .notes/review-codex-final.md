## A. 연율화 규칙

### 1. 권고 설계

연율화 여부를 지표별로 정적으로 선언하고, 숫자 배수로 처리하지 마세요. 레지스트리에 다음 계약을 둡니다.

```text
flow_basis:
  same_period | annual | ttm

interim_policy:
  same_period | annual_only | ttm_required

flow_builder:
  is_annual
  is_four_quarter_sum
  cf_ytd_bridge_to_ttm

stock_basis:
  period_end | average_current_prior_year

period_match:
  numerator_denominator_same_window
  numerator_ttm_denominator_average_stock

requires_complete_window: BOOLEAN
required_statement: IS | CF | BS | MIXED
```

권장 기본값은 다음과 같습니다.

| 지표 유형 | 중간보고서 | 계산 규칙 |
|---|---|---|
| 매출총이익률, 영업이익률, 순이익률 | 계산 가능 | 같은 보고기간의 분자 ÷ 분모. 연율화하지 않음 |
| ROE, ROA | TTM 필요 | 최근 4개 분기 IS 단독값 합계 ÷ 현재·전년동기 BS 평균 |
| 자산회전율 | TTM 필요 | 최근 4개 분기 매출 합계 ÷ 평균자산 |
| 사업보고서 기반 flow 지표 | 계산 가능 | 11011 연간 flow 사용 |
| CFO/순이익 | TTM 필요 | CFO와 순이익 모두 동일한 12개월 창으로 맞춤 |

IS 중간보고서는 `thstrm_amount`가 3개월 단독값이라는 실측 사실을 전제로 합니다.

- 2025년 2분기 TTM 순이익  
  `2024 Q3 + 2024 Q4 + 2025 Q1 + 2025 Q2`
- BS 평균  
  `2024 Q2 period_end`와 `2025 Q2 period_end`의 평균

CF는 YTD이므로 단순히 네 행을 더하지 않습니다.

```text
현재 YTD
+ 전년도 연간 CF
- 전년도 동일 YTD CF
= 현재 시점 기준 TTM CF
```

예를 들어 2025년 2분기 CFO는 다음과 같습니다.

```text
2025 H1 CFO + 2024 FY CFO - 2024 H1 CFO
```

CFO/순이익은 반드시 둘 다 TTM으로 만듭니다. 6개월 CF를 3개월 IS로 나누는 식의 혼합은 `blocked_cross_statement_mismatch`가 아니라 계산 입력 구성 실패로 처리하고, 최종 결과는 `missing` 또는 `invalid_input`으로 남기는 것이 적절합니다.

마진율의 TTM 버전이 필요하면 별도 지표 코드로 정의하세요.

```text
operating_margin_period
operating_margin_ttm
```

하나의 지표가 보고서 종류에 따라 조용히 기간 의미를 바꾸면 안 됩니다.

### 2. 근거

- 마진율은 분자와 분모가 같은 기간이므로 연율화해도 비율이 변하지 않습니다.
- ROE·ROA·회전율은 flow/stock이므로 분자를 12개월 창으로 맞춰야 기간 간 비교가 가능합니다.
- 단순 `3개월 × 4`는 계절성이 큰 한국 기업에서 왜곡이 큽니다.
- CF YTD와 IS 단독분기는 기간 의미가 다르므로 TTM bridge가 필요합니다.
- 각 계산의 `input_refs_json`에는 TTM에 사용한 모든 L1b 행을 기록해야 합니다.

### 3. 틀릴 수 있는 조건과 위험

- 분기별 IS 단독값 중 하나라도 누락되면 TTM을 추정하지 말고 `missing` 처리해야 합니다.
- 신규 상장, 합병, 결산월 변경 등으로 정확히 4개 분기가 의미상 연결되지 않으면 `not_applicable`이 더 적절합니다.
- 평균 BS를 전년동기와 현재 시점으로 계산하는 방식은 표준적이지만, 급격한 인수·분할이 있으면 경제적 평균을 정확히 나타내지 못합니다.
- 사업보고서의 실제 기간이 12개월이 아닌 예외 회계연도라면 `11011 => 12개월` 고정 규칙을 재검토해야 합니다.

---

## B. 단방향 제약 하의 모듈 배치

### 1. 권고 설계

레이어중립 순수 로직은 `domain` 아래에 둡니다.

```text
src/mystock/domain/accounting_period.py
src/mystock/domain/filing_identity.py
src/mystock/domain/numeric.py
```

예를 들면:

```text
accounting_period.py
  period_end(...)
  period_months(...)

filing_identity.py
  expected_period_end(...)
  classify_report_identity(...)
```

이 모듈은 다음만 허용합니다.

- 입력 primitive 또는 immutable DTO
- 표준 라이브러리
- 순수 반환값

L1b 정규화와 L2a 러너는 모두 이 모듈을 아래 방향으로 import합니다.

```text
domain
  ↑
L1b normalization

domain
  ↑
L2a runner
```

L2a가 L1b의 내부 모듈을 import하는 구조는 피하세요. 반대로 L2a가 `domain`을 import하는 것은 허용됩니다.

정체성 결과는 L2a가 L1a에서 재판정하지 말고 L1b에 저장하는 것이 좋습니다. 예를 들어 다음과 같은 테이블을 추가합니다.

```text
l1b_dart_report_identity
  corp_code
  bsns_year
  reprt_code
  expected_period_end
  observed_period_start
  observed_period_end
  identity_status
  reason_code
  source_rcept_no
  source_rcept_date
  identity_rule_version
  evidence_fingerprint
```

L1b 정규화 시 `filing_identity.py`로 판정하고, L2a는 이 테이블의 `identity_status`를 읽어 게이트합니다.

`db/derive/period.py`는 장기적으로 `domain/accounting_period.py`로 이동하는 편이 명확합니다. 임시 호환 모듈을 남기더라도 실제 구현은 domain에 하나만 두어야 합니다.

순수성 검증은 정적 검사와 런타임 검사를 함께 둡니다.

- AST 검사: `sqlite3`, `pathlib`, `os`, 네트워크 모듈, `mystock.db`, `mystock.l2a` import 금지
- import graph 검사: L1a → L1b → L2a 방향 위반 금지
- 함수 시그니처 검사: connection, path, clock, environment 인자 금지
- subprocess에서 금지 모듈 import를 차단한 상태로 순수 함수 테스트
- 테스트 중 `sqlite3.connect`, `socket`, 파일 open 등을 실패시키고 함수가 호출되지 않음을 검증

### 2. 근거

- 보고서 정체성은 L1b 정규화와 L2a 게이트 모두 필요하지만, 구현은 공유 순수 규칙이어야 합니다.
- `domain`은 이미 외부 I/O와 분리된 낮은 계층이므로 가장 안전한 위치입니다.
- 최상위 `common` 패키지는 시간이 지나면서 DB·환경·로깅 의존성이 들어가는 쓰레기통이 되기 쉽습니다.
- L2a가 L1b 구현 모듈을 직접 읽으면 L1b 내부 구조가 사실상 공개 API가 됩니다.

### 3. 틀릴 수 있는 조건과 위험

- `domain`에 실제로 DB 조회나 현재 시각 보정이 들어가면 레이어중립성이 깨집니다.
- L1b가 identity 결과를 저장하지 않고 L2a가 다시 계산하면, L2a가 filing 선택 책임까지 떠안게 됩니다.
- 정적 import 검사만으로는 함수 내부의 파일 접근을 막을 수 없으므로 런타임 테스트가 필요합니다.

---

## C. 최신성 게이트의 기본 실패 모드

### 1. 권고 설계

전역 DB 건강검사와 계산 대상 게이트를 분리해야 합니다.

163개와 27개가 DB 어딘가에 존재한다는 이유만으로 모든 L2 발행을 실패시키면 실사용이 불가능합니다. 반대로 이를 baseline에 넣어 영구 허용하는 것도 안전하지 않습니다.

권장 규칙은 다음과 같습니다.

1. 게이트는 전체 DB가 아니라 이번 실행의 `required_input_set`에만 적용합니다.
2. 대상 키는 최소한 다음으로 확정합니다.

```text
(corp_code, bsns_year, reprt_code, metric_code)
```

3. 해당 키의 계산에 필요한 모든 L1b 입력만 검사합니다.
4. 선택된 보고서에 대해 다음 중 하나라도 있으면 해당 실행을 실패시킵니다.

```text
identity_status != ok
최신 관련 정정공시의 최신 payload 증명 실패
source_rcept_no와 financial fact의 연결 실패
receipt_date 불일치
필요한 분기 또는 CF bridge 입력 누락
```

5. 실행 범위 안에서 하나라도 차단되면 staging은 가능하더라도 publish는 하지 않습니다.

즉 기본 모드는 계속 fail-fast로 유지하되, 기본 범위를 “DB 전체”가 아니라 “명시된 기간·유니버스”로 정의해야 합니다.

예:

```text
compute --period 2025Q2 --universe kospi
```

이 실행에서 2024Q1의 오래된 첨부정정이 사용되지 않는다면 그것은 실패 사유가 아닙니다. 반대로 2025Q2 대상 기업의 최신 source chain에 포함되면 실패해야 합니다.

`baseline`은 통과 허가에 사용하지 마세요. 필요하다면 다음 용도로만 사용합니다.

- 새 차단 건수 증가 추이
- 이전 실행과의 진단 비교
- 운영자 알림

예외 허용이 반드시 필요하면 mutable baseline이 아니라 다음을 모두 포함하는 명시적 waiver로 제한해야 합니다.

```text
corp_code
bsns_year
reprt_code
reason_code
evidence_fingerprint
expires_at
waiver_file_hash
```

그리고 waiver 사용 시 run metadata에 waiver hash를 기록합니다.

### 2. 근거

- “전 범위 fail-fast”와 “기존 영구 결함이 있어도 기본 명령 성공”은 동시에 만족할 수 없습니다.
- 기본 실패 모드를 유지하려면 계산 범위를 명시적으로 제한하는 것이 유일하게 정직한 해결책입니다.
- baseline은 과거의 잘못된 상태를 정상으로 바꾸거나, baseline 파일 변조를 통해 차단을 숨길 수 있습니다.
- 접수번호 앞 8자리나 재호출 성공 여부는 최신성을 증명하지 못하므로 게이트 근거로 사용할 수 없습니다.

### 3. 틀릴 수 있는 조건과 위험

- “latest”를 기업별 최신 보고서로 정의하면 특정 기업 하나의 차단이 전체 시장 스크리닝을 실패시킬 수 있습니다. 이 경우에도 자동 제외하지 말고, 해당 기업을 명시적 대상에서 제외했는지 실행 범위에 기록해야 합니다.
- 범위 자체를 조작하면 게이트를 우회할 수 있으므로 `universe`, `period`, `as_of_at`, 필터 조건을 `compute_run`에 저장해야 합니다.
- waiver는 운영 편의를 높이지만 사실상 예외 승인 제도이므로 만료와 감사 로그가 필수입니다.

---

## D. PER/PBR 등 시장결합 지표의 입력 계약

### 1. 권고 설계

`close_price × listed_shares ÷ net_income`은 수학적으로는 시가총액/순이익이지만, 항상 올바른 PER은 아닙니다.

PER로 인정하려면 최소 계약을 추가해야 합니다.

```text
share_basis:
  ordinary_common_shares_outstanding

earnings_basis:
  net_income_attributable_to_common_equity

currency:
  KRW

profit_constraint:
  net_income > 0

market_cap_date:
  close_price와 listed_shares가 동일 trade_date
```

현재 `listed_shares`가 보통주만인지, 자기주식을 제외하는지, 우선주를 포함하는지 확인되지 않았으므로 기본값은 `PER 계산 불가`가 안전합니다.

필요하다면 L1b에 다음과 같은 주식수 사실을 추가해야 합니다.

```text
l1b_dart_share_fact
  corp_code
  share_class
  issued_shares
  treasury_shares
  outstanding_shares
  preferred_flag
  period_end
  source_rcept_no
```

그 후 PER은 다음 조건을 모두 만족할 때만 계산합니다.

```text
ordinary_outstanding_shares
× close_price
÷ net_income_attributable_to_common
```

순이익이 0이면 `invalid_input` 또는 `not_applicable`, 음수이면 일반적으로 `not_applicable`로 처리합니다. 결측은 `missing`입니다.

PBR도 동일하게 보통주 기준을 맞춰야 합니다.

```text
시가총액 ÷ 지배주주지분 또는 보통주 귀속 장부가
```

시장일과 공시 availability 검증은 로더나 공식 함수가 아니라 L2a 입력 resolver/runner에서 강제하세요. 공식 함수는 검증된 Decimal 입력만 받아야 합니다.

보수적인 계약은 다음과 같습니다.

```text
market_close_at > source_available_at
market_close_at <= compute_as_of_at
```

시간 정보가 없고 날짜만 있다면:

```text
market_date > DATE(source_available_at)
```

로 제한하는 편이 안전합니다. `market_date >= available_date`만 허용하면 장중 공시 후 당일 종가를 사용할 수 있어 look-ahead가 발생할 수 있습니다.

조인 경로는 다음과 같이 고정합니다.

```text
corp_code
  -> l1b_dart_corp.stock_code
  -> l1b_krx_price_daily(stock_code, trade_date)
```

결과에는 `corp_code`와 `stock_code`를 모두 보존하고, 당시 매핑의 fingerprint도 저장하세요. 물리 키가 `(stock_code, bsns_year, reprt_code, market_date)`라면 기업 식별 안정성을 위해 결과 테이블에는 적어도 다음을 포함하는 것이 좋습니다.

```text
corp_code
stock_code
stock_mapping_fingerprint
market_date
```

가격 선택 규칙도 레지스트리에 선언해야 합니다.

```text
market_date_policy:
  last_trade_close_before_as_of
```

단순히 DB에서 가장 최신 가격을 가져오는 방식은 금지합니다.

### 2. 근거

- EPS를 사용하지 않아도 이 식은 결국 “주식 수와 순이익의 귀속 범위가 맞는가”에 의존합니다.
- `listed_shares`가 우선주·자기주식·종류주식을 포함하면 PER이 체계적으로 왜곡됩니다.
- 시장 데이터와 재무 데이터의 기업 키가 다르므로 `corp_code → stock_code` 매핑을 명시적으로 보존해야 합니다.
- 가격 선택 시점은 순수 공식이 아니라 데이터 시점 정합성 문제입니다.

### 3. 틀릴 수 있는 조건과 위험

- DART의 `net_income`이 연결 총순이익이고 보통주 귀속 순이익이 아니라면, 보통주 PER로 부를 수 없습니다.
- KRX `listed_shares`의 의미가 종목별 상장주식수로 확인되지 않으면 현재 식은 `market_capitalization / net_income`이라는 별도 지표로 명명해야 합니다.
- 거래정지, 상장폐지, 종목코드 변경, 우선주 분리로 매핑이 없으면 자동 보정하지 말고 `missing` 또는 `not_applicable`로 처리해야 합니다.
- 환율이나 외화 재무제표가 필요한 기업은 KRW 계약을 만족하지 못하면 계산을 차단해야 합니다.

---

## E. 27개 identity conflict 처리

### 1. 권고 설계

27개를 회귀 테스트용 정상 fixture로 고정하지 마세요. 이는 “현재 규칙으로 설명되지 않는 관측값”으로 관리해야 합니다.

L1a에서 우선 확인할 가설은 다음 순서가 좋습니다.

1. `dart_financial_row.source_rcept_no`와 `dart_filing.rcept_no`가 실제로 동일 공시를 가리키는지
2. 같은 기업·사업연도에 여러 정기공시와 정정공시가 존재하는지
3. `report_nm`, `reprt_code`, `bsns_year`, `thstrm_start_dt`, `thstrm_end_dt`의 조합이 서로 일관적인지
4. 정정공시가 원공시의 보고서코드를 유지하지만 재무 API payload는 다른 접수번호로 연결되는지
5. 현재 `dart_company.acc_mt`를 과거 보고서에도 적용하고 있는지  
   — 결산월 변경 이력이 있으면 현재 결산월로 과거 기간을 판정할 수 없습니다.
6. 11011 사업보고서가 실제로 12개월이 아닌 단축·연장 회계기간인지
7. 합병, 분할, 신규설립, 상장 전환 등으로 일반적인 3·6·9·12개월 규칙이 깨졌는지
8. 동일 payload에 `sj_div`, `fs_div`가 여러 개 섞여 선택 규칙이 달라졌는지
9. DART API 요청의 `reprt_code`와 payload 내부의 기간 명칭이 불일치하는 예외인지
10. 정정공시의 `rcept_date`와 재무행의 source receipt 연결이 잘못 보존됐는지

특히 현재 `period_months(11011)=12` 고정은 예외 회계연도를 identity conflict로 오판할 가능성이 있습니다. 실제 `period_start`와 `period_end`가 존재한다면 표준기간 계산값과 별도로 실제 기간 길이를 검증해야 합니다.

기록은 다음처럼 합니다.

```text
identity_status = conflict
reason_code = identity_conflict_unclassified
identity_rule_version
expected_period_end
observed_period_start
observed_period_end
source_rcept_no
source_rcept_date
evidence_fingerprint
normalization_run_id
first_seen_at
last_seen_at
```

전체 원본 payload를 복제하지 말고 L1a의 불변 raw-file 참조와 canonical evidence fingerprint를 연결합니다.

원인이 밝혀지면 기존 행을 “정상”으로 덮어쓰지 말고:

1. 판정 규칙 버전을 수정
2. 동일 L1a raw를 사용해 새 normalization run 실행
3. 새 L1b identity 결과 생성
4. 이전 conflict 결과는 과거 실행 기록으로 보존
5. L2는 새 normalization run의 결과만 사용

으로 해제해야 합니다.

### 2. 근거

- 27개를 fixture로 고정하면 잘못된 규칙을 사실로 굳힐 수 있습니다.
- 현재 공시명 suffix와 `bsns_year`가 일치한다는 사실만으로 결산월 변경·단축회계연도·접수번호 연결 오류를 배제할 수 없습니다.
- identity 판정은 규칙 버전에 종속되므로 결과를 versioned normalization artifact로 관리해야 합니다.
- 원본 보존과 재현성을 유지하면서도 판정 규칙을 개선할 수 있습니다.

### 3. 틀릴 수 있는 조건과 위험

- 실제 원인이 DART API의 비공개 내부 매핑이라면 L1a만으로 완전히 설명되지 않을 수 있습니다.
- `identity_conflict_unclassified`가 장기간 누적되면 사실상 영구 예외가 되므로 운영 대시보드와 만료 없는 미해결 건수를 별도로 추적해야 합니다.
- 정정공시를 과도하게 보수적으로 차단하는 현재 정책 때문에 identity conflict가 실제 값 오류가 아닌 provenance 한계일 수도 있습니다. 그래도 최신 payload를 증명할 수 없다면 L2 차단은 유지하는 것이 안전합니다.

---

## 사용자 결정 1~4 중 재고가 필요한 것

- 결정 1: 유지해도 됩니다. 단, TTM은 여러 L1b 행을 조합해 러너에서 만들고 모든 구성 행을 provenance에 남겨야 합니다. 필요하면 L1b 파생 flow-window 사실로 물질화할 수 있습니다.
- 결정 2: 유지해야 합니다. 공유 순수 로직은 `domain` 아래로 이동하는 것이 가장 안전합니다.
- 결정 3: 핵심 방향은 타당하지만, `listed_shares`와 `net_income`의 귀속 범위가 검증되지 않으면 해당 식을 PER로 발행하면 안 됩니다. 현재 계약은 “EPS를 쓰지 않는다”에서 끝나지 않고 “보통주 기준 입력이 검증된 경우에만 PER”로 보강되어야 합니다.
- 결정 4: “연율화가 표준”이라는 표현은 수정이 필요합니다. flow/flow인 마진율은 같은 기간 비율을 그대로 사용하고, flow/stock 지표만 TTM 또는 연간 flow로 정규화해야 합니다.