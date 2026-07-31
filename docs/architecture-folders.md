# 목표 폴더 구조

상태: **초안 (합의용)**. 코드 이동 전 이 문서를 기준으로 확정한다.

---

## 최상위

```text
mystock/
├── src/                 # 운영·애플리케이션 코드만
├── data/                # DB 파일, 원본 raw, export (코드 없음)
├── docs/                # 설계·조사 문서 (이 폴더)
├── tests/
├── main.py
├── pyproject.toml
└── …
```

| 경로 | 책임 |
| --- | --- |
| `src/` | 파싱, 적재, 계산, 스크리닝, CLI |
| `data/` | `mystock.db`, `mapping.db`(또는 이후 JSON), `l1_raw/`, exports |
| `docs/` | 구조·정책·조사 기록 |

### `data/` (현행 유지)

```text
data/
├── l1_raw/dart|market/…
├── db/mystock.db          # 정본 SQLite
├── db/mapping.db          # (후속: JSON으로 이전 검토)
├── l2_derived/exports/
└── l3_external/           # 예약
```

---

## `src/mystock/` 1차 계층

```text
src/mystock/
├── config.py
├── domain/                 # 공통 타입 (I/O 없음)
├── db/                     # 파싱·적재·SQLite (현 ingestion + storage)
│   ├── ingestion/
│   │   ├── dart/
│   │   ├── krx/
│   │   └── …               # FDR 제거 후 market.py 없음 목표
│   ├── storage/            # database, migrations(스키마), merge_*
│   └── …                   # registry 위치는 JSON 이전 시 재배치
├── compute/                # L2 계산
│   ├── …                   # accounts/models/terms/catalog — 이름·역할은 후속
│   ├── service.py          # layer facade
│   ├── l2a/
│   │   ├── service.py      # L1b → formula 전달
│   │   └── formula/        # 순수 계산식 (아래 2단 계층)
│   └── l2b/
│       ├── service.py      # stub
│       └── formula/        # 2차 파생 (v1 비움)
├── screening/
└── presentation/           # CLI
```

### 단방향 의존

```text
domain ← db ← compute ← screening ← presentation
```

- **db**: 외부 → `data/l1_raw` + `data/db` (L1a/L1b)  
- **compute**: L1b만 읽어 L2 발행 (L2a = L1b 1차 전부)  
- **screening**: L2 결과 소비  
- **presentation**: 인자 파싱·출력만  

---

## L2 의미 (폴더와 태그)

| 태그/폴더 | 의미 |
| --- | --- |
| **L2a** | L1b 팩트에서 바로 나오는 1차 지표 (재무 + L1b 시세) |
| **L2b** | 2차 파생·비-L1b (v1 비어 있음) |

subject(corporation vs security)는 레이어와 **직교**한다.  
`price_to_*` 도 L2a이며 security subject 로 발행.

상세 formula 트리: [compute-l2a-formulas.md](./compute-l2a-formulas.md).

---

## 현재 → 목표 매핑 (요약)

| 현재 | 목표 |
| --- | --- |
| `ingestion/` | `db/ingestion/` |
| `storage/` | `db/storage/` (migrations **유지**) |
| `indicators/` | `compute/` |
| `indicators/l2a/*.py` | `compute/l2a/formula/{statements,price}/…` |
| `indicators/l2b/` | `compute/l2b/` |
| `indicators/service.py` | `compute/service.py` + `compute/l2a/service.py` |
| `ingestion/market.py` (FDR) | 제거 목표 — [findings-fdr-krx-db.md](./findings-fdr-krx-db.md) 체크리스트 후 |

---

## 후속으로 미룬 것

- `accounts` / `models` / `terms` / `catalog` 이름 개선  
- registry → JSON ([registry-json-direction.md](./registry-json-direction.md))  
- FDR 완전 제거 구현  
- `merge_dart` 폐기 여부  
