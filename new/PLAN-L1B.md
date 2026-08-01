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

## 미결정 / 주의

- `sga`(판관비) 커버리지 미확인 — 4단계에서 확인 후 컬럼 포함 여부 결정
- `eps` 단위가 원/주라 정수 아님 — 타입 별도 처리 필요
- 재무제표는 **2023~2026년만** 보유(사용자가 매일 수동 백필 중). L1b도 그 범위만 채워짐
- `has_later_correction` 플래그는 "정정공시가 나중에 있다"만 알려줄 뿐, 우리 값이 정정 전인지 후인지는 **알 수 없다**(DART API가 정정 후에도 같은 `rcept_no` 반환 — HANDOFF.md 참고)
