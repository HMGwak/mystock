# 작업 지시 — L2a 0단계: `domain/` 순수 패키지

## 대상 디렉터리를 반드시 확인하라

**구현 대상은 `new/mystock/` 이다. `src/mystock/`은 폐기된 구버전이다.**

이 저장소는 현재 **재작성 이관 중**이다. 루트의 `src/mystock/`은 옛 구현이고,
`new/mystock/`이 처음부터 다시 쓰고 있는 현행 구현이다. 두 트리는 설계가 다르며
`src/`의 코드·패턴·명명을 참고해 `new/`에 옮겨오면 안 된다. `src/`를 읽지 마라.
읽으면 이 작업에 무관한 옛 추상화(pydantic 모델, canonical_metrics, screening 등)에
끌려간다.

- 편집 대상: `new/mystock/`, `new/tests/`
- 읽기 참고: `AGENTS.md`, `.notes/plans/l2a-corrected-indicators-implementation-plan.md`
- 절대 건드리지 말 것: `src/`, `docs/`, `data/`, `new/mystock/db/ingestion/` 의 수집 로직

테스트 실행:

```bash
cd /Users/planee/Automation/mystock/new
uv run pytest
uv run ruff check mystock tests
```

## 상위 계약 (AGENTS.md, 위반 불가)

파이프라인은 데이터도 코드도 **단방향**이다.

```
DART/KRX API -> L1a -> L1b -> L2a
```

- 하위 레이어가 상위 레이어를 import하면 설계 오류다.
- 공유 순수 로직은 **가장 낮은 소비자 이하**에 둔다.
- "레이어중립"은 SQLite·파일·네트워크·환경변수·시계 접근이 **전혀 없음**을 뜻한다.

## 이번 작업 범위 (0단계만)

`new/mystock/domain/` 순수 패키지를 신설하고, 보고서 정체성 판정을 그 안에 구현한다.
**L1b/L2a 배선과 DB 스키마 변경은 이번 범위가 아니다.** 순수 모듈과 그 테스트까지다.

### 1. `new/mystock/domain/__init__.py`

### 2. `new/mystock/domain/period.py`

기존 `new/mystock/db/derive/period.py`를 **그대로 이동**한다 (로직 변경 금지).
`period_end`, `period_months`, `period_start`의 동작과 예외 메시지를 바꾸지 마라.

`new/mystock/db/derive/period.py`는 삭제하고, 이를 import하던 곳
(`new/mystock/db/derive/accounts.py`)을 `mystock.domain.period`로 바꾼다.
기존 테스트 `new/tests/test_l1b_period.py`의 import도 함께 갱신한다.

### 3. `new/mystock/domain/amounts.py`

엄격한 Decimal 파서. 계약:

```python
def parse_amount(value: int | str | Decimal) -> Decimal: ...
```

**거부해야 하는 입력** (각각 명확한 예외 메시지):
`None`, 빈 문자열, 공백만, `bool`, **`float`**, `NaN`, `Infinity`,
`date`/`datetime`, 쉼표 제거 후에도 숫자가 아닌 문자열.

**허용**: `int`, `Decimal`, 숫자 문자열. 쉼표는 제거한다.
괄호 음수 표기 `(1,234)` → `-1234` 도 허용한다 (기존 `accounts.py:_amount`와 동일 규칙).

`bool`은 `int`의 서브클래스이므로 `isinstance(v, int)` 만으로는 걸러지지 않는다.
`float`는 정밀도 때문에 금지이며, `Decimal(str(float))` 같은 우회 변환도 하지 마라 —
그냥 거부한다.

### 4. `new/mystock/domain/periodic_report_identity.py`

**핵심 모듈.** 현재 `new/mystock/db/ingestion/dart/client.py`의
`classify_periodic_report()`는 분기보고서의 월을 `03 → 11013`, `09 → 11014`로
**고정**하고 있다. 이는 비12월 결산사에서 틀린다. 이를 대체할 순수 함수를 만든다.

계약:

```python
@dataclass(frozen=True)
class ReportIdentity:
    bsns_year: str        # YYYY
    reprt_code: str       # 11011 | 11012 | 11013 | 11014
    report_kind: str      # 사업보고서 | 반기보고서 | 분기보고서
    suffix_year: str
    suffix_month: str

@dataclass(frozen=True)
class IdentityConflict:
    reason_code: str
    detail: str

def normalize_report_name(report_nm: str) -> tuple[str, bool]: ...
    # 정정 접두어를 반복 제거하고 (canonical, had_prefix) 반환.
    # 기존 client.normalize_report_name과 동일 동작 — 이동해 와도 된다.

def correction_kind(report_nm: str) -> str | None: ...
    # 기재정정 | 첨부정정 | 첨부추가 | 정정명령부과 | None

def resolve_identity(
    *,
    report_nm: str,
    fiscal_month: int,
) -> ReportIdentity | IdentityConflict: ...
```

`resolve_identity` 판정 규칙:

```
사업보고서 → 11011
반기보고서 → 11012
분기보고서이고 suffix_month == (fiscal_month + 3 - 1) % 12 + 1 → 11013
분기보고서이고 suffix_month == (fiscal_month + 9 - 1) % 12 + 1 → 11014
그 외 → IdentityConflict
```

`fiscal_month` 오프셋 계산은 `domain/period.py`의 `_OFFSETS`와 **같은 산술**을
써야 한다 (`period_end`와 결과가 어긋나면 안 된다). 중복 구현하지 말고 공유하라.

`reason_code` 값 (문자열 상수로 선언):

```
UNMAPPED_SUFFIX      -- 정기보고서 suffix 패턴 미매칭 (정기보고서가 아님)
QUARTER_MONTH_CONFLICT -- 분기보고서인데 결산월+3/+9 어느 쪽도 아님
INVALID_FISCAL_MONTH -- fiscal_month가 1..12 정수가 아님
```

**절대 금지**: 가까운 분기로 보정, 실패 시 `None` 반환으로 조용히 넘어가기,
`11013`을 기본값으로 쓰기. 증명되지 않으면 `IdentityConflict`를 반환한다.

### 5. 순수성 계약 테스트 `new/tests/test_domain_purity_contract.py`

`new/mystock/domain/` 의 모든 `.py`에 대해 AST로 검사하고, 위반 시 실패:

1. **금지 import**: `sqlite3`, `pathlib`, `httpx`, `requests`, `urllib`, `os`,
   `time`, `importlib`, 그리고 `mystock.db` / `mystock.l2a` 로 시작하는 모든 것
2. **금지 호출**: `open(`, `.connect(`, `datetime.now`, `date.today`, `time.time`
3. **import 방향**: `mystock.domain`이 `mystock.db`나 `mystock.l2a`를 import하지 않음

`datetime` 모듈 자체는 `date` 타입 사용을 위해 허용하되, `now`/`today` 호출만 막는다.

### 6. 단위 테스트 `new/tests/test_domain_report_identity.py`

반드시 포함할 케이스:

- **12개 결산월 × 사업/반기/1분기/3분기 전수** (48조합)이 올바른 `reprt_code`를 낸다
- 실제 데이터에서 검증된 예 (이 회사들은 `acc_mt`가 12로 잘못 기록돼 있다):
  - 만호제강 `00120872` — 실제 결산월 6, `사업보고서 (2025.06)` → `11011`
  - 메이슨캐피탈 `00136101` — 실제 결산월 3, `사업보고서 (2026.03)` → `11011`
  - 결산월 6인 회사의 `분기보고서 (2025.09)` → `11013` (6+3=9)
  - 결산월 6인 회사의 `분기보고서 (2026.03)` → `11014` (6+9=15→3)
  - 결산월 12인 회사의 `분기보고서 (2025.09)` → `11014`
- 결산월 12인데 `분기보고서 (2025.05)` → `QUARTER_MONTH_CONFLICT`
- `[기재정정] 사업보고서 (2024.12)` → 정정 접두어가 제거되고 `11011`,
  `correction_kind`는 `기재정정`
- 정정의 정정 (접두어 2중) 도 canonical이 같다
- 정기보고서가 아닌 공시명 → `UNMAPPED_SUFFIX`
- `fiscal_month=0`, `13`, `True`, `"12"` → `INVALID_FISCAL_MONTH`

`amounts.py` 테스트도 `new/tests/test_domain_amounts.py`에 별도로 작성한다.
`float` 입력이 거부되는지, `bool`이 거부되는지 반드시 포함하라.

## 완료 조건

- `cd new && uv run pytest` 전부 통과
- `cd new && uv run ruff check mystock tests` 통과
- `mystock.domain`에서 `mystock.db`로의 import가 0건
- 기존 테스트(`test_l1b_period.py`, `test_l1b_accounts_integration.py` 등)가 계속 통과
- `src/` 아래 파일을 하나도 수정하지 않음

## 하지 말 것

- `client.classify_periodic_report()`를 **아직 삭제하지 마라.** 0단계에서는 새 모듈만
  만든다. `filing.py` 배선 교체는 A2단계 작업이다.
- DB 스키마(`layer1b.sql`) 변경
- 커밋. 변경만 남기고 끝내라. 커밋은 오케스트레이터가 한다.
- `src/` 탐색

## 마지막에 보고할 것

1. 만든 파일 목록
2. `pytest` / `ruff` 실행 결과 (요약 말고 실제 통과/실패 수)
3. 판단이 갈렸던 지점과 그 근거
4. 지시가 실제 코드와 어긋났던 부분 (있으면)
