# L2a 실행계획 및 결과

최종 갱신: 2026-08-02

브랜치: `refactor/structure-g-h`

현행 코드: repository root의 `mystock/` (`src/mystock/`은 보존 archive 경로)

> **Superseded historical baseline.** 이 문서의 append-only C/D 결과는
> 2026-08 L2a remediation 이전 상태를 기록한 과거 자료다. 현재 계약, 실행 순서,
> 검증 게이트의 SSOT는
> [L2A-REMEDIATION-PLAN.md](L2A-REMEDIATION-PLAN.md)와
> [L2A-REMEDIATION-DECISIONS.md](L2A-REMEDIATION-DECISIONS.md)다.
> 이 문서의 run-history/staging/publisher 지시는 다시 구현하지 않는다.

과거 계획, 리뷰 원문, stage 작업지시, diff, 별도 handoff 문서는 혼선을 막기 위해
삭제했다. 과거 tracked 문서는 Git 이력에서 복구할 수 있다.

## 1. 상위 계약

1. 데이터와 import는 `L1a -> L1b -> L2a -> L2b` 한 방향이다.
2. L2 계산은 L1b만 읽는다. L1a raw나 외부 API를 다시 읽지 않는다.
3. L1b는 L1a만으로, L2는 L1b만으로 결정적으로 재구축된다.
4. 공식 함수는 전달받은 숫자만 계산하며 DB·파일·네트워크·시계에 접근하지 않는다.
5. 금액과 비율은 `Decimal` 및 `ok | missing | not_applicable | invalid_input` 계약을 따른다.
6. NULL을 0으로 채우지 않고, 증명할 수 없는 입력은 추정하지 않는다.
7. 조용한 오답보다 명시적 차단을 우선한다.
8. 실제 API·ingestion·backfill과 기존 DB 삭제·재구축은 별도 사용자 승인 없이 실행하지 않는다.

## 2. 실행 방식

루트가 직접 오케스트레이터 역할을 한다. 별도 오케스트레이터 agent를 만들지 않는다.

- 루트: 계획·범위·중단 판단, agent 생성, diff·DB·테스트 독립 검증, 단계 커밋
- worker: 제품 코드 수정 전담, 하위 agent 생성과 커밋 금지
- reviewer: read-only 전체 코드 감사, finding을 worker에게 직접 전달
- tester: read-only 전체 QA·실데이터 읽기 전용 검증, 실패를 worker에게 직접 전달
- 완료된 Paseo agent는 즉시 archive한다.

단계별 게이트:

```text
구현 -> 독립 리뷰 -> 독립 QA -> worker 수정 -> 전체 재검증 -> 루트 검증 -> 단계 커밋
```

## 3. 단계 상태

| 단계 | 상태 | 커밋 | 결과 |
|---|---|---|---|
| 0. domain 순수 패키지 | 완료 | `5d5337d` | 결산월 인식 보고서 정체성, 순수성 계약 |
| A. 결산월 달력·정체성 감사 | 완료 | `8c0332c` | 달력 10,970/11,087, 차단 117, 격리 138 |
| 계획 수정 | 완료 | `b385466` | 재무 최신성을 공시 목록이 아닌 재무 payload 기준으로 확정 |
| A2. L1b 최신 재무 fact·총시총 | 완료 | `87fa7cc` | 최신 payload, provenance/quarantine, net income parent, 우선주 포함 시총 |
| B. 3개 지표 probe | 완료 | `daa47ff` | 309 tests, 독립 리뷰·QA·사용자 승인 완료 |
| C. L2a 기반 | 완료 | `6e46773` | 별도 L2a DB, result/registry/fingerprint/staging/publisher |
| D. 3개 지표 전체 계산 | 완료 | `6e46773` | OPM·D/E·ROE 원자적 append-only 발행 |
| E. 지표 확장 | 후속 연기 | - | 2026-08-02 사용자 결정; 현 구현 테스트 후 별도 계획 |

## 4. A단계 확정 결과

회계연도별 결산월 달력과 정체성 격리 원장을 L1b에 추가했다.

- 대상 셀: 11,087
- 확정: 10,970 (`annual_report=8,070`, `carried_forward=2,900`)
- 차단: 117
- quarantine: 138 (`blocks=117`, `warnings=21`)
- reason: `CELL_INCONSISTENT=62`, `NO_FISCAL_EVIDENCE=52`,
  `ACC_MT_MISMATCH=22`, `API_YEAR_MISMATCH=1`, `FISCAL_CHANGE=1`
- `period_months > 12`: 0
- 코스나인 `00442455/2024`: calendar 0, `API_YEAR_MISMATCH`
- 직전 `Y-1`이 확정된 경우에만 결산월을 이월한다.
- 재실행 결과가 결정적이며 API 호출이 없다.

## 5. A2 확정 설계와 결과

### 5.1 최신 재무 payload 선택

공시 목록의 최신 정정 접수번호나 정정 접두사는 재무 최신성 기준이 아니다.

```text
재무 조회 키 = (corp_code, bsns_year, reprt_code, fs_div)
최신 시도 = 성공 fetch 중 fetched_at DESC, fetch.id DESC
재무 head = 선택 payload 내부 dart_financial_row.rcept_no
```

- 재조회 payload의 receipt가 바뀔 때만 재무 정정으로 취급한다.
- 임원·주소 등 더 늦은 비재무 공시는 재무 head를 전진하거나 차단하지 않는다.
- 최신 성공 payload가 0행·raw 누락·row_count 불일치·receipt 혼합이면 이전 값으로
  fallback하지 않고 quarantine에 기록한다.
- 같은 receipt인데 내용 fingerprint가 다르면 `SAME_RECEIPT_PAYLOAD_CONFLICT`로 차단한다.
- CFS/OFS는 보고서 단위로 선택하고 BS/IS/CF receipt 일관성을 검증한다.
- 선택 provenance는 fetch, raw, receipt, payload SHA-256, API 상태를 기록한다.

실데이터 읽기 전용 검증:

- 최신 성공 재무 payload: 34,522
- CFS/OFS 조합: 27,233 / 7,289
- 0행·raw 누락·row_count 불일치·receipt 혼합·statement mismatch: 0
- `00105101/FY2025`: 최신 CFS/OFS payload receipt `20260318000261`

### 5.2 추가 산출물

- CFS `net_income_parent`: 부모기업 소유주 귀속 순이익
- OFS `net_income_parent`: `ProfitLoss`
- 회사 총시총: 보통주와 모든 우선주 issue 시총 합산
- 최신 KRX일 `20260731`: 전체 2,763, 보통주 2,650, 우선주 계열 113
- 종목코드 계약: 보통주 끝자리 0, prefix 중복 0, 고아 prefix 0
- 우선주 시세 결측은 0 대체 없이 NULL로 전파
- L1b 전체 build는 단일 transaction이며 실패 시 rollback
- pre-A2 schema는 행 변경 전에 guard로 중단하며 ALTER migration은 없다.
- `has_later_correction`과 filing 기반 stale 판단을 제거했다.

검증 결과:

- 전체 pytest: 282 passed
- Ruff: clean
- `git diff --check`: clean
- 독립 전체 QA와 code audit: blocking finding 0

## 6. B단계 확정 결과

목표는 published L2 테이블 없이 다음 3개 지표를 probe하는 것이다.

- `operating_profit_margin`: `operating_profit / revenue`, `same_period`
- `debt_to_equity_ratio`: `total_liabilities / total_equity`, `same_period`
- `return_on_equity`: `net_income_parent / equity`, `annual_only`

구현:

- `mystock/l2a/formulas/profitability.py`
- `mystock/l2a/formulas/solvency.py`
- `mystock/l2a/probe.py`
- `tests/test_l2a_probe.py`
- `tests/fixtures/`
- `tests/test_domain_purity_contract.py`

최종 검증:

- 전체 pytest: 309 passed
- Ruff와 `git diff --check`: clean
- 정상·재무 receipt 변경·동일시각 tie·비재무 filing 정정 무시
- 불완전 payload·statement mismatch·비12월·달력 차단
- CFS/OFS-only·ROE annual-only·0/음수 자본·NULL·비KRW
- 우선주 포함 총시총과 우선주 결측 NULL
- 차단·결측 경로에서 공식 함수 미호출을 spy로 검증
- fixture 수동 대조: OPM `40 / 200 = 0.2`

- 독립 reviewer: blocking finding 0
- 독립 tester: 전체 시나리오 PASS
- 루트 재검증: 309 passed, Ruff/diff clean
- 사용자 승인 후 `daa47ff`로 커밋
- 실제 `data/db/layer1b.db`는 pre-A2 schema이므로 쓰거나 삭제하지 않았다.
- fresh A2 L1b 실데이터 probe는 별도 승인 후 안전한 새 경로에서 수행한다.

## 7. C/D/E 실행계획

### C. L2a 기반

- 엄격 숫자 변환과 `CalculationResult`
- L1b input loader, eligibility/freshness/period gate
- 정적 registry와 fingerprint
- staging, result publisher, compute run, blocked report metadata
- 공식 파일의 I/O 순수성 강제

### D. 3개 지표 전체 계산

```text
staging 계산
-> PK·건수·status·provenance·fingerprint 검증
-> BEGIN IMMEDIATE
-> 지표 테이블 교체
-> compute run·차단 원장 기록
-> COMMIT
```

부분 발행은 금지하고 실패 시 전체 rollback한다.

### E. 지표 확장

```text
same statement
-> cross statement
-> 이전 기간 평균·YoY·CAGR
-> valuation multiples
-> TTM
-> Piotroski
```

각 지표는 L1b 컬럼·커버리지·시간 의미·통화·단위·NULL/0/음수·stale fixture가
증명된 뒤에만 추가한다. `free_cash_flow`와 Piotroski는 마지막에 검토한다.

## 7.1 C/D 확정 결과

- L2a는 L1b와 분리된 `data/db/layer2a.db`에 저장한다.
- `l2_compute_run`, `l2_indicator_value`, `l2_blocked_report`는 append-only 이력이다.
- TEMP staging을 검증한 뒤 `BEGIN IMMEDIATE` 한 transaction에서 run·값·차단 원장을
  함께 발행한다. 실패하면 값과 차단 행은 0건이며 failed run만 별도 기록한다.
- L1b는 read transaction snapshot으로만 읽으며 L1b/L2a 동일 물리 DB 경로를 거부한다.
- Decimal은 canonical text로 저장하고 float 입력을 거부한다.
- registry, L1b schema, 선택 입력 내용과 provenance fingerprint를 보존한다.
- 동일 입력 재실행은 새 run으로 남지만 fingerprint가 동일하여 비교 가능하다.
- 기존 비호환 L2a schema는 행 변경 전에 guard로 중단한다.
- B단계의 OPM, D/E, ROE를 전체 runner에 연결했다.
- 독립 reviewer가 content fingerprint, 동일 DB 경로, 기존 schema guard 결함 3건을
  발견했고 동일 worker가 수정한 뒤 blocking/high/medium finding 0으로 재감사됐다.
- 독립 tester 전체 QA와 루트 재검증이 통과했다.
- repository root 전체 pytest 317 passed, Ruff와 `git diff --check` clean.
- 실제 API·ingestion·backfill 및 기존 실데이터 DB 쓰기는 수행하지 않았다.

E단계는 범주와 순서만 있고 개별 지표의 L1b 입력·시간 의미·통화·단위·coverage
계약이 아직 없다. 조용한 오답 방지 원칙에 따라 임의 확장하지 않았고, 2026-08-02
사용자가 현 구현을 먼저 테스트한 뒤 지표 확장을 별도 작업으로 진행하기로 결정했다.

## 7.2 이번 실행 범위 완료

이번 실행 범위는 0/A/A2/B/C/D이며 모두 구현·독립 리뷰·독립 QA·루트 검증과
커밋을 완료했다. 현재 사용자 테스트가 가능한 기준선은 다음과 같다.

- 기능 커밋: `6e46773` (`feat(l2a): 3개 지표 원자 발행 기반 구현`)
- 결과 문서 커밋: `ad7fd6a` (`docs(l2a): C/D 실행 결과와 E 보류 조건 기록`)
- 최종 자동 검증: repository root pytest 317 passed, Ruff clean, `git diff --check` clean
- 구현 지표: OPM, D/E, ROE
- 외부 API·ingestion·backfill 및 기존 실데이터 DB 쓰기: 수행하지 않음
- 후속 범위: 사용자 테스트 결과 반영과 E 지표 확장 계획 수립

## 8. 중단 조건과 금지사항

- L2가 L1a/raw/API를 직접 읽는 설계
- 공시 목록 최신 receipt를 재무 최신성으로 사용하는 설계
- 최신 성공 payload 문제에서 이전 payload로 조용히 fallback
- 계정별 CFS/OFS 혼합 또는 statement별 receipt 혼합
- 최신 `acc_mt`로 과거 보고서 정체성 판정
- 결산월을 증명 없이 이월
- IS 3개월과 CF YTD를 기간 확인 없이 결합
- 중간 flow 단순 연율화
- NULL 또는 우선주 결측을 0으로 대체
- 보통주 시총만 회사 시총으로 사용
- float 기반 재무 계산
- 동적 파일 스캔 registry
- 하위 계층의 상위 계층 import
- 사용자 인지 없는 부분 발행

계획과 실데이터가 다르거나 새로운 receipt/CFS/OFS/statement 혼합 패턴이 발견되면
추정하지 않고 즉시 중단해 이 문서에 증거와 해제 조건을 기록한다.

## 9. 최종 완료 기준

- L1b current FS가 조회 키별 최신 proven payload만 포함한다.
- 정정 전 값이 최신값으로 위장되어 계산되지 않는다.
- 결산월·period·CFS/OFS·receipt·통화·단위가 증명된다.
- probe 및 전체 계산의 모든 차단 경로에서 공식 함수가 호출되지 않는다.
- provenance와 fingerprint가 모든 발행 결과에서 역추적된다.
- 재실행이 결정적이고 전체 발행이 원자적이다.
- 전체 pytest, Ruff, `git diff --check`가 통과한다.
- 실제 API 호출 없이 L2a 계산과 재계산이 가능하다.
