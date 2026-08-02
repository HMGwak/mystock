# 작업 지시 — L2a 0단계 수정 (리뷰 반영)

## 대상 디렉터리

**`new/mystock/` 이 현행 구현이다. `src/mystock/`은 폐기된 구버전이다.**
이 저장소는 재작성 이관 중이며 두 트리는 설계가 다르다. **`src/`를 읽지 마라** —
읽으면 이 작업과 무관한 옛 추상화에 끌려간다.

이전 작업은 잘 되었다. `pytest 231 passed`, `ruff clean`을 직접 확인했다.
아래는 코드리뷰와 실제 DB 대조에서 나온 수정 사항이다.

```bash
cd /Users/planee/Automation/mystock/new
uv run pytest
uv run ruff check mystock tests
```

---

## 1. [심각] 반기보고서 테스트가 사실과 다른 입력으로 공허하게 통과한다

`new/tests/test_domain_report_identity.py:20` 의 48조합 테스트가 반기보고서
기대 suffix를 `결산월 + 0개월`로 만든다. 실제 DART 데이터는 `결산월 + 6개월`이다.

실측 (`layer1a.db`, 전체 정기공시를 `acc_mt` 기준 오프셋으로 집계):

| 보고서 | +0 | +3 | +6 | +9 |
|---|---:|---:|---:|---:|
| 사업보고서 (14,538) | **99.1%** | 0.2% | 0.6% | 0.2% |
| 반기보고서 (8,833) | 0.1% | 0.8% | **98.3%** | 0.8% |
| 분기보고서 (19,964) | 0.1% | **57.1%** | 0.1% | **42.8%** |

12월 결산사의 반기보고서는 `(YYYY.06)`이지 `(YYYY.12)`가 아니다.
이 테스트는 `반기보고서 (2025.12)` + `fiscal_month=12`를 넣고 통과하는데,
구현이 반기의 월을 **아예 검사하지 않기 때문**이다.

**수정**: 반기 행의 `suffix_offset`을 `6`으로 고친다.

---

## 2. [심각] `resolve_identity`가 사업·반기의 suffix 월을 검증하지 않는다

`periodic_report_identity.py:86-89` 는 kind만 보고 `11011`/`11012`를 반환한다.
그 결과 계획서 §3.2의 `ACC_MT_MISMATCH` 계열 이상을 **이 함수가 원리적으로
탐지할 수 없다.** 실제 데이터에 다음이 존재한다:

- 사업보고서인데 결산월+6 인 공시 **91건**, +3 25건, +9 22건
- 반기보고서인데 결산월+0 인 공시 8건, +3 73건, +9 70건

**수정**: kind로 `reprt_code`를 정한 뒤, **모든 종류에 대해** 다음을 강제한다.

```python
period_end(suffix_year, reprt_code, fiscal_month).month == int(suffix_month)
```

불일치면 새 reason_code `PERIOD_MONTH_CONFLICT`를 반환한다.
분기보고서는 지금처럼 `11013`/`11014` 두 후보를 시도하고, 둘 다 실패하면
기존 `QUARTER_MONTH_CONFLICT`를 유지한다 (더 구체적인 진단이므로).

### 2b. 이 함수의 계약을 docstring에 명시하라

전 종류 월 검증을 넣어도 **분기보고서의 1Q/3Q 역전은 막지 못한다.** 실증:

만호제강(`00120872`)은 `dart_company.acc_mt=12`로 기록돼 있으나 실제 결산월은 6이다.

| 입력 | `fiscal_month=6` (참) | `fiscal_month=12` (틀린 acc_mt) | DART 실제 |
|---|---|---|---|
| `분기보고서 (2025.09)` | 11013 | **11014** | **11013** |
| `분기보고서 (2026.03)` | 11014 | **11013** | **11014** |

틀린 결산월을 넣으면 `+9 mod 12`가 우연히 맞아떨어져 **conflict 없이 조용히
답이 뒤집힌다.** 이건 이 함수의 grain에서 고칠 수 없다 — 올바른 결산월이 전제다.

따라서 docstring에 다음을 명시하라:

> `fiscal_month`는 **증명된** 결산월이어야 한다. `dart_company.acc_mt`를 그대로
> 넣으면 안 된다 — acc_mt가 틀린 회사가 존재하며(만호제강 등), 그 경우 분기보고서의
> 1분기·3분기가 conflict 없이 뒤바뀐다. 증명된 결산월은 A단계에서 해당 회사의
> 사업보고서 suffix로부터 유도한다.

**회귀 테스트를 추가하라**: 만호제강의 실제 공시명 `사업보고서 (2025.06)`에
`fiscal_month=12`를 넣으면 `PERIOD_MONTH_CONFLICT`가 나와야 한다. 이것이 틀린
acc_mt가 A단계에서 걸러지는 첫 관문이다.

---

## 3. [중간] suffix 월 범위와 정규식 종료 앵커

`periodic_report_identity.py:16` 의 `_PERIODIC_REPORT_RE`는 종료 앵커가 없고
월 범위를 검사하지 않는다. 현재 동작 (실행해 확인함):

```text
사업보고서(2024.13)       → 11011  month=13
사업보고서(2024.00)       → 11011  month=00
반기보고서(2025.99)       → 11012  month=99
사업보고서(2024.12)extra  → 11011
```

실제 DART 데이터에 해당 사례는 **0건**이라 지금 버그는 아니지만, "증명"을
표방하는 파서의 구멍이다. 2번의 월 검증을 넣으면 13/00/99는 자동으로 걸리지만,
후행 문자는 여전히 통과한다.

**수정**: `re.fullmatch`로 바꾸고 월 범위 `01..12`를 검사한다.
범위 위반은 `UNMAPPED_SUFFIX`로 충분하다 (정기보고서 이름 형식이 아니므로).

---

## 4. [중간] 순수성 테스트가 서브모듈 import를 놓친다

`test_domain_purity_contract.py:19` 의 `_is_forbidden_module`은 완전일치라
다음이 통과한다:

```text
import urllib.parse   → 탐지 안 됨
import os.path        → 탐지 안 됨
from ..db import x    → 탐지 안 됨 (상대 import)
```

**수정**:
- 최상위 패키지로 판정: `module.split(".", 1)[0] in FORBIDDEN_MODULES`
- `ast.ImportFrom`의 `node.level > 0`(상대 import)도 위반으로 잡는다
- **음성 테스트를 추가하라.** 위반 코드 문자열을 `ast.parse`해서 검사 함수에
  넣었을 때 실제로 위반이 검출되는지 확인한다. 지금은 "domain이 깨끗해서 통과"할
  뿐, 이 테스트가 무언가를 잡을 수 있는지 한 번도 증명하지 않았다.

---

## 5. [낮음] `parse_amount`가 DART 원문보다 관대하다

```text
parse_amount("1e3")   → Decimal('1E+3')
parse_amount("1_234") → Decimal('1234')     # 파이썬 underscore 문법이 데이터로 샘
parse_amount("+123")  → Decimal('123')
```

DART 금액 원문은 정수, 쉼표, 괄호 음수뿐이다.

**수정**: 쉼표 제거·괄호 처리 후 `^[+-]?\d+(\.\d+)?$` 로 좁힌다.
거부 케이스를 테스트에 추가한다.

---

## 완료 조건

- `uv run pytest` 전부 통과, `uv run ruff check mystock tests` 통과
- 만호제강 회귀 테스트(2b)가 존재하고 통과
- 순수성 음성 테스트(4)가 존재하고 통과
- `src/` 무수정, 커밋하지 말 것 (오케스트레이터가 한다)

## 하지 말 것

- `client.classify_periodic_report()` 삭제 (A2단계 작업)
- DB 스키마 변경, `filing.py` 배선 교체
- 계획서 문서 수정 (내가 한다)

## 보고할 것

1. 각 항목 처리 결과
2. `pytest`/`ruff` 실제 수치
3. 동의하지 않는 지시가 있으면 그 이유. 지시가 틀렸다고 판단되면 따르지 말고 반박하라.
