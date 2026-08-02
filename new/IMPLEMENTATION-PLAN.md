# L1b 구현 계획서

> **SUPERSEDED HISTORICAL PLAN (2026-08-03).**
> 이 문서는 현재 구현 지침이 아니다. 활성 아키텍처와 명령은
> `../AGENTS.md`, 현재 L1b/L2a 결정과 검증 상태는
> `../.notes/L2A-REMEDIATION-DECISIONS.md` 및
> `../.omo/plans/l2a-remediation.md`를 따른다. 아래 내용은 변경 전
> prefixed-schema 계획의 역사적 기록으로만 보존한다.

작성: 2026-08-01. 설계 근거와 결정 이유는 `PLAN-L1B.md`에, 여기는 **무엇을 어떻게 만드는가**만 적는다.

아래의 원래 지시문과 계획은 실행하지 않는다.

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

### 2단계 — `period.py`
순수함수 + 48조합(12결산월 × 4보고서) 테스트. **위 공식과 실측 표를 테스트에 그대로 넣을 것.**

### 3단계 — `l1b_dart_filing`
`normalize_report_name`/`classify_periodic_report` 재사용. 정정 4종 분류.

검증: 정기공시 건수가 `dart_filing` 50,196행 중 합리적 비율인가

### 4단계 — `account_map.json` + `l1b_dart_fs_bs/is/cf`
가장 크다. `available_at`은 3단계 결과와 조인해서 채운다.

검증: 계정별 커버리지가 위 표(2,677 / 2,557 / 2,670 …)와 **일치**해야 한다. 어긋나면 매핑이 틀린 것이다.

## 금지 사항

- L1a 테이블 수정 — 재수집에 며칠치 API 쿼터가 든다
- `new/mystock/db/ingestion/` 아래 파일 수정
- 통화가 KRW가 아니라고 행을 버리는 것 — 컬럼에 보존한다
- 원본에 없는 값 추정 (조정주가, 환산금액 등)
- 계획과 데이터가 어긋날 때 임의 판단 — 멈추고 보고
