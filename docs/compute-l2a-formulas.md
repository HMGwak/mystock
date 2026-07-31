# L2a formula 계층 (2단: statements / price)

상태: **초안**. 학문·실무에서 쓰는 통용 분류를 폴더명으로 쓴다.

원칙:

- 파일 하나 = 지표 하나 (`DEFINITION` + `compute` wiring)
- **전부 L2a** (L1b 1차). L2b 폴더에 두지 않음
- 상위 2단: 입력 성격 (`statements` vs `price`)  
- 하위: 분석 카테고리 (profitability, solvency, …)

---

## 목표 트리

```text
compute/l2a/formula/
├── statements/                 # 재무제표(L1b account)만으로 계산
│   ├── profitability/          # 수익성
│   │   ├── return_on_equity.py
│   │   ├── return_on_assets.py
│   │   ├── operating_profit_margin.py
│   │   ├── net_profit_margin.py
│   │   └── gross_profit_margin.py
│   ├── solvency/               # 안정성·지급여력 (leverage / liquidity / coverage)
│   │   ├── debt_to_equity_ratio.py
│   │   ├── current_ratio.py
│   │   └── interest_coverage_ratio.py
│   ├── efficiency/             # 활동성·회전
│   │   └── asset_turnover_ratio.py
│   ├── growth/                 # 성장
│   │   ├── revenue_year_over_year_growth.py
│   │   ├── operating_profit_year_over_year_growth.py
│   │   ├── net_income_year_over_year_growth.py
│   │   └── revenue_compound_annual_growth_rate_3year.py
│   ├── cash_flow/              # 현금흐름
│   │   ├── operating_cash_flow.py
│   │   ├── free_cash_flow.py
│   │   └── operating_cash_flow_to_net_income.py
│   └── quality/                # 품질·종합 점수 (재무 기반)
│       └── piotroski_score.py
│
└── price/                      # 시세(L1b market) × 재무 분모 — 가격 배수
    └── valuation/
        ├── price_to_earnings_ratio.py   # PER
        ├── price_to_book_ratio.py       # PBR
        ├── price_to_sales_ratio.py      # PSR
        └── price_to_cash_flow_ratio.py  # PCR
```

---

## 폴더 용어 근거

| 폴더 | 통용 의미 | 이 프로젝트 범위 |
| --- | --- | --- |
| **statements** | Financial statement analysis 입력 | BS/IS/CF 계정만 |
| **price** | Market price / market cap 결합 | 시총(또는 주가) 분자 |
| **profitability** | 수익성 | ROE, ROA, margins |
| **solvency** | 지급여력·레버리지·유동성 | D/E, current, interest coverage |
| **efficiency** | Activity / asset efficiency | asset turnover |
| **growth** | Growth rates | YoY, CAGR |
| **cash_flow** | Cash flow metrics | OCF, FCF, OCF/NI |
| **quality** | Accounting / fundamental quality | Piotroski F-score |
| **valuation** | Valuation multiples | PER, PBR, PSR, PCR |

`valuation` 대신 상위만 `price/` 로 두고 파일을 바로 둘 수도 있으나,  
statements 쪽과 대칭을 맞추려면 **`price/valuation/`** 이 읽기 좋다.

---

## 카탈로그와의 관계 (현행)

현 `catalog.py` 의 CATALOG_A / B 는 발행 묶음 이름일 뿐, 폴더와 1:1일 필요 없음.

| Catalog (현) | formula 위치 |
| --- | --- |
| A 수익성 | `statements/profitability/` |
| A 안정성 | `statements/solvency/` |
| A 회전 | `statements/efficiency/` |
| B 성장 | `statements/growth/` |
| B 현금 | `statements/cash_flow/` |
| B 가치 | `price/valuation/` |
| B Piotroski | `statements/quality/` |

`catalog.py` 는 계속 **정적 import** 로 조립 (디렉터리 스캔 금지).

---

## 현행 위치 → 목표 (이동 맵)

현재: `src/mystock/indicators/l2a/<file>.py` (flat 21개).

| 파일 | 목표 |
| --- | --- |
| return_on_equity, return_on_assets, \*_margin | statements/profitability/ |
| debt_to_equity, current_ratio, interest_coverage | statements/solvency/ |
| asset_turnover_ratio | statements/efficiency/ |
| \*_year_over_year_growth, revenue_cagr_3y | statements/growth/ |
| operating_cash_flow, free_cash_flow, ocf_to_ni | statements/cash_flow/ |
| piotroski_score | statements/quality/ |
| price_to_* | price/valuation/ |

---

## 하지 않는 것 (이 문서 범위)

- 수식·status 정책 변경  
- L2b로 valuation 되돌리기  
- accounts / terms / catalog 리네임 (후속)
