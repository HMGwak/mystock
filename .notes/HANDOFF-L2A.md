# L2a 작업 인계 문서

작성일: 2026-08-02
브랜치: `refactor/structure-g-h`
다음 세션에서 이걸 먼저 읽어라.

## 지금 뭘 하고 있는가

**구현 중이다. 계획 수립은 끝났다.** L2a(지표 계산) 계획서 §13의 단계를 순서대로
실행하고 있다.

```
0단계 domain 패키지            ✅ 완료·커밋 (5d5337d)
A단계 결산월 달력·정체성 감사    ◀ 구현·리뷰·수정 완료, 커밋 직전 (지금 여기)
A2단계 L1b 최신성 수정         대기
B단계 3개 지표 probe          대기
C/D단계 L2a 기반·전체 계산      대기
E단계 지표 확장               대기
```

## 계획서 (SSOT)

**`.notes/plans/l2a-corrected-indicators-implementation-plan.md`** (v3, 커밋 `d24c6d8`)

전체 설계 근거, 실측 데이터, 알고리즘이 여기 다 있다. 이 문서를 다시 안 읽고
작업하면 안 된다. 특히:

- §0 상위 원칙 — "**오답보다 차단이 낫다**"가 여러 설계 선택을 지배한다
- §2 결산월 달력 — A단계의 핵심. A/B/C/D 4안을 34,346건 전수 대조해 D안 채택
- §13 단계별 실행계획 — 각 단계의 구현 목록, 검증 기준, 중단 조건

## 오케스트레이션 방식

**나(Claude)는 오케스트레이터다. 우체통이 되지 마라 — 매 라운드 직접 검증하라.**

```
Codex (gpt-5.6-luna, agent 2a7da1c7-26b0-401d-bc67-de88396eb9ba) → 구현
Grok  (grok-4.5, Paseo mcp)                                     → 코드리뷰
나                                                                → 실측 검증 + 중재
```

- Codex 세션 ID `2a7da1c7-26b0-401d-bc67-de88396eb9ba` — `SendMessage`로 재개 가능,
  전체 맥락 보존됨. 새로 만들지 말고 이 세션에 계속 보내라.
- Grok는 매번 새 agent로 만들었다 (`mcp__paseo__create_agent`). 리뷰 전용이라
  세션 유지 필요성이 낮다.
- Z.ai는 라운드에서 뺐다 — 우선주 판단을 실측으로 반증당한 뒤로 신뢰도 낮음.
  Codex가 자체적으로 Z.ai 사전 검토를 썼다고 보고한 적 있는데, 그건 Codex 재량이었다.

**패턴**: Codex 구현 → 내가 pytest/ruff/실제 DB로 직접 검증 → diff를 Grok에 리뷰
요청(발견 내용 미리 알려주지 않음, 독립성 유지) → Grok 결과를 내가 다시 DB로 검증 →
확정된 결함만 모아 Codex에 수정 지시 → 재검증. **절대 Codex나 Grok의 "통과했다"는
말을 그대로 믿지 마라.** 매번 직접 pytest를 돌리고 실제 DB 쿼리로 숫자를 재현했다.
지금까지 두 라운드 모두 이 방식으로 실제 결함을 잡아냈다.

## A단계 현재 상태 — 커밋 직전

### 검증된 산출물

파일 (전부 미커밋, `new/`, `.notes/` 아래):

```
new/mystock/db/derive/fiscal_calendar.py    -- 신규
new/mystock/db/derive/identity_audit.py     -- 신규
new/mystock/db/storage/layer1b.sql          -- 테이블 2개 추가
new/mystock/domain/period.py                -- annual_period_months 추가
new/mystock/domain/periodic_report_identity.py  -- parse_report_suffix 추가
new/mystock/presentation/cli.py             -- fiscal-calendar, identity-audit 서브커맨드
new/tests/test_l1b_fiscal_calendar.py       -- 신규
new/tests/test_l1b_identity_audit.py        -- 신규
```

### 마지막으로 내가 한 것 (미검증 상태로 남음)

`connection.py`에서 Codex가 넣은 `ALTER TABLE` 마이그레이션 경로(`_ensure_layer1b_extensions`)를
**내가 직접 제거했다.** 이유: `layer1b.sql` 자체 설계 규칙 —

> no migrations, no triggers: this database is rebuildable from layer1a.db at any
> time, so it must be safe to delete

전체 재빌드가 80초밖에 안 걸린다는 걸 실측했고(`mystock-l1 l1b build`), 새 컬럼
(`blocks_calculation`, `unblock_condition_json`)은 이미 `layer1b.sql`의 기본 DDL에
들어있으므로 마이그레이션이 불필요했다. 이 편집 후:

```
pytest: 251 passed  (편집 전과 동일 — 회귀 없음, 확인 완료)
layer1b.sql에 blocks_calculation, unblock_condition_json 컬럼이 이미 있음 (확인 완료)
```

**미완료**: `ruff check`를 이 편집 후 다시 안 돌렸다. `mystock-l1 l1b build` →
`fiscal-calendar` → `identity-audit`를 이 편집 후 실제 DB로 재실행 안 했다
(마지막 재실행은 Codex 수정 직후, connection.py 편집 전).

### 다음 세션에서 먼저 할 것

```bash
cd /Users/planee/Automation/mystock/new
uv run ruff check mystock tests
# DB 삭제는 신중히 — 재빌드 80초 걸리지만 사용자 승인 없이 rm 하지 말 것
uv run mystock-l1 l1b build          # 필요시. 기존 layer1b.db로 충분할 수 있음
uv run mystock-l1 l1b fiscal-calendar
uv run mystock-l1 l1b identity-audit
```

### 기대값 (이게 안 나오면 connection.py 편집이 뭔가 깨뜨린 것)

```
달력 확정: 10,970 / 11,087
  annual_report   : 8,070
  carried_forward : 2,900
  차단            : 117

원장 (l1b_identity_quarantine): 138건
  차단(blocks_calculation=1): 117
  경고(blocks_calculation=0): 21
  사유: CELL_INCONSISTENT 62, NO_FISCAL_EVIDENCE 52, ACC_MT_MISMATCH 22,
        API_YEAR_MISMATCH 1, FISCAL_CHANGE 1

period_months > 12 인 셀: 0건
코스나인(00442455) 2024 달력 행: 0건 (API_YEAR_MISMATCH로 차단됨)
코스나인 2025·2026 달력 행: 0건 (미확정 2024를 건너뛰지 않고 NO_FISCAL_EVIDENCE로 차단)
```

위 수치가 재현되면 **커밋하라.** 커밋 메시지 초안은 아래 "다음 액션"에 있다.

## A단계에서 발견하고 고친 결함들 (참고용, 재작업 불필요)

리뷰 루프가 실제로 잡아낸 것들. 같은 종류 실수를 반복하지 않기 위해 남긴다.

1. **`period_months` 팽창** — 직전 "채택된 달력 행"과의 거리를 쓰면 중간에 빠진
   연도가 있을 때 갭이 회계기간에 흡수됨(24개월, 33개월 같은 값이 나옴). 수정:
   "12가 기본, 직전 회계연도(연속)가 확정+결산월 다를 때만 실제 거리".
2. **`API_YEAR_MISMATCH` 셀이 달력에 채택됨** — 셀 검증이 `reprt_code`만 보고
   `suffix_year != bsns_year`는 안 걸렀음. 코스나인 2024 사례. 수정: 이 불일치가
   있으면 채택 거부.
3. **차단 사유 라벨링이 틀림** — 우선순위 로직이 진짜 사유(`CELL_INCONSISTENT`)를
   `ACC_MT_MISMATCH`로 덮어써서, `unblock_criterion`이 거짓 문장이 됨(acc_mt
   고쳐도 안 풀리는데 "acc_mt 갱신 시 해제"라고 적힘). 수정 후 `CELL_INCONSISTENT`가
   정확히 62건 — 계획서 §2.6의 사전 예측과 일치.
4. **원장이 차단과 경고를 안 구분** — `blocks_calculation` 컬럼 추가로 해결.
5. **`unblock_criterion`이 실행 불가능한 자연어** — 구조화된
   `unblock_condition_json` 추가.

0단계에서 잡은 것 (더 오래된 참고):

- 반기보고서 48조합 테스트가 사실과 다른 입력(offset 0)으로 vacuous pass.
- `resolve_identity`가 사업·반기의 suffix 월을 검증 안 해서, 틀린 `acc_mt`를
  넣으면 분기 1Q/3Q가 조용히 뒤집힘 (만호제강 사례). → `PERIOD_MONTH_CONFLICT` 추가.

## 사용자가 직접 지적해서 뒤집힌 설계 2건 (중요)

이 두 건은 사용자가 "이거 이상한데?"라고 지적해서 재검증했고, **지적이 맞았다.**

1. **"시가총액에 우선주도 합쳐야 하지 않나?"**
   → `l1b_krx_price_daily`가 우선주 113종목을 통째로 버려서 회사 총시총을 만들 수
   없었음. `l1b_krx_market_cap_daily` 파생 테이블 신설로 해결 (계획서 §10.3).
   이건 아직 미구현 — A2단계 작업.

2. **"결산월이 layer1 기업정보에 있지 않나? 이름 파싱은 하드코딩 냄새난다"**
   → 맞는 지적. 초기 설계(B안, 사업보고서 이름 파싱만 신뢰)를 폐기하고 A/B/C/D
   4안을 34,346건 전수 대조해 D안(회계연도별 달력 + 검증된 이월)으로 재설계했다.
   이게 지금 A단계의 핵심 내용이다 (계획서 §2 전체).

**교훈**: 사용자의 "이상한데?" 질문은 진지하게 받아 실측으로 재검증할 것. 이번에도
두 번 다 옳았다.

## 다음 액션 (순서대로)

1. `ruff check` 재실행, DB 재빌드해서 기대값 재현 확인
2. 재현되면 A단계 커밋:
   ```
   feat(l1b): 결산월 달력과 정체성 감사 (L2a A단계)

   [본문: 계획서 §2 요약, 4안 비교표, 실측 수치, 리뷰에서 잡은 결함 5건 요약]

   Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>
   ```
3. 사용자에게 A단계 완료 보고, A2단계 진행 여부 확인
4. **A2단계 착수 시**: 계획서 §13 A2단계 목록 참조.
   - `filing.py`가 `domain.periodic_report_identity` + 달력 사용하도록 배선 교체
     (기존 `client.classify_periodic_report`의 03/09 고정 규칙 제거)
   - `accounts.py` 최신성 게이트 — `MAX(fetch_id)`만으로 current fact 결정 금지
   - `net_income_parent` 컬럼 파생 (계획서 §1.5, CFS 86.6% 커버리지)
   - `l1b_krx_market_cap_daily` 파생 + §1.6.1 종목코드 연결 계약 검증
   - 기존 계약 정리: `has_later_correction` 제거, `stale_financials()` 대체 등
     (계획서 §13 A2단계 표 참조)
   - **중단 조건**: 최신 correction payload와 원문 숫자 연결 불가 새 패턴,
     CFS/OFS가 보고서 단위로 안 뽑히는 사례, statement별 접수번호 다른 사례 발견 시
     추정하지 말고 즉시 중단·보고

## 하지 말아야 할 것 (반복 방지)

- Codex/Grok의 자체 보고를 그대로 믿고 다음 단계로 넘어가지 말 것 — 매번 직접 검증
- 사용자 승인 없이 `data/db/*.db` 삭제하지 말 것 (재빌드 가능해도 물어볼 것)
- `layer1b.sql`에 마이그레이션(`ALTER TABLE`) 넣지 말 것 — 재빌드가 계약임
- `src/mystock/`은 폐기된 구버전, 절대 참조하지 말 것 — `new/mystock/`만 현행
- 계획서 §0.6 "오답보다 차단이 낫다"를 어기는 fallback/추정 넣지 말 것
