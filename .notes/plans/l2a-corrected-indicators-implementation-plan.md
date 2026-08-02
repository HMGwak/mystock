# L2a 지표 계산 실행계획 (v4)

작성일: 2026-08-02
대상: `new/mystock/`
진행: 0단계 완료 (`5d5337d`), A단계 착수 대기

v1→v2: 사용자 결정 4건, Codex·Z.ai·Grok 3자 리뷰, 27개 conflict 원인 규명
v2→v3: 결산월 달력(L1b 갭필링) 설계 확정, 0단계 구현 결과 반영, 문서 정리
v3→v4: 비재무 정정을 재무 최신성에서 제외하는 원천증거 기반 정책 확정,
A단계 완료 결과 및 A2 선행 수집 계약 반영

리뷰 원문은 `.notes/review-{codex,zai}.md`에 보존.

---

## 0. 상위 원칙

`AGENTS.md`의 "The layer flow is one-way, for data and for code"가 상위 계약이며
이 계획서는 그것을 위반할 수 없다.

1. **L2는 L1b만 읽는다.** 필요한 값이 L1b에 없으면 L1a→L1b로 먼저 파생시킨다.
2. **import는 아래로만 향한다.** 공유 순수 로직은 최저 소비자 이하에 둔다.
3. **재구축 가능성**: L1b는 L1a만으로, L2는 L1b만으로 재구축된다. API 재호출 불필요.
4. 지표별 Python 파일은 전달받은 명시적 숫자 인자만 계산한다.
5. **증명하지 못하면 차단한다.** 추정으로 메우지 않는다.
6. **오답보다 차단이 낫다.** 조용히 틀린 답은 결측보다 위험하다.

6번이 이 계획의 여러 설계 선택을 지배한다. 아래 §2.2가 그 대표 사례다.

---

## 1. 실측으로 확정된 사실

`data/db/layer1a.db` 읽기 전용 대조 결과. 모든 수치 주장은 재현 쿼리를 동반하며,
A단계 산출물에 쿼리 자체를 고정해 재실행 해시 검증이 가능하게 한다.

### 1.1 규모

| 항목 | 값 |
|---|---:|
| 정기공시 (정규화 후 suffix 매칭) | 49,767 |
| 그중 정정공시 | 5,943 |
| 재무행 보유 corp | 2,940 |
| `(corp, 회계연도)` 셀 (재무행 존재) | 11,087 |
| `l1b_dart_corp` 대상 (KRX 최근일 매칭 상장 corp) | 2,650 |
| 재무행은 있으나 `l1b_dart_corp`에 없음 (상장폐지 등) | 301 |
| `l1b_dart_corp`에 있으나 재무행 없음 | 11 |
| CFS 조합 / OFS 조합 | 27,233 / 7,289 |

### 1.2 기간 의미

중간보고서 IS/CIS 646,359행 중 637,995행이 `thstrm_add_amount`(누적)를 별도 보유한다.
따라서 `thstrm_amount`는 **당분기 3개월 단독값**이고, `period.py`의
`period_months(IS, 11012) = 3`이 정확하다. **반기보고서 IS는 H1이 아니라 2분기 단독이다.**

CF는 YTD(11013:3 / 11012:6 / 11014:9 / 11011:12)다.
**IS와 CF는 중간보고서에서 시간 의미가 다르다.**

### 1.3 결산월 데이터의 신뢰성

`dart_company`는 corp당 행이 **정확히 1개**다 (3,981 corp / 3,981 행).
이력이 없으므로 "공시 시점의 `acc_mt`"라는 개념이 존재하지 않는다.

그리고 `acc_mt`가 낡은 게 아니라 **틀린** 회사가 있다:

| corp | `acc_mt` | 실제 공시 | 판정 |
|---|---|---|---|
| 만호제강 `00120872` | 12 | 사업(2025.06) / 반기(2025.12) / 분기(2026.03) | 일관된 **6월** 결산 |
| 메이슨캐피탈 `00136101` | 12 | 사업(2026.03) / 반기(2025.09) / 분기(2025.06) | 일관된 **3월** 결산 |

별도로 **결산월 변경 이력**이 있는 회사가 다수 존재하며(사업보고서 suffix 월이
기간별로 다름), 단일 `fiscal_month` 컬럼으로는 원리적으로 표현되지 않는다.

또 하나의 유형 — **API 연도 라벨 불일치**: 코스나인 `00442455`의
`rcept_no=20260324000091`은 공시명이 `사업보고서 (2025.12)`, 접수일 `20260324`인데
재무행은 `bsns_year=2024`, `thstrm_nm='제 25 기'`다. 분류기 문제가 아니라 행 라벨 충돌이다.

### 1.4 보고서 종류별 결산월 오프셋 (전수 집계)

| 보고서 | +0 | +3 | +6 | +9 |
|---|---:|---:|---:|---:|
| 사업보고서 (14,538) | **99.1%** | 0.2% | 0.6% | 0.2% |
| 반기보고서 (8,833) | 0.1% | 0.8% | **98.3%** | 0.8% |
| 분기보고서 (19,964) | 0.1% | **57.1%** | 0.1% | **42.8%** |

잔여분(사업 +6이 91건 등)이 §1.3의 이상치다. **사업·반기 월 검증이 곧 탐지 메커니즘이다.**

### 1.5 계정 커버리지

| account_id | 행 수 | 의미 |
|---|---:|---|
| `ifrs-full_ProfitLoss` (현 `net_income` 매핑) | 217,051 | 지배 + 비지배 합계 |
| `ifrs-full_ProfitLossAttributableToOwnersOfParent` | 23,705 | 지배주주 귀속 (CFS 23,610 / OFS 95) |

CFS 조합 27,233개 중 23,591개(**86.6%**)가 지배주주순이익을 보유한다.
OFS는 비지배지분이 없어 `ProfitLoss`가 곧 지배주주순이익이다.

### 1.6 시가총액과 우선주

L1a `krx_daily_quote.mktcap`에 실제 값이 있고 `tdd_clsprc × list_shrs`와
**2,763/2,763 전수 일치**한다. 단 이는 **종목(issue)별** 시총이다.

`l1b_krx_price_daily`는 `isu_cd`가 `dart_corp.stock_code`와 일치하는 행만 남기므로
**우선주가 통째로 사라진다.**

| 구분 | 종목 수 |
|---|---:|
| KRX 최근일(2026-07-31) 전체 | 2,763 |
| 보통주 (L1b에 남음) | 2,650 |
| **우선주 (L1b에서 배제됨)** | **113** |
| 우선주 보유 회사 | 98곳 (14곳은 2종 이상) |

삼성전자: 보통주 1,534,648,134,600,000 + 우선주 153,252,899,773,000
= 1,687,901,034,373,000. **보통주만 쓰면 9.1% 과소평가.**

연결은 안전하다 — 우선주 113개 전부 앞 5자리가 보통주와 일치(고아 0건),
보통주 2,650개는 끝자리가 전부 `0`이며 앞 5자리 중복 없음, 113개 전부 진짜
우선주(`우`/`우B`/`우C`/`전환우`)로 비지분 종목이 섞여 있지 않다.

**§1.6.1 종목코드 연결 계약 (매 빌드 검증)** — 하나라도 깨지면 L1b 빌드를 실패시킨다.

```text
1. dart_corp 매칭 보통주의 끝자리가 전부 '0'
2. 보통주 앞 5자리에 중복 없음
3. dart_corp 비매칭 종목의 앞 5자리가 전부 보통주와 매칭 (고아 0건)
```

### 1.7 기타

- `rcept_no[:8] != rcept_dt`인 공시 238건 → 접수번호에서 날짜를 추정하면 안 된다.
- 최신 공시 접수번호가 재무행에 없는 조합 163개 (첨부정정 143 / 기재정정 12 / 기타 8).
- DART 재무 API는 정정 후 재호출해도 이전 `rcept_no`와 동일 payload를 반환하는
  사례가 `new/HANDOFF.md`에 실증되어 있다. **재호출 성공은 최신값을 보장하지 않는다.**
- `l1b_dart_fs_is.eps_basic/eps_diluted`는 `REAL`이고 `accounts.py`가 `float()`로
  변환한다. §9의 float 금지 계약과 충돌한다.
- `dart_filing.rm`의 `정연`/`연` 등은 정정·연결 여부만 나타내며, 임원·주소·문구
  변경과 재무제표 변경을 구분하는 증거가 아니다.
- `fetch` 테이블은 재무 API 조회별 시각·상태·행 수·raw 경로를 이미 보존한다.
  별도 query-log를 중복 신설하지 않는다.

---

## 2. 결산월 달력 — L1b 갭필링

L2a 이전에 해결해야 하는 가장 근본적인 문제다. 회계기간을 모르면 어떤 지표도 계산할 수 없다.

### 2.1 문제

기존 `classify_periodic_report()`는 분기보고서 월을 `03 → 11013`, `09 → 11014`로
**고정**한다. 6월 결산 회사는 1분기가 9월에 끝나므로 이 규칙이 틀린다.
결산월을 반영해 계산해야 하는데, **그 결산월을 어디서 가져오느냐**가 문제다.

### 2.2 네 가지 설계를 전수 대조했다 (34,346건)

DART가 실제 반환한 `reprt_code`와 비교:

| 설계 | 일치 | **오답** | 차단 |
|---|---:|---:|---:|
| A. `acc_mt` 단독 (지정 필드만 신뢰) | 34,183 | **163** | 0 |
| B. 사업보고서 suffix 단독 | 34,120 | 0 | 226 |
| C. 회사 단위 합의 (A∩B) | 34,096 | 0 | 250 |
| **D. 회계연도별 달력 + 검증된 이월** | **34,144** | **0** | **202** |

- **A 기각**: 163건을 조용히 틀린다. 차단이 아니라 확신에 찬 오답이다 (§0.6 위반).
- **B 기각**: 지정된 필드를 버리고 문자열 파싱을 진실로 삼는다.
- **C 기각**: 결산월 변경 회사를 통째로 차단해 과잉이다.
- **D 채택**: 오답 0을 유지하면서 커버리지가 가장 높다.

### 2.3 `l1b_dart_fiscal_calendar`

```sql
CREATE TABLE l1b_dart_fiscal_calendar (
    corp_code         TEXT    NOT NULL,
    bsns_year         TEXT    NOT NULL,
    fiscal_month      INTEGER NOT NULL CHECK (fiscal_month BETWEEN 1 AND 12),
    period_start      TEXT    NOT NULL,
    period_end        TEXT    NOT NULL,
    period_months     INTEGER NOT NULL,   -- 전환 연도는 12가 아닐 수 있다
    source            TEXT    NOT NULL CHECK (source IN ('annual_report','carried_forward')),
    evidence_rcept_no TEXT,               -- 근거 사업보고서 (source='annual_report')
    acc_mt_observed   INTEGER,            -- 대조에 쓴 dart_company.acc_mt
    verified_filings  INTEGER NOT NULL,   -- 이 결산월로 설명된 해당 셀 공시 수
    PRIMARY KEY (corp_code, bsns_year)
) STRICT;
```

차단된 셀은 이 테이블에 넣지 않고 `l1b_identity_quarantine`(§3.4)에 기록한다.
**달력에 없는 셀은 계산 대상이 아니다.** 상태 행을 남겨 downstream이 오용하지 않게 한다.

`period_months`는 결산월 변경 연도를 위해 반드시 필요하다. 6월→12월 전환 시
6개월짜리 회계연도가 생기며, 이를 명시하지 않으면 YoY·TTM에서 조용히 잘못 비교한다.

### 2.4 유도 알고리즘

셀 = `(corp_code, bsns_year)`. 재무행이 존재하는 셀이 대상이다 (11,087개).

```text
1. 근거 수집
   그 셀의 사업보고서(11011) 공시명 suffix 월 → fiscal_month 후보
   후보가 2개 이상이면 차단 (실측 0건)

2. 셀 정합성 검증          ← 오답을 0으로 만드는 핵심
   후보 fiscal_month가 그 셀의 **모든** 공시를 설명하는지 확인한다.
   각 공시에 resolve_identity(report_nm, fiscal_month)를 적용해
   DART가 반환한 reprt_code와 전부 일치해야 한다.
   하나라도 어긋나면 채택하지 않는다.
   → source = annual_report (8,070셀)

3. 갭필링 (사업보고서가 아직 없는 셀)
   다음을 모두 만족할 때만 직전 확정 연도의 fiscal_month를 이월한다.
     a. 직전 연도(`bsns_year - 1`)가 확정되어 있다. 미확정 연도를 건너뛰어 더 오래된
        확정 연도를 사용하지 않는다
     b. 그 회사에 결산월 변경 이력이 없다
     c. dart_company.acc_mt와 일치한다
     d. 그 셀의 모든 공시를 설명한다   ← 2번과 동일한 검증
   → source = carried_forward (2,900셀)

4. 위 어느 것도 아니면 차단
```

**3-d가 결정적이다.** 이월값을 가정하지 않고 그 해 공시로 검증한다. 실제로 5개 회사가
여기서 걸렸다 — 이월값 11월인데 `반기보고서 (2026.02)`가 관측돼 모순이다
(11+6=5월이어야 함). 결산월을 바꾸는 중인데 아직 사업보고서가 없는 경우이며,
가정했다면 조용히 틀렸을 셀이다.

같은 검증을 2번(사업보고서 증명 셀)에도 적용하면 62셀이 추가로 걸리고,
그 결과 **공시 단위 오답이 67 → 0**이 된다.

### 2.5 갭의 구조

| 회계연도 | 전체 셀 | 사업보고서로 증명 | 갭 |
|---|---:|---:|---:|
| 2023 | 2,696 | 2,669 | 27 |
| 2024 | 2,797 | 2,760 | 37 |
| 2025 | 2,837 | 2,677 | 160 |
| **2026** | 2,757 | **27** | **2,730** |

갭 2,954개의 **92%가 당해연도**다 — 분기·반기는 나왔지만 사업보고서가 아직 안 나온
정상 상태다. 따라서 필요한 것은 과거 구간의 보간이 아니라 **직전 연도로부터의 이월**이다.
양쪽 인접 연도가 존재하는 보간 케이스는 **0건**이었다.

### 2.6 결과

**커버리지 10,970 / 11,087 셀 (98.9%)**, 차단 117셀.

| 격리 원장 reason | 셀 |
|---|---:|
| `CELL_INCONSISTENT` | 62 |
| `NO_FISCAL_EVIDENCE` | 52 |
| `ACC_MT_MISMATCH` | 22 |
| `API_YEAR_MISMATCH` | 1 |
| `FISCAL_CHANGE` | 1 |

격리 원장은 138건이며, 이 중 계산 차단 117건과 비차단 경고 21건을 구분한다.

### 2.7 파싱은 한 번만, 결과는 필드로

보고서 이름 파싱이 매 계산마다 반복되면 안 된다. 파싱은 **L1a→L1b 파생에서 한 번만**
일어나고 결과가 `l1b_dart_fiscal_calendar`로 물질화된다.
L2를 포함한 모든 하위 소비자는 **필드를 읽을 뿐 이름을 다시 파싱하지 않는다.**

---

## 3. 보고서 정체성과 최신성

### 3.1 정체성 판정 규칙 (0단계 구현 완료)

```text
사업보고서 → 11011,  suffix_month == fiscal_month
반기보고서 → 11012,  suffix_month == fiscal_month + 6 (mod 12)
분기보고서 → 11013,  suffix_month == fiscal_month + 3 (mod 12)
         또는 11014,  suffix_month == fiscal_month + 9 (mod 12)
```

**모든 종류에** 다음을 강제한다. 오프셋 산술을 중복 구현하지 않고
`domain/period.py`의 `period_end`를 재사용해 두 곳의 결과가 어긋날 수 없게 한다.

```python
period_end(suffix_year, reprt_code, fiscal_month).month == int(suffix_month)
```

불일치는 `PERIOD_MONTH_CONFLICT`, 분기 두 후보 모두 실패는 `QUARTER_MONTH_CONFLICT`.
**가까운 분기로 보정하지 않고, 실패를 `None`으로 삼키지 않는다.**

### 3.1.1 증명된 결산월 전제

월 검증을 전 종류에 넣어도 **분기보고서의 1Q/3Q 역전은 막지 못한다.**

| 만호제강 입력 | `fiscal_month=6` (참) | `fiscal_month=12` (acc_mt) | DART 실제 |
|---|---|---|---|
| `분기보고서 (2025.09)` | 11013 | **11014** | **11013** |
| `분기보고서 (2026.03)` | 11014 | **11013** | **11014** |

틀린 결산월에서도 `+9 mod 12`가 우연히 맞아떨어져 conflict 없이 답이 뒤집힌다.
이 함수의 grain에서는 고칠 수 없다.

> `resolve_identity`의 `fiscal_month`는 **증명된** 결산월이어야 한다.
> `dart_company.acc_mt`를 그대로 넘기는 것은 금지다.

안전망은 사업보고서 경계다 — `acc_mt=12`로 `사업보고서 (2025.06)`을 물으면
`PERIOD_MONTH_CONFLICT`가 나므로, 틀린 `acc_mt`는 분기 판정에 도달하기 전에 걸린다.

### 3.2 reason_code (grain별로 분리)

0단계 — `domain.periodic_report_identity`, 공시 1건 순수 판정:

```text
UNMAPPED_SUFFIX        -- 정기보고서 이름 형식이 아님 (월 범위 위반 포함)
PERIOD_MONTH_CONFLICT  -- suffix 월이 결산월 기준 기대 월과 다름
QUARTER_MONTH_CONFLICT -- 분기보고서인데 결산월+3/+9 어느 쪽도 아님
INVALID_FISCAL_MONTH   -- fiscal_month가 1..12 정수가 아님
```

A단계 — 여러 공시를 가로질러 판정:

```text
ACC_MT_MISMATCH      -- acc_mt와 사업보고서 suffix 결산월이 다름
FISCAL_CHANGE        -- 사업보고서 결산월이 기간별로 바뀜
API_YEAR_MISMATCH    -- 공시명 연도와 재무행 bsns_year 불일치
RECEIPT_INVALID      -- rcept_dt 형식 위반
NO_FISCAL_EVIDENCE   -- 결산월을 증명할 근거가 없음
CELL_INCONSISTENT    -- 결산월 후보가 셀 내 일부 공시를 설명하지 못함
```

**두 집합은 grain이 다르다.** 0단계 순수 함수는 공시 1건만 보므로 A단계 코드를
만들 수 없고, 그 반대도 아니다. 모듈 docstring에 자신이 내는 코드 집합을 명시한다.

### 3.3 최신 재무 정정본 판정

보고서 정체성 키: `(corp_code, bsns_year, reprt_code)`

최신 접수 선택:

```text
ORDER BY validated rcept_dt DESC, rcept_no DESC
```

- `rcept_dt`는 `YYYYMMDD` 형식이어야 한다.
- `rcept_no`는 **같은 접수일 내 순서 구분에만** 사용한다.
- `rcept_no[:8]`을 날짜로 해석하지 않는다 (238건 반례).
- 분류 불가 행은 조용히 제외하지 않고 차단 원장에 기록한다.

정정 접두사(기재정정·첨부정정·첨부추가·정정명령부과)는 **재무 영향
판정 근거가 아니다.** 임원·주소·문구 변경 같은 비재무 정정을 재무 최신성
head로 취급하면 정상 재무제표를 과잉 차단한다.

정정 체인의 각 접수는 L1a에 보존된 정정공시 원문의 `정정 대상·사유·사항`
증거로 다음 중 하나로 물질화한다.

| 판정 | 최소 증거 | 재무 최신성 처리 |
|---|---|---|
| `financial` | 정정 원문이 재무제표·주석·감사의견 등 재무 범위 변경을 명시하거나, 해당 접수번호의 재무 API 행이 존재 | head 후보로 전진; 완전한 payload가 없으면 `blocked_missing_payload` |
| `non_financial` | 정정 원문이 임원·주소·오탈·기타 비재무 범위만 변경했음을 구체적으로 명시 | 재무 head를 전진시키지 않음 |
| `unproven` | 위 두 판정을 하기에 원천 증거가 부족 | 추정 금지; `freshness_unproven` 차단 |

재무 API의 0행, 이전 접수번호 반환, 또는 `rm`의 정정 표시는 **비재무 증거가
아니다.** 이는 API 인덱싱 지연·연결 누락·주석/감사의견 변경과도 구분할 수 없다.

L1a는 원문과 파싱 출처를 불변 보존하고, L1b는 접수별 `classification`,
`evidence_refs_json`, `policy_version`, `unblock_condition_json`을 보존한다. 모든 공식 판정은
동일한 L1a에서 결정적으로 재구축되어야 한다.

이 필터는 **L1b 재무 fact 발행 게이트**에 있다. L2a→L2b에서 늦게 필터하지
않는다. L2는 증명된 L1b만 읽는다.

### 3.4 quarantine 원장 — 현상보존 금지

원인 미확정 건을 fixture에 박아 "정상 예외"로 합법화하지 않는다.

```sql
CREATE TABLE l1b_identity_quarantine (
    corp_code             TEXT NOT NULL,
    bsns_year             TEXT NOT NULL,
    rcept_no              TEXT NOT NULL,
    report_nm             TEXT,
    reprt_code_financial  TEXT,
    report_suffix_year    TEXT,
    report_suffix_month   TEXT,
    acc_mt_observed       INTEGER,
    inferred_fiscal_month INTEGER,
    reason_code           TEXT NOT NULL,
    evidence_json         TEXT CHECK (json_valid(evidence_json)),
    detector_version      TEXT NOT NULL,
    resolution_status     TEXT NOT NULL,  -- open | explained_blocked | fixed_in_l1b | wont_fix
    resolution_note       TEXT,
    unblock_criterion     TEXT,           -- 기계 판정 가능한 해제 조건
    PRIMARY KEY (corp_code, bsns_year, rcept_no)
) STRICT;
```

- `unblock_criterion`이 없는 항목은 리뷰 부채로 집계한다.
- 테스트는 `reason_code`별 최소 1개 golden + "open 건수 ≤ 봉인 상한".
- **anomaly를 정상으로 승인하는 테스트는 만들지 않는다.**

---

## 4. 사용자 결정

### 결정 1 — L2는 L1b만 참조한다
3자 리뷰 전원 "재고 불필요". 확정.

정제: TTM 등 여러 L1b 행을 조합하는 계산은 runner가 수행하되 **구성 행 전부를
provenance에 남긴다**.

### 결정 2 — 레이어 의존은 단방향
3자 리뷰 전원 "재고 불필요". 확정.

공유 순수 모듈의 위치는 **`new/mystock/domain/`**. Z.ai가 제안한 신규 최상위
`core_contracts/`는 채택하지 않는다 — 시간이 지나면 DB 접근과 설정 객체가 흘러드는
잡동사니 패키지가 되기 쉽다.

### 결정 3 — EPS float 회피
방향 유지, 계약 보강.

- Z.ai의 근거(우선주가 `listed_shares`에 섞임)는 **틀렸다** (§1.6).
- 진짜 문제는 두 가지: (a) L1b가 우선주를 버려 총시총을 만들 수 없다,
  (b) 분자가 전체 지분가치인데 분모가 지배+비지배 합계면 귀속 주체가 어긋난다.
- 결정 1에 따라 L1a→L1b로 **두 가지를 먼저 파생**한다:
  `l1b_krx_market_cap_daily.total_market_cap`(§10.3)과
  `l1b_dart_fs_is.net_income_parent`(§1.5).
- `eps_basic/eps_diluted`는 valuation 입력에서 **완전히 제외**한다.

### 결정 4 — 연율화 (문구를 좁힘)
"연율화가 표준"을 `×4`로 읽으면 설계 결함이다. 결정문을 다음으로 대체한다.

> 중간보고서 flow는 **단순 배수 연율화(`×4`, `×2`)를 금지**한다.
> flow ÷ flow 지표(마진율)는 분자·분모 기간이 같으므로 연율화 없이 그대로 계산한다.
> flow ÷ stock 지표(ROE, ROA, 회전율)는 **연간(11011) 또는 TTM**으로만 정규화한다.
> v1은 TTM을 지원하지 않고 **연간 전용**으로 시작한다.

근거: 계절성이 큰 한국 기업에서 3개월 × 4는 실제 연간 수익성과 다르다.
적자 분기가 끼면 부호까지 뒤집힌다.

---

## 5. 모듈 배치

```text
new/mystock/
├── domain/                              # 레이어중립 순수 패키지 — I/O 전면 금지
│   ├── period.py                        # ✅ 0단계 완료
│   ├── periodic_report_identity.py      # ✅ 0단계 완료
│   └── amounts.py                       # ✅ 0단계 완료
├── db/
│   ├── derive/
│   │   ├── fiscal_calendar.py           # A단계: §2
│   │   ├── identity_audit.py            # A단계: §3.2, §3.4
│   │   ├── filing.py                    # A2: domain 사용으로 교체
│   │   ├── accounts.py                  # A2: 최신성 게이트
│   │   ├── market_cap.py                # A2: §10.3
│   │   └── price.py, corporation.py
│   ├── ingestion/                       # domain만 import 가능
│   └── storage/layer1b.sql
├── l2a/
│   ├── filing/correction_freshness_audit.py
│   ├── input/{financial_input_loader,market_input_loader,numeric_validation}.py
│   ├── calculation/{calculation_result,input_fingerprint,indicator_definition,
│   │                indicator_registry,calculation_runner}.py
│   ├── publication/result_publisher.py
│   └── formulas/{profitability,solvency,growth,cash_flow,valuation}/
└── presentation/cli.py
```

의존 방향:

```text
domain  ←  db.ingestion
domain  ←  db.derive
domain  ←  l2a
db.derive(테이블) ←(데이터만)← l2a
```

`l2a`는 `db.ingestion`·`db.derive`의 **함수를 import하지 않는다.** L1b **테이블**만 읽는다.

### 5.1 순수성 강제 (3중, 0단계 구현 완료)

`new/tests/test_domain_purity_contract.py`:

1. **AST import 검사** — `domain/`과 `l2a/formulas/`에서 금지:
   `sqlite3`, `pathlib`, `httpx`, `requests`, `urllib`, `os`, `time`, `importlib`,
   `mystock.db`, `mystock.l2a`. **최상위 패키지로 판정**해 `urllib.parse`,
   `os.path` 같은 서브모듈도 잡는다. 상대 import(`node.level > 0`)도 위반이다.
2. **호출 검사** — `open(`, `.connect(`, `datetime.now`, `date.today`, `time.time`
3. **음성 테스트** — 위반 코드를 실제로 검출하는지 증명한다. 이것 없이는
   "domain이 깨끗해서 통과"할 뿐 테스트가 무언가를 잡을 수 있는지 알 수 없다.

---

## 6. 연율화와 기간 정렬

### 6.1 레지스트리 선언 필드

```text
indicator_code / table_name / formula_version
subject_scope          : financial_only | market_joined
period_policy          : annual_only | same_period | ttm_quarters
flow_semantics         : annual | standalone_quarter | ytd
annualization          : none | ttm          -- 'simple_scale'은 레지스트리가 거부
period_alignment       : same_period_end | same_start_end | not_required
stock_policy           : none | end_bs | average_prior_annual
interim_result         : not_applicable | eligible
numerator_statement    : IS | BS | CF | MARKET
denominator_statement  : IS | BS | CF | MARKET
required_inputs / output_unit / formula_callable
```

`annualization = simple_scale`는 **레지스트리 로드 시 예외**로 거부한다.
값 자체를 받지 않음으로써 `×4` 연율화가 코드에 들어올 경로를 없앤다.

### 6.2 v1 계산 정책

| 지표 유형 | `period_policy` | 근거 |
|---|---|---|
| 영업이익률, 순이익률, 매출총이익률 | `same_period` | 분자·분모 같은 IS 기간 → 연율화 계수 상쇄 |
| ROE, ROA, 자산회전율 | `annual_only` | flow ÷ stock. TTM은 v2 |
| 부채비율, 유동비율 | `same_period` | BS 시점 ÷ BS 시점 |
| 영업현금흐름/순이익 | `annual_only` | IS 3m vs CF YTD 불일치 |
| TTM 계열 | **v1 미지원** | |

### 6.3 IS × CF 결합

두 입력의 `period_start`, `period_end`, `period_months`가 **모두 일치해야** 결합한다.
중간보고서는 IS=3m, CF=YTD이므로 일치하지 않는다.

결과 상태는 `blocked_cross_statement_mismatch`가 **아니라**
`not_applicable / cross_statement_period_mismatch`다 — 데이터 결함이 아니라 정책상 제외다.

### 6.4 basis 표기

모든 지표 테이블에 `basis TEXT NOT NULL CHECK (basis IN ('annual','quarter','ttm'))`.
`annual_only`와 `same_period` 지표가 한 테이블에 섞이면 비교 기준을 혼동한다.

### 6.5 TTM 도입 조건 (v2)

- 4개 연속 분기가 모두 `eligible`
- 각 분기의 `period_start`/`period_end`가 정확히 연결 (달력 연속성 검증)
- Q4가 별도 행으로 없으면 `연간 − Q1 − Q2 − Q3`으로 **L1b에서 먼저 파생**
- 어느 하나라도 누락이면 `missing`, 추정하지 않음
- **결산월 변경 연도(`period_months != 12`)는 `not_applicable`** — 정의가 깨진다

---

## 7. 최신성 게이트

### 7.1 실패를 두 종류로 분리한다

v1의 "차단 1건이라도 있으면 전체 실패"는 163+117건이 상존하므로 기본 명령이
**영구히 red**가 된다 — fail-fast가 아니라 상시 경보 마비다.

| 종류 | 예 | 기본 동작 |
|---|---|---|
| **계약/엔지니어링 실패** | 매핑 충돌, 통화 혼재, BS/IS/CF 접수번호 불일치, 레지스트리 계약 위반, DDL 불일치, §1.6.1 종목코드 계약 위반 | **항상 fail-fast.** exit 2, 발행 롤백 |
| **데이터 최신성/정체성 미증명** | `blocked_stale`, `blocked_identity_conflict`, `freshness_unproven` | 차단 원장 기록, 지표 테이블에 **미발행**, exit 0 |

Z.ai가 제안한 "실패율 5% 임계치"는 채택하지 않는다 — 시총 상위 기업이 전부
차단돼도 통과하는 구멍이 있다.

### 7.2 기본 범위를 좁혀 fail-fast를 실사용 가능하게 한다

```text
mystock-l1 l2a build
```

1. 기본 `scope = latest_by_definition`
   - `annual_only` 지표: 법인별 최신 사업보고서 슬롯만
   - `same_period` 지표: 법인별 최신 period-end 슬롯만
2. 대상 범위 전수 감사 → 차단 원장 갱신
3. `eligible`만 계산·원자적 발행
4. eligible / blocked_by_reason 요약 출력
5. 계약 실패가 하나라도 있으면 exit 2, 발행 롤백

과거 anomaly는 현재 실행을 막지 않는다. 단 **최신 슬롯 자체에 anomaly가 있으면
기본 명령도 실패해야 한다** — 설계 결함이 아니라 최신 데이터의 미해결 문제다.

### 7.3 옵션

```text
--scope all_periods          # 이력 전체 재계산 (명시 필요)
--strict                     # scope 내 blocked > 0 이면 발행 전 실패
--fail-on-block-delta        # 봉인 baseline 대비 blocked 집합 변화 시 실패 (CI용)
--only <indicator_codes>
--universe FILE|NAME
```

### 7.4 baseline은 건수가 아니라 지문으로 고정한다

```text
blocked_baseline_version / blocked_keys_sha256 / allowed_reason_codes
approved_at / approved_by / policy_version / l1b_input_fingerprint
```

- 자동 baseline 생성 **금지**. 명시적 승인 명령으로만 추가.
- baseline 변경은 코드 리뷰 대상이며 `reason_code` 단위 diff를 남긴다.
- "건수 증가분" 비교는 하지 않는다 — 같은 수로 내용이 바뀌는 경우를 놓친다.

### 7.5 부분 발행의 가시성

기본이 부분 발행이므로 스크리너가 "깨끗한 전체 시장"으로 착각할 위험이 있다.
차단 보고서를 지표 테이블에 상태 행으로 넣지 않되, CLI 요약과 `l2a_compute_run`
메타에 **blocked 비율을 필수 기록**한다.

---

## 8. 상태 모델

계산 전 게이트:

```text
eligible / blocked_stale / blocked_identity_conflict / blocked_receipt_invalid
blocked_cross_statement_mismatch / blocked_mapping_conflict
missing_payload / freshness_unproven
```

계산 결과:

```text
ok / missing / not_applicable / invalid_input
```

- 게이트 차단은 계산 **전**에 발생하고, 차단된 보고서에는 계산 함수를 호출하지 않는다.
- `missing`은 eligible 보고서 안에서 필요한 계정값이 정상적으로 비어 있을 때만.
- 정책상 제외(§6.3)는 `not_applicable`이지 `blocked_*`가 아니다.

### 8.1 계산 가능 조건

```text
fiscal calendar cell exists (§2)
AND identity proven
AND latest receipt fields valid
AND latest filing receipt exists in captured financial rows
AND selected L1b statement rows use that receipt
AND all present BS/IS/CF rows use one receipt
AND required formula inputs are present and type-valid
AND period_policy가 요구하는 모든 기간이 독립적으로 eligible
AND (market_joined인 경우) stock_code 매핑과 market_date 계약 충족
```

---

## 9. 계산식 계약

```python
def calculate(*, operating_profit: DecimalLike, revenue: DecimalLike) -> CalculationResult: ...
```

허용 입력 타입: `int | str | Decimal`

`domain/amounts.py`가 거부하는 것: `None`, 빈 문자열, `bool`, **`float`**,
`NaN`, `Infinity`, `date`/`datetime`, 과학적 표기(`1e3`), underscore(`1_234`),
쉼표 제거 후에도 숫자가 아닌 문자열. 허용: 정수·소수, 쉼표, 괄호 음수 표기.

공식 파일 금지사항: SQLite import, DB·파일·환경변수 접근, 네트워크, 현재 날짜 조회,
기간 선택, 최근값 선택, 계정명 매핑, 누락값 0 대입, 가까운 거래일 선택,
예외를 `None`으로 바꾸기, **연율화 배수 적용**.

기간 정렬·TTM 합산·최신성 검사는 전부 **runner의 책임**이다.

---

## 10. 시간축과 테이블

### 10.1 재무기간 지표

키: `(corp_code, bsns_year, reprt_code)`
시간 컬럼: `period_start`, `period_end`, `period_months`, `fs_div`, `source_available_at`

BS는 시점, IS 사업보고서는 12개월 flow, IS 중간보고서는 3개월 flow,
CF 사업보고서는 12개월 flow, CF 중간보고서는 YTD flow. **섞지 않는다.**

### 10.2 시장 결합 지표

키: `(stock_code, bsns_year, reprt_code, market_date)`

```text
l1b_dart_fs_* (corp_code)
  → l1b_dart_corp (corp_code → stock_code)
  → l1b_krx_price_daily      (stock_code, trade_date = market_date)   -- 보통주 주가
  → l1b_krx_market_cap_daily (stock_code, trade_date = market_date)   -- 총시총
```

| 조건 | 결과 |
|---|---|
| `l1b_dart_corp`에 corp 없음 (301곳) | `missing / missing_market_data` |
| 해당 `market_date`에 시세 없음 | `missing / missing_market_data` — **대체일 탐색 금지** |
| 우선주 시세 결측 (`total_market_cap IS NULL`) | `missing / missing_market_data` — **0으로 채우지 않음** |
| `market_date <= source_available_at` | `invalid_input / lookahead_market_date` |
| 재무가 ineligible | 계산 안 함 (게이트 단계) |

**look-ahead 강제 위치는 runner/loader다.** 공식은 날짜 비교를 하지 않는다.
`available_at`이 날짜 단위이므로 같은 날 종가가 공시 이후임을 증명할 수 없다.
안전한 기본값은 **`market_date > source_available_at`** (같은 날 제외)이다.

`market_date`는 실제 전달된 거래일이어야 한다. 주말·휴일에 직전 거래일을 자동
선택하지 않는다. "2025년 PER"만으로는 계산하지 않는다.

### 10.3 총시가총액 파생 (L1b 신설)

`l1b_krx_price_daily`는 **그대로 둔다** — PER 분자의 "주가"는 보통주 주가여야 하고,
그 테이블의 "보통주만"이라는 의미는 옳다. 파생 테이블을 신설한다.

```sql
CREATE TABLE l1b_krx_market_cap_daily (
    stock_code            TEXT    NOT NULL,  -- 보통주 코드, l1b_dart_corp 조인 키
    trade_date            TEXT    NOT NULL,
    common_market_cap     INTEGER NOT NULL,
    preferred_market_cap  INTEGER,           -- 우선주 없으면 0, 시세 결측이면 NULL
    total_market_cap      INTEGER,           -- 결측 전파
    preferred_issue_count INTEGER NOT NULL,
    preferred_issues_json TEXT CHECK (json_valid(preferred_issues_json)),
    PRIMARY KEY (stock_code, trade_date)
) STRICT;
```

- 우선주는 `isu_cd[:5]`가 보통주와 일치하는 종목으로 식별한다 (§1.6, §1.6.1).
- 우선주가 없는 회사는 `preferred_market_cap = 0`, `total = common`.
- **우선주가 존재하는데 해당일 시세가 없으면 `total_market_cap`은 `NULL`이다.
  0으로 채우지 않는다.**
- §1.6.1 계약이 깨지면 이 테이블을 만들지 않고 빌드를 실패시킨다.

### 10.4 PER 계약

```text
per = total_market_cap ÷ net_income_parent    # Decimal, EPS·float 경로 없음
```

- `period_policy = annual_only` (v1). 중간 IS 3m을 그대로 나누지 않는다.
- `net_income_parent <= 0` → `not_applicable / non_positive_earnings`
- `total_market_cap IS NULL` → `missing / missing_market_data`
- PBR·PSR·PCR도 동일하게 `total_market_cap`을 분자로 쓴다.

문서와 `reason_code`에 남길 한계:

| 항목 | 사실 |
|---|---|
| 우선주 | §10.3 파생으로 **총시총에 포함됨** |
| 자기주식 | KRX `list_shrs`는 상장주식수. 차감 여부가 L1b에 없음 |
| 액면분할 | 가격 미조정. **분할 전후 시계열 비교 금지** |
| 시점 불일치 | 기말 상장주식수 vs 기간 가중평균 주식수 |
| 우선주 배당 | 차감 없이 지배주주 순이익 전체 사용 |

### 10.5 공통 결과 컬럼

```text
value_text / unit / basis / status / reason_code / formula_version
source_rcept_no / source_rcept_date / source_correction_kind / source_available_at
input_fingerprint / provenance_json / compute_run_id
```

```sql
CHECK ((status = 'ok' AND value_text IS NOT NULL)
    OR (status <> 'ok' AND value_text IS NULL))
```

Decimal은 환경 독립성을 위해 정규 문자열로 저장한다.
SQLite `STRICT`에 JSON 타입은 없으므로 `TEXT CHECK(json_valid(...))`를 쓴다.

---

## 11. provenance와 입력 지문

formula는 provenance를 만들지 않는다. runner가 실제 선택한 입력을 기반으로 추가한다.

`provenance_json` 최소 항목: L1b table/column, corp_code/stock_code,
bsns_year/reprt_code, period_start/end/months, fiscal_calendar source,
fs_div, source_rcept_no/date, correction flag·kind, available_at, currency,
정규화된 입력값, market_date, TTM인 경우 구성 행 전부.

`input_fingerprint = SHA-256(canonical JSON)`, 포함 항목: indicator code,
formula version, 정렬된 입력 필드명과 Decimal 정규 문자열, 재무기간과 시장일,
fs_div, source receipt/date, correction kind, source_available_at, currency,
account-map version/hash, freshness-gate version, identity detector version,
**fiscal calendar version**.

---

## 12. 레지스트리

파일 자동 탐색이나 importlib 기반 플러그인 검색을 사용하지 않는다. 정적 레지스트리가 SSOT다.

시작 시 검증: 지표 코드 중복, 테이블명 중복, 잘못된 SQL 식별자, 존재하지 않는 L1b 컬럼,
계산 함수 시그니처와 입력 정의 불일치, 지원하지 않는 grain, 버전 누락,
통화·단위 규칙 누락, **`annualization = simple_scale` 사용**,
**`eps_basic`/`eps_diluted` 참조**.

새 지표 추가: 공식 파일 + 테이블 DDL + 레지스트리 한 줄 + 테스트.

---

## 13. 단계별 실행계획

### 0단계 — `domain/` 순수 패키지 ✅ 완료 (`5d5337d`)

구현: `domain/period.py`(이동), `domain/periodic_report_identity.py`,
`domain/amounts.py`, 순수성 계약 테스트.

검증 결과:
- `pytest 243 passed`, `ruff clean`
- 사업보고서 suffix로 결산월을 유도해 DART 실제 `reprt_code`와 대조:
  **34,120건 일치 / 불일치 0건**
- `domain → mystock.db` import 0건

리뷰 반영: Grok이 잡은 분기 역전(만호제강 `acc_mt=12`에서 1Q/3Q 조용히 뒤집힘)과
반기 테스트의 공허한 통과를 수정했다.

### A단계 — 결산월 달력과 정체성 감사 (읽기 전용)

구현:
- `db/derive/fiscal_calendar.py` — §2.4 알고리즘, `l1b_dart_fiscal_calendar`
- `db/derive/identity_audit.py` — §3.2 A단계 reason_code, `l1b_identity_quarantine`
- `layer1b.sql`에 두 테이블 DDL
- CLI: `mystock-l1 l1b fiscal-calendar`, `mystock-l1 l1b identity-audit`

검증 (실측 기대값, 이 수치가 안 나오면 중단·보고):
- 달력 확정 **10,970 / 11,087 셀 (98.9%)**
  — `annual_report` 8,070 / `carried_forward` 2,900
- 차단 117셀, 격리 원장 138건(차단 117 / 경고 21)
  — reason: `CELL_INCONSISTENT` 62 / `NO_FISCAL_EVIDENCE` 52 /
  `ACC_MT_MISMATCH` 22 / `API_YEAR_MISMATCH` 1 / `FISCAL_CHANGE` 1
- 공시 34,346건 대조 → **일치 34,144 / 오답 0 / 차단 202**
- 만호제강·메이슨캐피탈이 `ACC_MT_MISMATCH`로 분류된다
- 코스나인이 `API_YEAR_MISMATCH`로 분리된다
- DB 읽기만 하며 API 호출이 없다
- 재실행 결과 해시가 동일하다

**중단 조건**: 위 수치가 재현되지 않거나 §1.3 유형으로 설명되지 않는 새 패턴 발견 시
추정하지 않고 즉시 보고.

### A2a단계 — 정정 범위 원천 증거 보존 (L1a)

구현:
- DART 정정공시 원문에서 `정정 대상·사유·사항` 구조를 수집하고 raw 원문을
  append-only로 보존한다.
- 원문 파싱 결과는 원문 위치·해시·parser version과 함께 L1a에 보존한다.
- 기존 `fetch` 행의 시각·상태·행 수·raw 경로를 조회 증거로 재사용한다.
  별도 query-log를 신설하지 않는다.
- 수집과 판정을 분리한다. L1a build는 원문을 보존하고, L1b build는 API 호출 없이
  이 증거만 소비한다.

검증:
- fixture: 임원 변경, 주소 변경, 오탈 정정, 재무제표 수정, 주석 수정,
  감사의견 수정, 복합 정정, 파싱 불가.
- 동일 raw 입력의 재실행 해시가 동일하고 API 호출이 없다.
- 실제 수집·백필은 별도 명시 승인 없이 실행하지 않는다.

**중단 조건**: 정정 원문에 변경 범위 증거가 없거나, 구조가 복수 해석을 허용하는
실제 형식이 발견되면 임의 분류하지 않고 `unproven`으로 보존·보고한다.

### A2b단계 — L1b current fact 최신성 수정

구현:
- `filing.py`가 `domain.periodic_report_identity`와 달력 사용
  (기존 `client.classify_periodic_report`의 03/09 고정 규칙 제거)
- `accounts.py`가 `MAX(fetch_id)`만으로 current fact를 결정하지 않음
- §3.3의 원천 증거로 정정 접수를 `financial | non_financial | unproven`으로 판정
- `non_financial`은 재무 head를 전진시키지 않고, `financial`의 최신 proven receipt
  payload만 BS/IS/CF로 발행
- `financial`이며 payload 미확인은 `blocked_missing_payload`, 원천 증거 부족은
  `freshness_unproven`으로 차단 원장에 기록
- **선택된 보고서의 모든 statement가 동일 접수번호**인지 검증
  (현재는 statement 내부만 검사)
- `net_income_parent` 컬럼 파생 (§1.5)
- `l1b_krx_market_cap_daily` 파생 + §1.6.1 계약 검증
- L1b 차단 원장

기존 계약 처리:

| 대상 | 처리 |
|---|---|
| `l1b_dart_fs_*.has_later_correction` | 게이트 상태와 중복 → 제거 |
| `reconcile.stale_financials()` | 새 감사로 대체, 차이를 A단계에서 전수 설명 후 제거 |
| `mystock-l1 dart refetch-stale` | 유지 (L1a 수집 명령이므로 레이어가 다름) |
| `test_dart_filings_reconcile.py` 관련 3개 | 새 감사 테스트로 이관 |
| `test_l1b_accounts_integration.py:79` | `has_later_correction` 참조 제거 |

**중단 조건**: `financial`로 증명된 최신 correction payload와 원문 숫자의 연결을
증명할 수 없는 새 패턴, CFS/OFS가 보고서 단위로 선택되지 않는 사례,
statement별 접수번호가 다른 실제 사례. `non_financial`이 증명된 접수는 재무 payload
미존재를 이유로 차단하지 않는다.

### B단계 — 소규모 probe (published 테이블 미생성)

지표 3개: `operating_profit_margin`(same_period), `debt_to_equity_ratio`(same_period),
`return_on_equity`(annual_only).

probe 사례: 정정 없음 / 최신 정정 payload 확인됨 / 미확인 / 정정의 정정 / 같은 날 정정 /
비12월 결산 / `acc_mt` 오류 corp / 결산월 변경 corp / API 연도 불일치 corp /
`carried_forward` 셀 / ROE 현재 eligible·이전 stale / BS·IS·CF 접수번호 불일치 synthetic /
CFS 존재와 OFS-only / 0 또는 음수 자본 / 매출·영업이익 NULL / 비KRW 통화 /
중간보고서 ROE가 `not_applicable`로 떨어지는지 / `l1b_dart_corp`에 없는 301곳 /
우선주 보유사의 총시총 > 보통주 시총 / 우선주 시세 결측 시 NULL 전파.

완료 조건: 차단 건에 계산 함수 미호출 / 정정 최신 payload 사례를 L1a 원본 금액과
수동 대조 / 모든 실패가 안정적 상태 또는 명시적 예외로 재현 / **사람이 검토·승인**.

### C단계 — L2a 기반

엄격 숫자 변환, `CalculationResult`, input loader, fingerprint, 정적 registry,
runner, staging 테이블, result publisher, compute-run·blocked-report 메타데이터.

### D단계 — 3개 지표 전체 계산

원자성: staging에 전부 계산 → PK·건수·상태·provenance·fingerprint 검증
→ `BEGIN IMMEDIATE` → 지표 테이블 교체 → compute run·차단 원장 기록 → `COMMIT`.

### E단계 — 지표 확장

같은 statement → 교차 statement → 이전 기간 평균·YoY·CAGR →
가치평가 배수 → TTM → Piotroski.

각 지표 추가 전 필수 증거: 필요한 L1b 컬럼 존재 / 실제 데이터 커버리지 측정 /
시간 의미 문서화 / 통화·단위 규칙 / 누락·음수·0·stale fixture / 대체 계정 미사용 확인.

---

## 14. 초기 확장 후보

```text
operating_profit_margin / net_profit_margin / gross_profit_margin
debt_to_equity_ratio / current_ratio
return_on_equity / return_on_assets / asset_turnover_ratio
operating_cash_flow_to_net_income (annual_only) / free_cash_flow
revenue_yoy_growth / operating_profit_yoy_growth / net_income_yoy_growth
revenue_cagr_3year
price_to_earnings_ratio / price_to_book_ratio / price_to_sales_ratio
price_to_cash_flow_ratio
```

`free_cash_flow`는 `CFO - CAPEX`를 바로 확정하지 않는다. CAPEX account-id 범위와
gross/net 의미를 먼저 고정한다. Piotroski는 마지막에 검토한다.

---

## 15. 금지사항

- 오래된 재무값을 최신 정정값처럼 사용
- 정정 유형만 보고 숫자가 변하지 않았다고 추정
- 재무 API 0행·이전 접수번호 반환·`rm` 표시만으로 비재무 정정이라고 판정
- 임원·주소 등 비재무 정정을 재무 최신성 head로 취급
- L2a→L2b에서 정정 범위를 늦게 필터링
- `MAX(fetch_id)`를 최신 정정본으로 간주
- 접수번호 앞자리에서 접수일 추정
- **최신 `acc_mt`로 과거 보고서의 정체성을 판정**
- **결산월을 증명 없이 이월** (그 해 공시로 검증하지 않고)
- 비12월 결산사를 3월/9월 규칙으로 분류
- 불명확한 보고서코드를 가까운 분기로 보정
- **중간 flow를 `×4`, `×2`로 단순 연율화**
- **IS 3개월값과 CF YTD값을 기간 확인 없이 결합**
- 계정별 CFS/OFS 혼합, statement별 서로 다른 접수번호 혼합
- NULL을 0으로 대체
- **보통주 시총만으로 회사 시가총액을 대신**
- **우선주 시세 결측을 0으로 채워 총시총을 만들어냄**
- **종목코드 앞 5자리 연결 계약(§1.6.1)을 검증 없이 가정**
- 가까운 거래일 주가 자동 선택
- **float 기반 재무 계산 (`eps_*` REAL 컬럼 사용 포함)**
- 동적 파일 스캔으로 지표 자동 등록
- 공식 모듈에서 DB·파일·네트워크·시계 접근
- **상위 레이어를 하위 레이어가 import**
- 부분 발행을 사용자 인지 없이 수행
- quarantine을 영구 무시 목록으로 사용

---

## 16. 최종 완료 기준

- 결산월이 `(회사, 회계연도)` grain으로 증명되어 L1b에 물질화된다.
- L1b current FS 행은 최신 proven receipt payload만 포함한다.
- 재무 최신성 head는 재무 영향이 원천 증거로 증명된 정정만 전진한다.
- 증명된 비재무 정정은 이전 proven 재무 payload의 발행을 막지 않는다.
- 정정 범위를 증명할 수 없으면 `freshness_unproven`으로 명시적 차단한다.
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

---

## 17. 리뷰 반영 기록

### v1 → v3에서 뒤집힌 판단

| v1 | v3 |
|---|---|
| 27개 conflict는 원인 미상 | `acc_mt` 오류 + 결산월 변경 이력으로 규명 (Grok 발견, 실측 검증) |
| 비12월 결산 가설 배제됨 | **오류.** `acc_mt`로 모집단을 정의한 순환 논증 |
| `l1b_dart_corp.fiscal_month` 단일값으로 정체성 판정 | `(회사, 회계연도)` grain 달력 (§2) |
| 기본 모드 = 차단 1건이라도 있으면 전체 실패 | 계약 실패와 데이터 미증명 분리, 기본 scope를 최신 슬롯으로 |
| 연율화가 표준 계산법 | 단순 배수 금지, `period_policy`로 지표별 선언 |
| `l2a/filing/periodic_report_identity.py` | `domain/periodic_report_identity.py` |
| PER 입력 미정의 | `total_market_cap ÷ net_income_parent`, EPS 완전 배제 |
| 시가총액 미다룸 | 우선주 113종목 배제 문제 → `l1b_krx_market_cap_daily` 신설 |

### Codex (gpt-5.2, 2회 독립 실행 수렴)

반영: `domain/` 패키지 배치 / 순수성 3중 강제 / `scope = latest_by_definition` /
baseline을 anomaly fingerprint로 고정 / `trade_date < available_at` /
`period_policy` 레지스트리 필드 / 중간보고서 OCF·순이익 `not_applicable`.

### Z.ai (glm-5.2)

반영: 지배주주 귀속 순이익 문제 제기(근거는 틀렸으나 결론은 타당) / baseline 조작 위험.

미채택: "`listed_shares`에 우선주가 섞임"(**실측 반증**) / 신규 `core_contracts/` 패키지 /
"실패율 5% 임계치" / "27개를 fixture로 고정".

### Grok 4.5

반영: **27개 conflict 원인 규명** / **분기 1Q/3Q 조용한 역전 발견** /
결산월을 보고서 grain으로 분리 / `unblock_criterion` 있는 quarantine /
계약실패와 데이터차단의 exit code 분리 / `--fail-on-block-delta`.

### 사용자 지적

- "시가총액은 우선주도 합쳐야 한다" → §1.6, §10.3 신설
- "결산월은 L1b 기업정보에 있어야지, 이름 파싱은 하드코딩이다" → §2 전면 재설계.
  A/B/C/D 4안 전수 대조 후 D 채택

---

## 18. 진행 순서

```text
0단계 domain 패키지          ✅ 완료 (5d5337d)
→ A단계 결산월 달력·정체성 감사 ✅ 완료 (8c0332c)
→ 결과 검토
→ A2a단계 정정 범위 원천 증거 보존 (L1a)   ← 현재
→ A2b단계 L1b 재무 최신성 수정 + net_income_parent + market_cap
→ B단계 3개 지표 probe
→ 사용자 결과 확인
→ C/D단계 L2a 기반 및 전체 계산
→ E단계 지표 확장
```

A단계와 B단계에서 계획과 실제 데이터가 다르면 추정하지 않고 즉시 중단·보고한다.
