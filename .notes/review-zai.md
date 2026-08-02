제시된 4가지 결정을 전제로, 남은 미결 쟁점들에 대해 구체적인 아키텍처와 데이터 계약을 정의합니다. 특히 이 스키마가 가진 특수성(분기/누적 데이터 혼재, 우선주 이슈, 영구 차단공시 존재)을 해결하기 위해 **일반론을 배제하고 구체적인 반박/제언**을 포함합니다.

---

### 쟁점 A — 연율화 규칙의 정확한 정의

**1. 권고 설계**
- **TTM(4분기 롤링 합계) 도입 및 단순 연율화 금지**: 
  중간보고서에서 flow ÷ stock (예: ROE)을 계산할 때, 단순 연율화(`3개월 × 4`)는 계절성 왜곡이 크므로 배제합니다. L1b의 IS가 분기 단독(3개월) 값이므로 직전 3개 분기의 데이터를 합산하여 **TTM(Trailing Twelve Months)**을 조합하는 방식을 표준으로 삼습니다.
- **CF와 IS의 윈도우 정렬 계약**:
  CF는 YTD(3/6/9/12개월), IS는 분기 단독 값입니다. 이 둘을 결합하는 지표(예: 영업현금흐름 마진)는 시간 윈도우가 깨지므로, **L2a 러너(Runner)가 반드시 해당 연도의 1분기부터 현재 분기까지의 IS 값을 누적 합산하여 CF의 YTD 기간과 정확히 일치시킨 뒤(Quarter-to-Date Cumulative)** 공식에 주입해야 합니다.
- **레지스트리(Registry) 스키마 추가**:
  지표 정의 레지스트리에 다음 필드를 둡니다.
  - `flow_type`: `none`(단일시점/재무상태표), `cumulative`(CF처럼 YTD), `isolated_quarter`(IS처럼 분기단독), `derived_ttm`(러너가 조합한 12개월)
  - `align_strategy`: `none`, `build_ttm`, `build_qtd_cumulative`

**2. 근거**
마진율(Revenue/NetIncome)은 같은 윈도우를 가지므로 `align_strategy: none`로 처리해 연율화 오버헤드를 피합니다. 반면 ROE는 분자가 `derived_ttm`, 분모가 최종 분기 BS값(`none`)이 되어 계절성을 제거합니다.

**3. 남는 위험 / 틀릴 수 있는 조건**
TTM을 조합하려면 직전 3분기의 L1b 데이터가 온전히 있어야 합니다. 신규 상장사나 결산월 변경 기업은 TTM 4분기 데이터를 채울 수 없어 계산이 영원히 `missing` 처리될 수 있습니다. 

---

### 쟁점 B — 단방향 제약 하의 모듈 배치

**1. 권고 설계**
- **별도 최상위 순수 패키지 도입**: `core_contracts` (또는 `domain_pure`)라는 별도의 최상위 파이썬 패키지를 생성합니다.
- 여기에 `pure_period.py`, `pure_report_identity.py`를 배치합니다. L1b와 L2a 모두 이 패키지를 import 합니다.
- **순수성(Purity) 강제 테스트 코드**:
  `tests/test_architecture.py`에서 AST(정적 분석)를 사용하여 `core_contracts` 폴더 내의 모든 `.py` 파일이 `sqlite3`, `pandas`, `requests`, `time`, `os` 등의 모듈을 import 하는지 스캔하고, 발견 시 테스트를 Fail 시킵니다.

```python
# 계약 테스트 예시
BANNED_MODULES = {'sqlite3', 'os', 'requests', 'datetime', 'time'}
def test_core_contracts_purity():
    # core_contracts 디렉토리의 모든 파일을 읽어 import 구문 검사
    # BANNED_MODULES가 발견되면 AssertionError 발생
```

**2. 근거**
L1b 패키지 하위에 두고 L2a가 import하게 하면, L1b 모듈이 DB 의존성을 가질 때 L2a까지 의존성이 전이될 위험이 있습니다. 최상위에 순수 모듈을 두는 것이 순환 참조와 의존성 오염을 원천 차단합니다.

**3. 남는 위험 / 틀릴 수 있는 조건**
AST 스캐너를 우회할 수 있는 동적 import (`importlib`)를 사용할 경우 정적 테스트가 무력화됩니다. 다만, 이는 코드 리뷰 규칙으로 통제해야 합니다.

---

### 쟁점 C — 최신성 게이트의 기본 실패 모드

**1. 권고 설계**
- **"전체 실패(Fail-Fast)" 모델 폐기 및 레코드 단위 격리(Domain-level Quarantine)**:
  163+27개의 상존하는 차단 조합 때문에 배치 전체를 실패시키는 것은 비즈니스 요구사항(매일 지표 갱신)을 충족할 수 없습니다. 기본 모드는 **부분 성공(Partial Success)**이어야 합니다.
- 차단 보고서가 발견되면, 전체 배치를 깨는 대신 해당 `corp_code`의 해당 연도 지표 계산 결과 테이블에 `status = blocked_stale`, `reason_code = unproven_correction_payload`를 기록하고 INSERT 합니다.
- **배치 임계치 게이트 도입**: 
  배치가 끝난 뒤, 전체 계산 대상 중 `status != 'ok'` 인 비율이 특정 임계치(예: 5%)를 넘으면, staging 테이블을 교체(COMMIT)하지 않고 전체를 롤백(Rollback)합니다.

**2. 근거**
Baseline을 JSON 등의 파일로 두고 증가분을 판단하는 방식은 운영자가 baseline을 조작하여 에러를 무마할 수 있는 치명적인 위험(Security/Ops Risk)이 있습니다. 대신, "정상 계산된 데이터의 비율" 자체로 품질을 검증하는 것이 조작 불가능한 파이프라인 통제법입니다.

**3. 남는 위험 / 틀릴 수 있는 조건**
임계치(5%)를 넘지 않는 악성 데이터(예: 시가총액 상위 10개 기업이 전부 `blocked_stale`인 경우)가 무시되고 발행될 수 있습니다. (보완책: corp_code별 중요도 가중치를 두거나, 시가총액 상위권 기업은 개별 차단 시 즉시 롤백하도록 룰을 추가해야 합니다.)

---

### 쟁점 D — PER/PBR 등 시장결합 지표의 입력 계약

**1. 권고 설계**
- **`net_income` 함정 반박 및 계약 수정**:
  `PER = close_price × listed_shares ÷ net_income` 공식은 **치명적인 함정**이 있습니다. KRX의 `listed_shares`는 우선주를 포함한 총 상장 주식수이며, 배당/청구권이 다릅니다. 분모인 `net_income`에 비지배주주 지분이 포함되어 있다면 분자와 분모의 정의가 파괴됩니다.
  - **수정된 계약**: 분자는 "보통주 시가총액", 분모는 L1b의 **"지배주주 순이익(Net Income Attributable to Parent)"**이어야 합니다. (L1b 매핑 시 `net_income_parent`를 별도 컬럼으로 파생해야 합니다 - 결정 1 준수).
- **Look-ahead Bias 방지 위치**:
  러너(Runner)가 재무 데이터와 가격 데이터를 조인(Join)하여 입력 데이터셋을 구성할 때 강제해야 합니다. 
  `market_date <= available_at` 조건으로 최신 가격 데이터만 필터링하여 로우(Row) 단위로 주입합니다. 공식(Formula) 함수는 주입된 날짜를 검증하는 assertion만 수행합니다.
- **키 조인 경로**:
  L1b의 `l1b_dart_corp` 테이블을 통해 `(corp_code -> stock_code)`로 매핑한 뒤, KRX 테이블과 조인합니다. 매핑이 없으면 `status = missing_market_data`로 처리합니다.

**2. 근거**
공식 함수는 상태를 가지면 안 되고, 러너는 데이터의 정합성(시간적 선후관계, 키 조인)을 책임져야 합니다. 이를 위반하는 로우는 러너 단계에서 pre-filter 되어야 공식의 순수성이 유지됩니다.

**3. 남은 위험 / 틀릴 수 있는 조건**
KRX의 상장 주식수(`listed_shares`) 변경(유상증자, 액면분할)이 재무제표의 결산일 이후에 발생했다면, 기말 주식수와 기말 순이익을 나누는 PBR 등의 지표가 꼬일 수 있습니다. (시점 일치 문제)

---

### 쟁점 E — 27개 identity conflict의 처리

**1. 권고 설계**
- **가설**: 27개 불일치의 원인은 DART API 메타데이터의 휴먼 에러(공시명 연도나 reprt_code 태깅 실수), 또는 기업의 **결산월 중도 변경**(예: 3월 결산에서 12월 결산으로 변경하여 period_months 계산 로직이 꼬인 경우)일 확률이 높습니다. L1a의 원본 payload와 `dart_filing`의 접수일자, 전년도/차년도 데이터와의 비교를 통해 확인할 수 있습니다.
- **안전한 기록(Quarantine Fixture) 형태**:
  원인을 모르는 채 진행하되, 이를 단순 통과시키거나 영구 무시하면 안 됩니다. 
  `fixtures/known_identity_conflicts.json` 파일을 두어, 27개의 `(corp_code, bsns_year, reprt_code, source_rcept_no)` 조합과 함께 `investigation_hypothesis` (조사 가설) 텍스트를 명시합니다.
- **게이트 통과 조건**:
  L2a 게이트 파서는 이 fixture를 읽어, 입력 데이터가 이 27개 조합과 정확히 매칭될 경우에만 `status = blocked_identity_conflict_known`으로 통과시킵니다. 만약 28번째冲突이 나타나면 그때부터는 전체 배치를 Fail 시킵니다.

**2. 근거**
27개를 현상으로 고정하더라도, "이 27개는 정상이다"라고 합법화하는 것이 아니라 "알려진 예외(Known Exception)이므로 지표 계산에서는 배제한다"는 계약을 코드에 명시하는 것입니다. 이렇게 하면 나중에 원인이 밝혀져 L1b가 수정되면 fixture에서 해당 조합을 지우기만 하면 됩니다.

**3. 남는 위험 / 틀릴 수 있는 조건**
28번째冲突이 합법적인 데이터 결함이 아니라 DART 시스템 오류로 인한 일시적 중복 공시일 경우 배치가 멈출 수 있습니다. 하지만 이는 파이프라인의 안전망으로서 바람직한 동작입니다.

---

### 사용자 결정 1~4 중 재고가 필요한 것

**결정 3과 4를 동시에 적용할 때의 논리적 마찰 (Strongly Recommend Reconsidering)**
결정 3에서 EPS를 버리고 `Price × Shares ÷ NetIncome`을 쓰기로 하셨습니다. 하지만 여기에 함정이 있습니다. 
1. 시가총액 주가지표(PER, PBR)는 **보통주 주가**와 **보통주 지분**을 매칭해야 합니다. KRX의 `listed_shares`에 우선주가 끼어있으므로, 정확한 계산을 위해서는 L1b에 `net_income_parent`(지배주주 순이익)와 우선주식수를 오프셋하는 로직이 무조건 필요합니다. (결정 1에 따라 L1b에 추가해야 함).
2. 결정 4(연율화)에 따라 TTM을 적용하려면, 분기별로 고정되는 주식수(`listed_shares`)와 4분기 누적 순이익(TTM Net Income)을 결합해야 하는데, 주식수는 시점(Stock)이고 순이익은 기간(Flow)이므로 L2a 지표 테이블에서는 PER 산출 시 **"산출 기준일의 시가총액"**을 별도 컬럼(`market_cap_point_in_time`)으로 명시적으로 저장해야 합니다.

위에서 제시한 설계처럼, `net_income`을 그대로 쓰지 말고 **지배주주 순이익 기반 시가총액 지표**로 공식을 변경해야 사용자 결정 3의 의도(왜곡 없는 PER)를 살릴 수 있습니다.
