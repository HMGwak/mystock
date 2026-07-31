# L2b Layer (Secondary / Non-L1b Derived Indicators)

## 1. 개요 및 역할

L2b 레이어는 **L1b 팩트만으로는 계산할 수 없는 지표**를 위해 예약된 계산 레이어입니다.

주요 미래 입력 소스:
- **L3 외부 데이터** (`data/l3_external/`)와 L1b/L2a 계산 결과의 결합
- **L2a 출력 결과의 2차 파생** (횡단면 순위/백분위수 cross-sectional ranks, 시계열 파생 time-series derivations 등)

현재 CLI의 `--layer l2b` (및 `--layer all`) 선택 옵션으로 이미 실행 가능하며, `l2_compute_run.selection_policy` JSON에 선택 정책으로 저장됩니다. (v1 시점에는 실행 시 0개 지표 발행)

## 2. 모듈 계약 (Module Contract)

L2b 모듈 구현 시 L2a와 동일한 작성 규칙 및 계약을 따릅니다:

- **1개 파일 = 1개 지표**: 단일 파일에 1개 지표만 정의
- **구성 요소**:
  - `DEFINITION`: 지표 정의 객체 (`IndicatorDefinition`)
  - `compute(context)`: 순수 계산 함수
- **상태 처리**: 데이터 결측 시 임의의 0 채움 금지 (`ok`, `missing`, `not_applicable`, `invalid_input`)

## 3. 신규 L2b 지표 추가 절차

1. `src/mystock/compute/l2b/formula/` 디렉터리 구조를 L2a 스타일로 생성
2. 해당 지표 모듈 파일 작성 (`DEFINITION` + pure `compute(context)`)
3. `src/mystock/compute/catalog.py`에 정적 import(static import)를 추가하여 카탈로그 등록
