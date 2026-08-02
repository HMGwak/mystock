# L2a 지표 계산 실행계획 (v2)

작성일: 2026-08-02
상태: 구현 전 승인 대기
대상: `new/mystock/`

v1 대비 변경: 사용자 결정 4건 반영, Codex·Z.ai·Grok 3자 리뷰 반영, 실측 재검증으로
27개 identity conflict의 원인 규명. 리뷰 원문은 `.notes/review-{codex,zai}.md`에 보존.

## 0. 확정된 상위 원칙

`AGENTS.md`의 "The layer flow is one-way, for data and for code"가 상위 계약이며
이 계획서는 그것을 위반할 수 없다.

1. **L2는 L1b만 읽는다.** 필요한 값이 L1b에 없으면 L1a→L1b로 먼저 파생시킨다.
   L2가 L1a를 조회하거나 원본 payload를 읽는 경로는 존재하지 않는다.
2. **import는 아래로만 향한다.** 공유 순수 로직은 최저 소비자 이하에 둔다.
3. **재구축 가능성**: L1b는 L1a만으로, L2는 L1b만으로 재구축된다. API 재호출 불필요.
4. 지표별 Python 파일은 전달받은 명시적 숫자 인자만 계산한다.
5. 최신성 또는 보고서 정체성을 증명하지 못하면 과거값을 쓰지 않고 차단한다.

## 1. 실측으로 확정된 사실

`data/db/layer1a.db` 읽기 전용 대조 결과. 계획의 모든 수치 주장은 재현 쿼리를 동반한다.

### 1.1 규모

| 항목 | 값 |
|---|---:|
| 정기공시 (정규화 후 suffix 매칭) | 49,767 |
| 그중 정정공시 | 5,943 |
| 재무행 보유 corp | 2,940 |
| `l1b_dart_corp` 대상 (KRX 최근일 매칭 상장 corp) | 2,650 |
| 재무행은 있으나 `l1b_dart_corp`에 없음 (상장폐지 등) | 301 |
| `l1b_dart_corp`에 있으나 재무행 없음 | 11 |
| CFS 조합 | 27,233 |
| OFS 조합 | 7,289 |

v1이 적은 49,538 / 5,925는 재현되지 않았다. 정규화 규칙 차이로 보이며,
**A단계 산출물에 카운트 산출 쿼리 자체를 고정**해야 재실행 해시 검증이 의미를 갖는다.

### 1.2 기간 의미 (검증 완료)

중간보고서 IS/CIS 646,359행 중 637,995행이 `thstrm_add_amount`(누적)를 별도 보유한다.
따라서 `thstrm_amount`는 **당분기 3개월 단독값**이 맞고, `period.py`의
`period_months(IS, 11012) = 3`은 정확하다. 반기보고서 IS는 H1이 아니라 **2분기 단독**이다.

CF는 YTD(11013:3 / 11012:6 / 11014:9 / 11011:12)이다. **IS와 CF는 중간보고서에서
시간 의미가 다르다.**

### 1.3 결산월 데이터의 신뢰성 — v1의 핵심 오류

**v1과 이전 리뷰 판단을 정정한다.** "비12월 결산 가설은 배제됐다"는 결론은 틀렸다.
그 검정은 `dart_company.acc_mt`로 비12월 결산사를 식별했는데, **`acc_mt` 자체가
틀린 경우가 있어 순환 논증이었다.**

재무행 보유 corp 중 사업보고서 suffix로 결산월을 확인할 수 있는 2,929곳을 조사한 결과:

| 유형 | corp 수 | 검증된 예 |
|---|---:|---|
| A. `acc_mt` ≠ 사업보고서 결산월 (단일 결산월인데 불일치) | 2 | 만호제강 `00120872` `acc_mt=12`이나 사업보고서 전부 `.06`<br>메이슨캐피탈 `00136101` `acc_mt=12`이나 전부 `.03` |
| B. 사업보고서 결산월이 복수 = **결산월 변경 이력** | 29 | 체시스 `00125576` `.06`→`.12`<br>에이텀 `01444380` `.06`→`.12`<br>`01669226` `.04`→`.10` |
| **A ∪ B** | **31** | |

별도로 **C. API 연도 라벨 불일치**가 존재한다. 코스나인 `00442455`의
`rcept_no=20260324000091`은 공시명이 `사업보고서 (2025.12)`, 접수일 `20260324`인데
재무행은 `bsns_year=2024`, `thstrm_nm='제 25 기'`다. 분류기 문제가 아니라 행 라벨 충돌이다.

영향받는 31곳은 v1이 "원인 미상"이라 한 27개 조합과 규모가 일치한다.
**27개는 원인 미상이 아니라 `acc_mt` 품질 문제와 결산월 변경 이력이다.**

### 1.4 계정 커버리지

| account_id | 행 수 | 의미 |
|---|---:|---|
| `ifrs-full_ProfitLoss` (현 `net_income` 매핑) | 217,051 | 지배 + 비지배 합계 |
| `ifrs-full_ProfitLossAttributableToOwnersOfParent` | 23,705 | 지배주주 귀속 (CFS 23,610 / OFS 95) |

CFS 조합 27,233개 중 23,591개(**86.6%**)가 지배주주순이익을 보유한다.
OFS는 비지배지분이 없어 `ProfitLoss`가 곧 지배주주순이익이다.

### 1.5 기타 확정 사실

- `rcept_no[:8] != rcept_dt`인 공시 238건 → 접수번호에서 날짜를 추정하면 안 된다.
- 최신 공시 접수번호가 재무행에 없는 조합 163개 (첨부정정 143 / 기재정정 12 / 기타 8).
- DART 재무 API는 정정 후 재호출해도 이전 `rcept_no`와 동일 payload를 반환하는 사례가
  `new/HANDOFF.md`에 실증되어 있다. **재호출 성공은 최신값을 보장하지 않는다.**
- `l1b_dart_fs_is.eps_basic/eps_diluted`는 `REAL`이고 `accounts.py`가 `float()`로
  변환한다. 이는 §9의 float 금지 계약과 직접 충돌한다.

### 1.6 시가총액과 우선주 — L1b의 구조적 결손

L1a `krx_daily_quote.mktcap`에는 실제 시총 값이 있고 `tdd_clsprc × list_shrs`와
**2,763/2,763 전수 일치**한다. L1b가 이를 드롭한 것은 재계산 가능하므로 타당하다.
단 이는 **종목(issue)별 시총**이다.

`l1b_krx_price_daily`는 `isu_cd`가 `dart_corp.stock_code`와 일치하는 행만 남기므로
**우선주가 통째로 사라진다.**

| 구분 | 종목 수 |
|---|---:|
| KRX 최근일(2026-07-31) 전체 | 2,763 |
| 보통주 (L1b에 남음) | 2,650 |
| **우선주 (L1b에서 배제됨)** | **113** |
| 우선주 보유 회사 | 98곳 (그중 14곳은 2종 이상) |

삼성전자 실측: 보통주 1,534,648,134,600,000 + 우선주 153,252,899,773,000
= 1,687,901,034,373,000. **보통주만 쓰면 9.1% 과소평가.**

**우선주 → 보통주 연결은 안전하게 가능하다:**

- 우선주 113개 **전부** 앞 5자리가 보통주 코드와 일치. **고아 0건.**
- 보통주 2,650개는 끝자리가 **전부 `0`**이고 앞 5자리에 **중복 없음**.
- 113개 전부 진짜 우선주(`우`/`우B`/`우C`/`전환우`, 끝자리 5·7·9·K·L).
  신주인수권증서 등 비지분 종목이 섞여 있지 않다.

따라서 앞 5자리가 회사 식별자로 작동한다. 다만 이는 **KRX 종목코드 관례**이므로
추정이 아니라 **매 빌드 계약 검증**으로 고정한다 (§1.7).

### 1.7 종목코드 연결 계약 (매 빌드 검증)

다음 3개가 모두 성립하지 않으면 L1b 빌드를 실패시킨다. 하나라도 깨지면
앞 5자리 연결 전제가 무너진 것이므로 추정으로 넘어가지 않는다.

```text
1. dart_corp 매칭 보통주의 끝자리가 전부 '0'
2. 보통주 앞 5자리에 중복 없음
3. dart_corp 비매칭 종목의 앞 5자리가 전부 보통주와 매칭 (고아 0건)
```

## 2. 사용자 결정과 그 정제

### 결정 1 — L2는 L1b만 참조한다
3자 리뷰 전원 "재고 불필요". 그대로 확정.

정제: TTM 등 여러 L1b 행을 조합하는 계산은 runner가 수행하되 **구성 행 전부를
provenance에 남긴다**. 조합 결과를 L1b 파생 사실로 물질화하는 것도 허용되나 v1은 아니다.

### 결정 2 — 레이어 의존은 단방향
3자 리뷰 전원 "재고 불필요". 그대로 확정.

정제: 공유 순수 모듈의 위치는 **`new/mystock/domain/`**으로 한다.
Z.ai가 제안한 신규 최상위 `core_contracts/` 패키지는 채택하지 않는다 — Codex 지적대로
시간이 지나면 DB 접근과 설정 객체가 흘러드는 잡동사니 패키지가 되기 쉽다.

### 결정 3 — EPS float 회피
방향은 유지하되 **계약을 보강한다.** 3자 모두 "이름만 PER이라 부르면 안 된다"고 지적했다.

- Z.ai의 근거(우선주가 `listed_shares`에 섞임)는 **틀렸다.** KRX `list_shrs`는
  종목별 값이다 (삼성전자 보통주 58.5억주 / 우선주 8.0억주는 별개 행).
- 그러나 **정반대 방향의 더 큰 문제가 있다**: `l1b_krx_price_daily`는 우선주를
  아예 버리므로 회사 총시총을 만들 수 없다 (§1.6). 우선주 보유 98개사에서
  시총이 체계적으로 과소평가된다 (삼성전자 9.1%).
- 실제 분모 문제는 **귀속 주체 불일치**다. 분자가 전체 지분가치인데 분모가
  지배+비지배 합계 순이익이면 정의가 어긋난다.
- 따라서 결정 1에 따라 **L1a→L1b로 두 가지를 먼저 파생**시킨다:
  `l1b_krx_market_cap_daily.total_market_cap` (§10.3)과
  `l1b_dart_fs_is.net_income_parent` (§1.4에서 86.6% 커버리지 확인).
  그 위에서만 `price_to_earnings_ratio` 이름을 쓴다.
- `eps_basic/eps_diluted`는 valuation 입력에서 **완전히 제외**한다. 컬럼 자체는
  L1b에 남기되 레지스트리가 참조를 금지한다.

### 결정 4 — 연율화 — **문구를 좁힌다**
3자 모두 "연율화가 표준"을 `×4`로 읽으면 설계 결함이라고 지적했다. 결정문을 다음으로 대체한다.

> 중간보고서 flow는 **단순 배수 연율화(`×4`, `×2`)를 금지**한다.
> flow ÷ flow 지표(마진율)는 분자·분모 기간이 같으므로 연율화 없이 그대로 계산한다.
> flow ÷ stock 지표(ROE, ROA, 회전율)는 **연간(11011) 또는 TTM**으로만 정규화한다.
> v1은 TTM을 지원하지 않고 **연간 전용**으로 시작한다.

근거: 계절성이 큰 한국 기업에서 3개월 × 4는 실제 연간 수익성과 다르다. 적자 분기가
끼면 부호까지 뒤집힌다.

## 3. 선행 작업 — 보고서 정체성과 결산월 (신설)

§1.3이 v1 계획의 전제를 무너뜨렸으므로 새 선행 단계가 필요하다.

**`l1b_dart_corp.fiscal_month`(최신 `acc_mt`)로 모든 과거 보고서의 정체성을
증명한다는 전제는 데이터와 충돌한다.**

### 3.1 결산월의 두 가지 grain을 분리한다

| 용도 | 소스 | 위치 |
|---|---|---|
| 현재 결산월 (스크리닝·표시용) | `dart_company.acc_mt` 최신 | `l1b_dart_corp.fiscal_month` (기존 유지) |
| **보고서 정체성 판정용 결산월** | 해당 보고서 체인에서 관측된 suffix 월 | **신설** `l1b_dart_filing.identity_fiscal_month` |

정체성용 결산월은 회사 단위가 아니라 **보고서/연도 grain**으로 L1b에 파생한다.
결산월 변경 이력 29곳은 이 분리 없이는 원리적으로 처리 불가능하다.

### 3.2 `l1b_dart_filing` 확장

```sql
report_suffix_year      TEXT     -- 공시명에서 추출한 YYYY
report_suffix_month     TEXT     -- 공시명에서 추출한 MM
identity_fiscal_month   INTEGER  -- 해당 보고서 체인에서 증명된 결산월 (1-12)
identity_status         TEXT     -- proven | conflict | unmapped
identity_reason         TEXT     -- reason_code (아래)
```

`identity_reason` 값:

A단계(여러 공시를 가로질러 판정, `l1b_dart_filing` grain):

```text
ACC_MT_MISMATCH      -- acc_mt와 사업보고서 suffix 결산월이 다름
FISCAL_CHANGE        -- 사업보고서 결산월이 기간별로 바뀜
API_YEAR_MISMATCH    -- 공시명 연도와 재무행 bsns_year 불일치 (코스나인 유형)
RECEIPT_INVALID      -- rcept_dt 형식 위반
NO_FISCAL_EVIDENCE   -- 사업보고서가 없어 결산월을 증명할 수 없음
```

0단계(`domain.periodic_report_identity`, 공시 1건 순수 판정):

```text
UNMAPPED_SUFFIX        -- 정기보고서 이름 형식이 아님 (월 범위 위반 포함)
PERIOD_MONTH_CONFLICT  -- suffix 월이 결산월 기준 기대 월과 다름
QUARTER_MONTH_CONFLICT -- 분기보고서인데 결산월+3/+9 어느 쪽도 아님
INVALID_FISCAL_MONTH   -- fiscal_month가 1..12 정수가 아님
```

**두 집합은 grain이 다르다.** 0단계 순수 함수는 공시 1건만 보므로 A단계 코드를
만들 수 없고, 그 반대도 아니다. 모듈 docstring에 자신이 내는 코드 집합을 명시한다.

### 3.3 정체성 판정 규칙

v1은 분기보고서 규칙만 적어 **사업·반기의 월 검증을 빠뜨렸다.** 그 결과 0단계
구현이 `ACC_MT_MISMATCH`를 원리적으로 탐지할 수 없었다. 규칙을 전 종류로 확장한다.

```text
사업보고서 → 11011,  suffix_month == identity_fiscal_month           이어야 함
반기보고서 → 11012,  suffix_month == identity_fiscal_month + 6 (mod 12) 이어야 함
분기보고서 → 11013,  suffix_month == identity_fiscal_month + 3 (mod 12)
           또는 11014,  suffix_month == identity_fiscal_month + 9 (mod 12)
```

**모든 종류에 대해** 다음을 강제한다. 오프셋 산술을 중복 구현하지 않고
`domain/period.py`의 `period_end`를 재사용해 두 곳의 결과가 어긋날 수 없게 한다.

```python
period_end(suffix_year, reprt_code, fiscal_month).month == int(suffix_month)
```

불일치 시 `PERIOD_MONTH_CONFLICT`. 분기보고서에서 두 후보 모두 실패하면 더 구체적인
`QUARTER_MONTH_CONFLICT`. **가까운 분기로 보정하지 않고, 실패를 `None`으로 삼키지 않는다.**

실측 근거 — 전체 정기공시를 `acc_mt` 기준 오프셋으로 집계한 분포:

| 보고서 | +0 | +3 | +6 | +9 |
|---|---:|---:|---:|---:|
| 사업보고서 (14,538) | **99.1%** | 0.2% | 0.6% | 0.2% |
| 반기보고서 (8,833) | 0.1% | 0.8% | **98.3%** | 0.8% |
| 분기보고서 (19,964) | 0.1% | **57.1%** | 0.1% | **42.8%** |

잔여분(사업 +6이 91건 등)이 §1.3의 31개 이상치다. **사업·반기 월 검증이 바로
그 탐지 메커니즘이다.**

### 3.3.1 이 판정은 "증명된 결산월"을 전제한다

월 검증을 전 종류에 넣어도 **분기보고서의 1Q/3Q 역전은 막지 못한다.** 실증
(만호제강 `00120872`, `acc_mt=12`이나 실제 결산월 6):

| 입력 | `fiscal_month=6` (참) | `fiscal_month=12` (acc_mt) | DART 실제 |
|---|---|---|---|
| `분기보고서 (2025.09)` | 11013 | **11014** | **11013** |
| `분기보고서 (2026.03)` | 11014 | **11013** | **11014** |

틀린 결산월에서도 `+9 mod 12`가 우연히 맞아떨어져 **conflict 없이 답이 뒤집힌다.**
예외도 경고도 없는 확신에 찬 오답이며, `missing`보다 위험하다.

따라서 계약을 못박는다:

> `resolve_identity`의 `fiscal_month`는 **증명된** 결산월이어야 한다.
> `dart_company.acc_mt`를 그대로 넘기는 것은 금지다.

### 3.3.2 증명된 결산월은 두 증거의 합의로 정한다

`dart_company.acc_mt`가 결산월의 **지정된 필드**다. 이를 버리고 보고서 이름 파싱을
진실로 삼는 설계는 채택하지 않는다. 그러나 `acc_mt` 단독도 채택하지 않는다.

**전제 사실**: `dart_company`는 corp당 행이 **정확히 1개**다 (3,981 corp / 3,981 행).
이력이 없으므로 "공시 시점의 `acc_mt`"라는 개념 자체가 존재하지 않는다.
그리고 `acc_mt`가 낡은 게 아니라 **틀린** 회사가 있다 — 만호제강은 사업·반기·분기가
모두 일관되게 6월 결산인데 `acc_mt=12`다.

전수 대조 결과 (34,346건, DART가 실제 반환한 `reprt_code`와 비교):

| 설계 | 일치 | **오답** | 차단 |
|---|---:|---:|---:|
| A. `acc_mt` 단독 | 34,183 | **163** | 0 |
| B. 사업보고서 suffix 단독 | 34,120 | 0 | 226 |
| **C. 둘이 일치할 때만 채택** | **34,096** | **0** | **250** |

A안은 163건을 **조용히 틀린다** — 차단이 아니라 확신에 찬 오답이다.
B안은 지정된 필드를 버린다.

**C안을 채택한다.** B 대비 추가 차단은 24건(0.07%)뿐이고, 지정 필드를 증거로
유지하면서 §0의 "증명 못하면 차단" 원칙과 같은 모양이 된다.

A단계 유도 순서:

1. 회사별 **사업보고서 suffix 월** 집합을 만든다
2. suffix 월이 단일하고 `acc_mt`와 **일치하면** → `identity_fiscal_month` 확정
3. 단일한데 `acc_mt`와 **다르면** → `ACC_MT_MISMATCH`, 차단.
   suffix를 신뢰해 통과시키지 않는다 (24건)
4. suffix 월이 **복수면** → `FISCAL_CHANGE`, 차단.
   회계연도별 분리는 아래 3.3.3 (214건)
5. 사업보고서가 없어 교차검증이 불가하면 → `NO_FISCAL_EVIDENCE`, 차단.
   `acc_mt` 단독으로 대체하지 않는다 (12건)

### 3.3.3 결산월 달력 — L1b 갭필링 (채택)

§3.3.2의 C안은 결산월을 **회사 단위**로 잡아 결산월 변경 이력 회사를 통째로
차단했다. 이를 **(회사, 회계연도) grain의 달력 테이블**로 바꾼다.

전수 비교 (34,346건):

| 설계 | 일치 | 오답 | 차단 |
|---|---:|---:|---:|
| A. `acc_mt` 단독 | 34,183 | **163** | 0 |
| B. suffix 단독 | 34,120 | 0 | 226 |
| C. 회사 단위 합의 | 34,096 | 0 | 250 |
| **D. 회계연도별 달력 + 검증된 이월** | **34,144** | **0** | **202** |

D를 채택한다. C보다 48건을 더 회수하면서 오답은 0을 유지한다.

```sql
CREATE TABLE l1b_dart_fiscal_calendar (
    corp_code        TEXT    NOT NULL,
    bsns_year        TEXT    NOT NULL,
    fiscal_month     INTEGER NOT NULL CHECK (fiscal_month BETWEEN 1 AND 12),
    period_end       TEXT    NOT NULL,   -- 회계연도 종료일
    period_start     TEXT    NOT NULL,
    period_months    INTEGER NOT NULL,   -- 전환 연도는 12가 아닐 수 있다
    source           TEXT    NOT NULL,   -- annual_report | carried_forward
    evidence_rcept_no TEXT,              -- 근거 사업보고서 (source=annual_report)
    acc_mt_observed  INTEGER,            -- 대조에 쓴 dart_company.acc_mt
    verified_filings INTEGER NOT NULL,   -- 이 결산월로 설명된 해당 셀 공시 수
    PRIMARY KEY (corp_code, bsns_year)
) STRICT;
```

차단된 셀은 이 테이블에 넣지 않고 `l1b_identity_quarantine`(§3.4)에 기록한다.
**달력에 없는 셀은 계산 대상이 아니다** — 상태 행을 남겨 downstream이 오용하지 않게 한다.

### 3.3.3.1 유도 알고리즘

셀 = `(corp_code, bsns_year)`. 재무행이 존재하는 셀이 대상이다 (실측 11,087개).

```text
1. 근거 수집
   그 셀의 사업보고서(11011) 공시명 suffix 월 → fiscal_month 후보
   후보가 2개 이상이면 차단 (실측 0건)

2. 셀 정합성 검증  ← 오답을 0으로 만드는 핵심
   후보 fiscal_month가 그 셀의 **모든** 공시를 설명하는지 확인한다.
   각 공시에 resolve_identity(report_nm, fiscal_month)를 적용해
   DART가 반환한 reprt_code와 전부 일치해야 한다.
   하나라도 어긋나면 채택하지 않는다.
   → source = annual_report (실측 8,071셀)

3. 갭필링 (사업보고서가 아직 없는 셀)
   다음을 모두 만족할 때만 직전 확정 연도의 fiscal_month를 이월한다.
     a. 직전 연도가 확정되어 있다
     b. 그 회사에 결산월 변경 이력이 없다
     c. dart_company.acc_mt와 일치한다
     d. **그 셀의 모든 공시를 설명한다** (2번과 동일한 검증)
   → source = carried_forward (실측 2,902셀)

4. 위 어느 것도 아니면 차단
```

3-d가 결정적이다. 이월값을 **가정하지 않고 그 해 공시로 검증**한다. 실제로 5개 회사가
여기서 걸렸다 — 이월값 11월인데 `반기보고서 (2026.02)`가 관측돼 모순이다
(11+6=5월이어야 함). 결산월을 바꾸는 중인데 아직 사업보고서가 없는 경우이며,
가정했다면 조용히 틀렸을 셀이다.

### 3.3.3.2 갭의 실제 구조

갭 2,954셀의 분포를 보면 이 설계가 왜 이 모양이어야 하는지 드러난다.

| 회계연도 | 전체 셀 | 사업보고서로 증명 | 갭 |
|---|---:|---:|---:|
| 2023 | 2,696 | 2,669 | 27 |
| 2024 | 2,797 | 2,760 | 37 |
| 2025 | 2,837 | 2,677 | 160 |
| **2026** | 2,757 | **27** | **2,730** |

갭의 92%가 **당해연도**다 — 분기·반기는 나왔지만 사업보고서가 아직 안 나온
정상 상태다. 따라서 필요한 건 과거 구간의 보간이 아니라 **직전 연도로부터의 이월**이다.
실제로 양쪽 인접 연도가 존재하는 보간 케이스는 **0건**이었다.

최종 커버리지: **10,973 / 11,087 셀 (99.0%)**, 차단 114셀.

차단 사유:

| 사유 | 셀 |
|---|---:|
| 이전 연도 근거 없음 (신규 상장 등) | 109 |
| 연간 근거가 셀 내 다른 공시와 모순 | 62 |
| `acc_mt` 불일치 | 3 |
| 결산월 변경 이력 회사의 미확정 연도 | 2 |

### 3.3.4 파싱은 한 번만, 결과는 필드로

보고서 이름 파싱이 매 계산마다 반복되면 안 된다. 파싱은 **L1a→L1b 파생에서 한 번만**
일어나고, 결과는 `l1b_dart_filing.identity_fiscal_month`와 그 근거
(`identity_status`, `identity_reason`)로 물질화된다.

L2를 포함한 모든 하위 소비자는 **필드를 읽을 뿐 이름을 다시 파싱하지 않는다.**
결산월은 결국 L1b의 기업·공시 정보에 필드로 존재하되, **검증된 버전**이다.

최신 접수 선택:

```text
ORDER BY validated rcept_dt DESC, rcept_no DESC
```

- `rcept_dt`는 `YYYYMMDD` 형식이어야 한다.
- `rcept_no`는 **같은 접수일 내 순서 구분에만** 사용한다.
- `rcept_no[:8]`을 날짜로 해석하지 않는다 (238건 반례).
- 분류 불가 행은 조용히 제외하지 않고 차단 원장에 기록한다.

### 3.4 quarantine 원장 — 현상보존 금지

원인 미확정 건은 fixture에 박아 "정상 예외"로 합법화하지 않는다. 파생 테이블을 둔다.

```sql
CREATE TABLE l1b_identity_quarantine (
    corp_code            TEXT NOT NULL,
    bsns_year            TEXT NOT NULL,
    reprt_code_financial TEXT,
    rcept_no             TEXT NOT NULL,
    report_nm            TEXT NOT NULL,
    report_suffix_year   TEXT,
    report_suffix_month  TEXT,
    acc_mt_latest        INTEGER,
    inferred_fiscal_month INTEGER,
    reason_code          TEXT NOT NULL,
    evidence_json        TEXT CHECK (json_valid(evidence_json)),
    detector_version     TEXT NOT NULL,
    resolution_status    TEXT NOT NULL,  -- open | explained_blocked | fixed_in_l1b | wont_fix
    resolution_note      TEXT,
    unblock_criterion    TEXT,           -- 기계 판정 가능한 해제 조건
    PRIMARY KEY (corp_code, bsns_year, rcept_no)
) STRICT;
```

- `unblock_criterion`이 없는 항목은 리뷰 부채로 집계한다.
- 테스트는 `reason_code`별 최소 1개 golden + "open 건수 ≤ 봉인 상한"으로 한다.
- **anomaly를 정상으로 승인하는 테스트는 만들지 않는다.**

## 4. 모듈 배치 (결정 2 준수)

```text
new/mystock/
├── domain/                              # 레이어중립 순수 패키지 — I/O 전면 금지
│   ├── period.py                        # db/derive/period.py에서 이동
│   ├── periodic_report_identity.py      # 신설: report_nm + fiscal_month → Identity | Conflict
│   └── amounts.py                       # 신설: Decimal 파싱, float 거부
├── db/
│   ├── derive/
│   │   ├── filing.py                    # domain.periodic_report_identity 사용
│   │   ├── accounts.py                  # 최신성 게이트 적용
│   │   └── period.py                    # 제거 (domain으로 이동)
│   ├── ingestion/                       # domain만 import 가능
│   └── storage/layer1b.sql
├── l2a/
│   ├── filing/correction_freshness_audit.py
│   ├── input/
│   │   ├── financial_input_loader.py
│   │   ├── market_input_loader.py
│   │   └── numeric_validation.py        # domain.amounts 위임
│   ├── calculation/
│   │   ├── calculation_result.py
│   │   ├── input_fingerprint.py
│   │   ├── indicator_definition.py
│   │   ├── indicator_registry.py
│   │   └── calculation_runner.py
│   ├── publication/result_publisher.py
│   └── formulas/
│       ├── profitability/{operating_profit_margin,return_on_equity,return_on_assets}.py
│       ├── solvency/debt_to_equity_ratio.py
│       ├── growth/
│       ├── cash_flow/free_cash_flow.py
│       └── valuation/{price_to_earnings_ratio,price_to_book_ratio,...}.py
└── presentation/cli.py
```

의존 방향:

```text
domain  ←  db.ingestion
domain  ←  db.derive
domain  ←  l2a
db.derive(테이블) ←(데이터만)← l2a
```

`l2a`는 `db.ingestion`과 `db.derive`의 **함수를 import하지 않는다.** L1b **테이블**만 읽는다.

### 4.1 순수성 강제 (3중)

`new/tests/l2a/test_purity_contract.py`:

1. **AST import 검사** — `domain/`과 `l2a/formulas/`에서 금지:
   `sqlite3`, `pathlib`, `httpx`, `requests`, `os`, `time`, `datetime`(now 계열),
   `mystock.db`, `mystock.l2a.input`
2. **호출 검사** — `open(`, `.connect(`, `date.today`, `datetime.now` 금지
3. **import graph 검사** — `domain → db|l2a`, `db.derive → l2a` 역방향 edge 부재

Z.ai가 지적한 `importlib` 우회는 정적 검사로 못 막으므로, `domain/`과
`l2a/formulas/`에서 `importlib` 자체를 금지 목록에 포함한다.

## 5. 연율화와 기간 정렬 (결정 4 정제 반영)

### 5.1 레지스트리 선언 필드

```text
indicator_code
table_name
formula_version
subject_scope          : financial_only | market_joined
period_policy          : annual_only | same_period | ttm_quarters
flow_semantics         : annual | standalone_quarter | ytd
annualization          : none | ttm          -- 'simple_scale'은 레지스트리가 거부
period_alignment       : same_period_end | same_start_end | not_required
stock_policy           : none | end_bs | average_prior_annual
interim_result         : not_applicable | eligible
numerator_statement    : IS | BS | CF | MARKET
denominator_statement  : IS | BS | CF | MARKET
required_inputs
output_unit
formula_callable
```

`annualization = simple_scale`는 **레지스트리 로드 시 예외**로 거부한다. 값 자체를
받지 않음으로써 `×4` 연율화가 코드에 들어올 경로를 없앤다.

### 5.2 v1 계산 정책

| 지표 유형 | `period_policy` | 근거 |
|---|---|---|
| 영업이익률, 순이익률, 매출총이익률 | `same_period` | 분자·분모 같은 IS 기간 → 연율화 계수 상쇄. 중간보고서도 계산 가능 |
| ROE, ROA, 자산회전율 | `annual_only` | flow ÷ stock. v1은 11011만. TTM은 v2 |
| 부채비율, 유동비율 | `same_period` | BS 시점 ÷ BS 시점, 기간 개념 없음 |
| 영업현금흐름/순이익 | `annual_only` | IS 3m vs CF YTD 불일치 (§1.2) |
| TTM 계열 | **v1 미지원** | |

### 5.3 IS × CF 결합 규칙

두 입력의 `period_start`, `period_end`, `period_months`가 **모두 일치해야** 결합한다.
중간보고서는 IS=3m, CF=YTD이므로 일치하지 않는다.

결과 상태는 `blocked_cross_statement_mismatch`가 **아니라**
`not_applicable / cross_statement_period_mismatch`다. 데이터 결함이 아니라 정책상 제외이기 때문이다.

### 5.4 결과 basis 표기

`annual_only`와 `same_period` 지표가 한 테이블에 섞이면 사용자가 비교 기준을 혼동한다.
모든 지표 테이블에 `basis TEXT NOT NULL CHECK (basis IN ('annual','quarter','ttm'))`를 둔다.

### 5.5 TTM 도입 조건 (v2)

v1에서 구현하지 않지만 계약은 미리 못박는다.

- 4개 연속 분기가 모두 `eligible`
- 각 분기의 `period_start`/`period_end`가 정확히 연결 (달력 연속성 검증)
- Q4가 별도 행으로 없으면 `연간 − Q1 − Q2 − Q3`으로 **L1b에서 먼저 파생** (결정 1)
- 어느 하나라도 누락이면 `missing`, 추정하지 않음
- 결산월 변경 연도(§1.3 B유형 29곳)는 TTM/전기비교 정의가 깨지므로 `not_applicable`

## 6. 최신성 게이트 (쟁점 C)

### 6.1 실패를 두 종류로 분리한다

Codex와 Grok이 독립적으로 같은 결론에 도달했다. v1의 "차단 1건이라도 있으면 전체 실패"는
163+27건이 상존하므로 기본 명령이 **영구히 red**가 된다 — fail-fast가 아니라 상시 경보 마비다.

| 종류 | 예 | 기본 동작 |
|---|---|---|
| **계약/엔지니어링 실패** | 매핑 충돌, 통화 혼재, BS/IS/CF 접수번호 불일치, 레지스트리 계약 위반, DDL 불일치 | **항상 fail-fast.** exit 2, 발행 롤백 |
| **데이터 최신성/정체성 미증명** | `blocked_stale`, `blocked_identity_conflict`, `freshness_unproven` | 차단 원장 기록, 해당 키는 지표 테이블에 **미발행**, exit 0 |

Z.ai가 제안한 "실패율 5% 임계치"는 채택하지 않는다. 스스로 인정했듯 시총 상위
기업이 전부 차단돼도 통과하는 구멍이 있다.

### 6.2 기본 범위를 좁혀 fail-fast를 실사용 가능하게 한다

```text
mystock-l1 l2a build
```

1. 기본 `scope = latest_by_definition`
   - `annual_only` 지표: 법인별 최신 사업보고서 슬롯만
   - `same_period` 지표: 법인별 최신 period-end 슬롯만
2. 대상 범위 전수 감사 → 차단 원장 갱신
3. `eligible`만 계산·원자적 발행
4. 종료 시 eligible / blocked_by_reason 요약 출력
5. 계약 실패가 하나라도 있으면 exit 2, 발행 롤백

과거 anomaly는 현재 실행을 막지 않는다. 단 **최신 슬롯 자체에 anomaly가 있으면
기본 명령도 실패해야 한다** — 이는 설계 결함이 아니라 최신 데이터의 미해결 문제다.

### 6.3 옵션

```text
--scope all_periods          # 이력 전체 재계산 (명시 필요)
--strict                     # scope 내 blocked > 0 이면 발행 전 실패
--fail-on-block-delta        # 봉인 baseline 대비 blocked 집합 변화 시 실패 (CI용)
--only <indicator_codes>
--universe FILE|NAME         # 범위를 줄여 --strict를 실사용 가능하게
```

### 6.4 baseline은 건수가 아니라 지문으로 고정한다

```text
blocked_baseline_version
blocked_keys_sha256      -- sorted (corp, year, code, reason) canonical JSON의 SHA-256
allowed_reason_codes
approved_at
approved_by
policy_version
l1b_input_fingerprint
```

- 자동 baseline 생성 **금지**. 명시적 승인 명령으로만 추가.
- baseline 변경은 코드 리뷰 대상이며 `reason_code` 단위 diff를 남긴다.
- "건수 증가분" 비교는 하지 않는다 — 같은 수로 내용이 바뀌는 경우를 놓친다.

### 6.5 부분 발행의 가시성

기본이 부분 발행이므로 스크리너가 "깨끗한 전체 시장"으로 착각할 위험이 생긴다.
- 차단 보고서를 지표 테이블에 상태 행으로 넣지 않는다 (downstream 오용 방지).
- 대신 CLI 요약과 `l2a_compute_run` 메타에 **blocked 비율을 필수 기록**한다.

## 7. 상태 모델

계산 전 게이트:

```text
eligible
blocked_stale
blocked_identity_conflict
blocked_receipt_invalid
blocked_cross_statement_mismatch
blocked_mapping_conflict
missing_payload
freshness_unproven
```

계산 결과:

```text
ok
missing
not_applicable
invalid_input
```

구분 원칙:
- 게이트 차단은 계산 **전**에 발생하고, 차단된 보고서에는 계산 함수를 호출하지 않는다.
- `missing`은 eligible 보고서 안에서 필요한 계정값이 정상적으로 비어 있을 때만.
- 잘못된 타입, 충돌, 혼합 통화, 중복 출처는 예외로 처리한다.
- 정책상 제외(§5.3)는 `not_applicable`이지 `blocked_*`가 아니다.

## 8. 계산 가능 조건

```text
identity proven (identity_status = 'proven')
AND latest receipt fields valid
AND latest filing receipt exists in captured financial rows
AND selected L1b statement rows use that receipt
AND all present BS/IS/CF rows use one receipt
AND required formula inputs are present and type-valid
AND period_policy가 요구하는 모든 기간이 독립적으로 eligible
AND (market_joined인 경우) stock_code 매핑과 market_date 계약 충족
```

정정 유형별 처리 — 숫자 변경 여부를 추정하지 않는다:

| 유형 | 처리 |
|---|---|
| 기재정정 | 최신 payload 확인까지 차단 |
| 첨부정정 | 값이 같을 가능성이 높아도 최신 payload 미확인이면 차단 |
| 첨부추가 | 최신 payload 미확인이면 차단 |
| 정정명령부과 | 후속 정정 포함 체인 끝까지 확인, 최신 payload 없으면 차단 |

첨부정정 과잉 차단은 의도된 보수적 동작이다. 다만 §6.1에 따라 이는 **경보이지
프로세스 실패가 아니다.**

## 9. 계산식 계약

```python
def calculate(
    *,
    operating_profit: DecimalLike,
    revenue: DecimalLike,
) -> CalculationResult:
    ...
```

허용 입력 타입: `int | str | Decimal`

`domain/amounts.py`의 공용 변환기가 거부하는 것:
`None`, 빈 문자열, 날짜·시간, `bool`, **`float`**, `NaN`, `Infinity`,
쉼표 제거 후에도 숫자가 아닌 문자열.

공식 파일 금지사항: SQLite import, DB·파일·환경변수 접근, 네트워크, 현재 날짜 조회,
기간 선택, 최근값 선택, 계정명 매핑, 누락값 0 대입, 가까운 거래일 선택,
예외를 `None`으로 바꾸기, **연율화 배수 적용**.

기간 정렬·TTM 합산·최신성 검사는 전부 **runner의 책임**이다.

## 10. 시간축과 테이블

### 10.1 재무기간 지표

키: `(corp_code, bsns_year, reprt_code)`
시간 컬럼: `period_start`, `period_end`, `period_months`, `fs_div`, `source_available_at`

BS는 시점, IS 사업보고서는 12개월 flow, IS 중간보고서는 3개월 flow,
CF 사업보고서는 12개월 flow, CF 중간보고서는 YTD flow. **섞지 않는다.**

### 10.2 시장 결합 지표

키: `(stock_code, bsns_year, reprt_code, market_date)`

조인 경로 (단일 경로로 고정):

```text
l1b_dart_fs_* (corp_code)
  → l1b_dart_corp (corp_code → stock_code)
  → l1b_krx_price_daily      (stock_code, trade_date = market_date)   -- 보통주 주가
  → l1b_krx_market_cap_daily (stock_code, trade_date = market_date)   -- 총시총 (§10.3)
```

실패 모드:

| 조건 | 결과 |
|---|---|
| `l1b_dart_corp`에 corp 없음 (§1.1의 301곳) | `missing / missing_market_data` |
| 해당 `market_date`에 시세 없음 | `missing / missing_market_data` — **대체일 탐색 금지** |
| 우선주가 있는데 해당일 우선주 시세 결측 (`total_market_cap IS NULL`) | `missing / missing_market_data` — **0으로 채우지 않음** |
| `market_date < source_available_at` | `invalid_input / lookahead_market_date` |
| 재무가 ineligible | 계산 안 함 (게이트 단계) |

`market_date`는 실제 전달된 거래일이어야 한다. 주말·휴일에 직전 거래일을 자동 선택하지 않는다.
"2025년 PER"만으로는 계산하지 않는다.

**look-ahead 강제 위치는 runner/loader다.** 공식은 날짜 비교를 하지 않는다.
`available_at`이 날짜 단위이므로 같은 날 종가가 공시 이후임을 증명할 수 없다.
따라서 안전한 기본값은 **`market_date > source_available_at`** (같은 날 제외)이다.

provenance에 `corp_code`를 필수로 남긴다.

### 10.3 총시가총액 파생 (신설, L1b)

§1.6에 따라 회사 총시총은 현재 L1b로 계산할 수 없다. 결정 1에 따라
**L1a→L1b로 먼저 파생**시킨다. L2가 L1a의 우선주 행을 직접 읽는 것은 금지다.

`l1b_krx_price_daily`는 **그대로 둔다** — PER 분자의 "주가"는 보통주 주가여야 하고,
이 테이블의 "보통주만"이라는 의미는 그 자체로 옳다. 대신 파생 테이블을 신설한다.

```sql
CREATE TABLE l1b_krx_market_cap_daily (
    stock_code           TEXT    NOT NULL,  -- 보통주 코드, l1b_dart_corp 조인 키
    trade_date           TEXT    NOT NULL,
    common_market_cap    INTEGER NOT NULL,  -- 보통주 시총
    preferred_market_cap INTEGER,           -- 우선주 합계, 우선주 없으면 0, 결측이면 NULL
    total_market_cap     INTEGER,           -- common + preferred, 결측 전파 시 NULL
    preferred_issue_count INTEGER NOT NULL,
    preferred_issues_json TEXT CHECK (json_valid(preferred_issues_json)),
    PRIMARY KEY (stock_code, trade_date)
) STRICT;
```

규칙:

- 우선주는 `isu_cd[:5]`가 보통주와 일치하는 종목으로 식별한다 (§1.6·§1.7).
- 우선주가 없는 회사는 `preferred_market_cap = 0`, `total = common`.
- **우선주 종목이 존재하는데 해당 거래일 시세가 없으면 `preferred_market_cap`과
  `total_market_cap`은 `NULL`이다. 0으로 채우지 않는다.** (AGENTS.md의 결측 보존 규칙)
- `preferred_issues_json`에 구성 종목코드와 각 시총을 남겨 provenance를 추적 가능하게 한다.
- §1.7 계약 3종이 깨지면 이 테이블을 만들지 않고 빌드를 실패시킨다.

### 10.4 PER 계약

```text
per = total_market_cap ÷ net_income_parent    # Decimal, EPS·float 경로 없음
```

- 분자는 §10.3의 `l1b_krx_market_cap_daily.total_market_cap` — **우선주 포함 총시총**.
  보통주 시총만 쓰면 우선주 보유 98개사에서 체계적으로 과소평가된다 (삼성전자 9.1%).
- 분모는 §2 결정 3에 따라 신설되는 `l1b_dart_fs_is.net_income_parent`.
  총시총(전체 지분가치)과 지배주주 귀속 순이익이 귀속 주체 면에서 대응한다.
- `period_policy = annual_only` (v1). 중간 IS 3m을 그대로 나누지 않는다.
- `net_income_parent <= 0` → `not_applicable / non_positive_earnings`
- `total_market_cap IS NULL` (우선주 시세 결측) → `missing / missing_market_data`
- PBR·PSR·PCR도 동일하게 `total_market_cap`을 분자로 쓴다.

문서와 `reason_code`에 남길 한계 (숨기지 않는다):

| 항목 | 이 스키마에서의 사실 |
|---|---|
| 우선주 | §10.3 파생으로 **총시총에 포함됨** |
| 자기주식 | KRX `list_shrs`는 상장주식수. 자기주식 차감 여부가 L1b에 없음 |
| CFS/OFS | 보고서 단위 CFS 우선 |
| 액면분할 | 가격 미조정. **분할 전후 시계열 PER 비교 금지** |
| 시점 불일치 | 기말 상장주식수 vs 기간 가중평균 주식수 차이 |
| 우선주 배당 | 우선주 배당 차감 없이 지배주주 순이익 전체를 사용 |

### 10.5 공통 결과 컬럼

```text
value_text
unit
basis                    -- annual | quarter | ttm
status
reason_code
formula_version
source_rcept_no
source_rcept_date
source_correction_kind
source_available_at
input_fingerprint
provenance_json
compute_run_id
```

```sql
CHECK (
    (status = 'ok' AND value_text IS NOT NULL)
    OR
    (status <> 'ok' AND value_text IS NULL)
)
```

Decimal은 환경 독립성을 위해 정규 문자열로 저장한다.
SQLite `STRICT`에서 JSON 타입은 없으므로 `TEXT CHECK(json_valid(provenance_json))`을 쓴다.

## 11. provenance와 입력 지문

formula는 provenance를 만들지 않는다. runner가 실제 선택한 입력을 기반으로 추가한다.

`provenance_json` 최소 기록 항목: L1b table/column, corp_code/stock_code,
bsns_year/reprt_code, period_start/end/months, fs_div, source_rcept_no/date,
correction flag·kind, available_at, currency, 정규화된 입력값, market_date,
**TTM인 경우 구성 행 전부**.

`input_fingerprint = SHA-256(canonical JSON)`, 포함 항목:
indicator code, formula version, 정렬된 입력 필드명과 Decimal 정규 문자열,
재무기간과 시장일, fs_div, source receipt/date, correction kind, source_available_at,
currency, account-map version/hash, freshness-gate version, **identity detector version**.

## 12. 레지스트리

파일 자동 탐색이나 importlib 기반 플러그인 검색을 사용하지 않는다. 정적 레지스트리가 SSOT다.

시작 시 검증: 지표 코드 중복, 테이블명 중복, 잘못된 SQL 식별자, 존재하지 않는 L1b 컬럼,
계산 함수 시그니처와 입력 정의 불일치, 지원하지 않는 grain, 버전 누락,
통화·단위 규칙 누락, **`annualization = simple_scale` 사용**,
**`eps_basic`/`eps_diluted` 참조**.

새 지표 추가 시: 공식 파일 + 테이블 DDL + 레지스트리 한 줄 + 테스트.

## 13. 단계별 실행계획

### 0단계 — domain 패키지와 정체성 계약

구현: `domain/period.py`(이동), `domain/periodic_report_identity.py`(신설),
`domain/amounts.py`(신설), 순수성 계약 테스트 3종.

검증:
- 12개 결산월 × 사업/반기/분기 전수 테스트
- §1.3에서 검증된 실제 예시 5건 (만호제강, 메이슨캐피탈, 체시스, 에이텀, 코스나인)
- 동일 날짜 다중 접수 / 정정의 정정 / `rcept_no[:8] != rcept_dt`
- import graph 역방향 edge 0건

완료 조건: 불명확 조합이 하나도 자동 보정되지 않는다. 두 번 실행한 분류가 동일하다.

### A단계 — 결산월·정체성 감사 (읽기 전용)

구현: `l1b_dart_filing` 확장 컬럼, `l1b_identity_quarantine`,
CLI `mystock-l1 l1b identity-audit`.

검증:
- §1.3의 A유형 2곳, B유형 29곳이 각각 올바른 `reason_code`로 분류된다
- 코스나인 유형(API 연도 라벨 불일치)이 `API_YEAR_MISMATCH`로 분리된다
- 27개 conflict가 §1.3 유형으로 **설명된다** (미상 잔여가 있으면 그 수를 명시)
- 카운트 산출 쿼리가 계획서에 고정되고 재실행 해시가 동일하다
- DB 읽기만 하며 API 호출이 없다

**중단 조건**: §1.3 유형으로 설명되지 않는 새 패턴 발견 시 추정하지 않고 즉시 보고.

### A2단계 — L1b current fact 최신성 수정

구현:
- `filing.py`가 `domain.periodic_report_identity` 사용 (기존
  `client.classify_periodic_report`의 03/09 고정 규칙 제거)
- `accounts.py`가 `MAX(fetch_id)`만으로 current fact를 결정하지 않음
- 최신 proven receipt payload만 BS/IS/CF로 발행
- 선택된 보고서의 **모든 statement가 동일 접수번호**인지 검증 (현재는 statement 내부만 검사)
- `net_income_parent` 컬럼 파생 (결정 3, §1.4)
- **`l1b_krx_market_cap_daily` 파생 (§10.3) + §1.7 종목코드 연결 계약 검증**
- L1b 차단 원장

**기존 계약 처리 (v1 누락분):**

| 대상 | 처리 |
|---|---|
| `l1b_dart_fs_*.has_later_correction` | 새 상태 모델과 의미 중복 → 제거하고 게이트 상태로 대체 |
| `reconcile.stale_financials()` | 새 감사로 대체, 차이를 A단계에서 전수 설명 후 제거 |
| `mystock-l1 dart refetch-stale` (`backfill.py:171`) | 유지 (L1a 수집 명령이므로 레이어가 다름) |
| `test_dart_filings_reconcile.py` 관련 테스트 3개 | 새 감사 테스트로 이관 |
| `test_l1b_accounts_integration.py:79` | `has_later_correction` 참조 제거 |

검증: 모든 발행 L1b FS 행의 접수번호가 최신 proven receipt와 일치 /
차단 조합의 과거값이 남지 않음 / identity conflict 조합이 FS 테이블에 없음 /
L1a 미수정 / 전체 pytest·Ruff 통과.

**중단 조건**: 최신 correction payload와 원문 숫자의 연결을 증명할 수 없는 새 패턴,
CFS/OFS가 보고서 단위로 선택되지 않는 사례, statement별 접수번호가 다른 실제 사례.

### B단계 — 소규모 probe (published 테이블 미생성)

지표 3개: `operating_profit_margin`(same_period), `debt_to_equity_ratio`(same_period),
`return_on_equity`(annual_only).

probe 사례: 정정 없음 / 최신 정정 payload 확인됨 / 미확인 / 정정의 정정 / 같은 날 정정 /
비12월 결산 / `acc_mt` 오류 corp / 결산월 변경 corp / API 연도 불일치 corp /
ROE 현재 eligible·이전 stale / BS·IS·CF 접수번호 불일치 synthetic /
CFS 존재와 OFS-only / 0 또는 음수 자본 / 매출·영업이익 NULL / 비KRW 통화 /
`rcept_no[:8] != rcept_dt` / **중간보고서 ROE가 `not_applicable`로 떨어지는지** /
**`l1b_dart_corp`에 없는 301곳 중 하나** /
**우선주 보유사(삼성전자 등)의 총시총이 보통주 시총보다 큰지** /
**우선주 시세 결측 시 `total_market_cap`이 NULL로 전파되는지**.

출력: 임시 staging 또는 콘솔/JSON. published L2a DB 변경 없음.

완료 조건: 차단 건에 계산 함수 미호출 / 정정 최신 payload 사례를 L1a 원본 금액과 수동 대조 /
모든 실패가 안정적 상태 또는 명시적 예외로 재현 / **사람이 결과를 검토하고 승인**.

### C단계 — L2a 기반

구현: 엄격 숫자 변환, `CalculationResult`, input loader, fingerprint, 정적 registry,
runner, staging 테이블, result publisher, compute-run·blocked-report 메타데이터.

검증: 공식 모듈에 I/O 의존성 없음 / 시그니처 계약 테스트 / 중복 등록·잘못된 DDL은 시작 시 실패 /
fingerprint가 프로세스 독립 / 차단 보고서에서 공식 미호출 /
`annualization=simple_scale`과 EPS 참조가 거부됨.

### D단계 — 3개 지표 전체 계산

```text
mystock-l1 l2a build
mystock-l1 l2a build --strict
mystock-l1 l2a build --scope all_periods
mystock-l1 l2a build --only operating_profit_margin,return_on_equity
```

원자성: 동일 connection staging에 전부 계산 → PK·건수·상태·provenance·fingerprint 검증
→ `BEGIN IMMEDIATE` → 대상 지표 테이블 교체 → compute run·차단 원장 기록 → `COMMIT`.

검증: 발행 행 전부 `eligible` / 차단 행 0건 / 발행 행수가
`eligible ∩ formula-input-complete`와 일치 / 재실행 시 value·fingerprint 동일 /
실패한 발행이 기존 테이블을 변경하지 않음 / `--strict`가 최신 슬롯 anomaly에서 실패 /
`--fail-on-block-delta`가 baseline 변화를 잡아냄.

### E단계 — 지표 확장

순서: 같은 statement 지표 → 교차 statement 지표 → 이전 기간 평균·YoY·CAGR →
정확한 시장일 계약을 갖춘 가치평가 배수 → TTM → Piotroski.

각 지표 추가 전 필수 증거: 필요한 L1b 컬럼 존재 / 실제 데이터 커버리지 측정 /
시간 의미 문서화 / 통화·단위 규칙 / 누락·음수·0·stale fixture /
대체 계정·추정값 미사용 확인.

필요한 입력이 없는 지표는 구현하지 않는다.

## 14. 초기 확장 후보

```text
operating_profit_margin          net_profit_margin
gross_profit_margin              debt_to_equity_ratio
current_ratio                    return_on_equity
return_on_assets                 asset_turnover_ratio
operating_cash_flow_to_net_income (annual_only)
free_cash_flow                   revenue_year_over_year_growth
operating_profit_yoy_growth      net_income_yoy_growth
revenue_cagr_3year               price_to_earnings_ratio
price_to_book_ratio              price_to_sales_ratio
price_to_cash_flow_ratio
```

`free_cash_flow`는 `CFO - CAPEX`를 바로 확정하지 않는다. CAPEX account-id 범위와
gross/net 의미를 먼저 고정한 뒤 추가한다.

Piotroski는 모든 입력이 L1b에 존재하고 기간별 최신성까지 증명된 뒤 마지막에 검토한다.

## 15. 금지사항

- 오래된 재무값을 최신 정정값처럼 사용
- 정정 유형만 보고 숫자가 변하지 않았다고 추정
- `MAX(fetch_id)`를 최신 정정본으로 간주
- 접수번호 앞자리에서 접수일 추정
- **최신 `acc_mt`로 과거 보고서의 정체성을 판정**
- 비12월 결산사를 3월/9월 규칙으로 분류
- 불명확한 보고서코드를 가까운 분기로 보정
- **중간 flow를 `×4`, `×2`로 단순 연율화**
- **IS 3개월값과 CF YTD값을 기간 확인 없이 결합**
- 계정별 CFS/OFS 혼합, statement별 서로 다른 접수번호 혼합
- NULL을 0으로 대체
- **보통주 시총만으로 회사 시가총액을 대신 (우선주 보유 98개사 과소평가)**
- **우선주 시세 결측을 0으로 채워 총시총을 만들어냄**
- **종목코드 앞 5자리 연결 계약(§1.7)을 검증 없이 가정**
- 가까운 거래일 주가 자동 선택
- **float 기반 재무 계산 (`eps_*` REAL 컬럼 사용 포함)**
- 동적 파일 스캔으로 지표 자동 등록
- 공식 모듈에서 DB·파일·네트워크·시계 접근
- **상위 레이어를 하위 레이어가 import**
- 부분 발행을 사용자 인지 없이 수행
- quarantine을 영구 무시 목록으로 사용

## 16. 최종 완료 기준

- L1b current FS 행은 최신 proven receipt payload만 포함한다.
- 보고서 정체성용 결산월이 보고서 grain으로 L1b에 파생된다.
- 최신값을 증명하지 못한 보고서는 명시적으로 차단된다.
- 정정 전 값으로 계산된 L2a 행이 없다.
- probe 3개 지표와 모든 실패 시나리오가 통과한다.
- 지표별 STRICT 테이블과 공통 provenance가 구현된다.
- 공식 파일은 전달된 숫자만 계산한다.
- `domain/`에 I/O 의존성이 없고 역방향 import가 0건이다.
- 재실행이 결정적이며 fingerprint가 동일하다.
- 전체 발행이 원자적이다.
- 새 지표를 공식 파일·DDL·레지스트리·테스트만으로 추가할 수 있다.
- 전체 pytest, Ruff, `git diff --check`가 통과한다.
- 실제 API 호출 없이 모든 L2a 계산과 재계산이 가능하다.

## 17. 리뷰 반영 기록

### v1 → v2에서 뒤집힌 판단

| v1 주장 | v2 |
|---|---|
| 27개 conflict는 원인 미상 | `acc_mt` 품질 문제(2곳) + 결산월 변경 이력(29곳)으로 규명. Grok 발견, 실측 검증 |
| 비12월 결산 가설 배제됨 | **오류.** `acc_mt`로 모집단을 정의한 순환 논증이었음 |
| 기본 모드 = 차단 1건이라도 있으면 전체 실패 | 계약 실패와 데이터 미증명을 분리, 기본 scope를 최신 슬롯으로 제한 |
| 연율화가 표준 계산법 | 단순 배수 연율화 금지, `period_policy`로 지표별 선언 |
| `l2a/filing/periodic_report_identity.py` | `domain/periodic_report_identity.py` (역방향 의존 제거) |
| PER 입력 미정의 | `total_market_cap ÷ net_income_parent`, EPS 완전 배제 |
| 시가총액을 다루지 않음 | **사용자 지적으로 추가.** L1b가 우선주 113종목을 버려 총시총 계산 불가 → `l1b_krx_market_cap_daily` 신설 (§1.6, §10.3) |

### Codex (gpt-5.2, 2회 독립 실행 수렴)

반영: `domain/` 패키지 배치 / 순수성 3중 강제 / `scope = latest_by_definition` /
baseline을 anomaly fingerprint로 고정 / `trade_date < available_at` /
`period_policy` 레지스트리 필드 / 중간보고서 OCF·순이익 `not_applicable` /
지표명을 보장 없이 PER이라 부르지 말 것.

미채택: 별도 `mystock/shared` 패키지 (Codex 본인도 비권장).

### Z.ai (glm-5.2)

반영: 지배주주 귀속 순이익 문제 제기 (근거는 틀렸으나 결론은 타당) /
baseline 조작 위험 지적 / AST 순수성 테스트.

미채택:
- "KRX `listed_shares`에 우선주가 섞여 있다" — **실측으로 반증**. 종목별 값이고
  L1b가 우선주를 버려 총시총을 못 만드는 것이 진짜 문제다 (§1.6).
- 신규 최상위 `core_contracts/` 패키지 — 잡동사니화 위험.
- "실패율 5% 임계치 롤백" — 시총 상위가 전부 차단돼도 통과하는 구멍.
- "27개를 fixture로 고정하고 28번째부터 실패" — 현상보존이 됨.

### Grok 4.5 (Paseo, agent `9b1a7edb`)

반영: **27개 conflict의 원인 규명** (최대 기여) / 결산월을 보고서 grain으로 분리 /
`l1b_identity_quarantine`와 `unblock_criterion` / 계약실패와 데이터차단의 exit code 분리 /
`--fail-on-block-delta` / PER 한계표 명문화.

## 18. 구현 시작 조건

```text
0단계 domain 패키지·정체성 계약
→ A단계 결산월·정체성 감사 (읽기 전용)
→ 결과 검토
→ A2단계 L1b 최신성 수정 + net_income_parent 파생
→ B단계 3개 지표 probe
→ 사용자 결과 확인
→ C/D단계 L2a 기반 및 전체 계산
→ E단계 지표 확장
```

A단계와 B단계에서 계획과 실제 데이터가 다르면 추정하지 않고 즉시 중단·보고한다.
