# Layer 1 재설계 인수인계서

작성 시각: 2026-08-01 16:15 KST, 2023 백필 완료 및 filings/reconcile 추가 반영해 20:30경 갱신. `dart filings-update` 추가 및 reconcile 3,219건 전수 원인 분류 반영해 같은 날 밤 재갱신(아래 "L1a 마무리 상태" 절 참고). 이후 진행 상황은 `uv run mystock-l1 status`로 최신화해서 볼 것.

**참고**: 이 문서 작성 이후 다른 세션/에이전트가 커밋 `d9b5fb1`(Add DART filing collection and reconciliation)로 `list.json` 수집·조정 기능을 추가했다. 아래 내용은 그것까지 반영한 최신 상태다 — 세션이 이어지면 `git log --oneline -5`로 그 이후 새 커밋이 더 있는지 먼저 확인할 것(같은 워크트리에서 다른 작업이 동시에 진행될 수 있음).

## L1a 마무리 상태 (2026-08-01 밤 기준)

**결론: L1a는 "완료"가 아니라 "핵심은 끝났고 알려진 잔여 항목이 명확히 좁혀진 상태"다.** KRX와 2023~2026년 DART 재무제표/공시목록은 실사용 가능한 수준으로 검증됐지만, 아래 항목들이 남아있어 "완전히 끝났다"고 하기는 이르다:

- **여전히 미해결**: 2016~2022년 DART 재무제표 백필 방식 결정·실행(사용자가 "나중에 생각하자"며 명시적으로 보류함), L1b 설계 전체, 루트 `src/mystock/` 구 패키지 처리, KRX 원본 아카이브 삭제(권한 프롬프트에서 거부되어 미완료 — 사용자가 원하면 다시 시도해야 함).
- **이번 세션에 새로 완료**: `list.json` 워터마크 기반 자동 증분 갱신(`dart filings-update`), reconcile 3,219건(및 2023·2024년분 포함) 전수 원인 분류, DART 정정공시 재수집 공백 발견·조치(233개 조합 재수집 완료, 판별 로직은 L1b로 이관 — 2026-08-01 밤 L1b 설계 시 확정, `PLAN-L1B.md` 참고).

### 정정공시 재수집 공백 — 조치 완료, 단 근본 원인은 L1a 범위 밖으로 확인됨 (2026-08-01 밤)

이전 `stale_financials(conn, year)` 기반의 `mystock-l1 dart refetch-stale --year Y [--max-calls N]`는 2023/2024/2025년 전체(67+65+101=233 조합)를 정정 유형 구분 없이(첨부정정 포함 전부) 재수집했다. A2에서 이 정책은 폐기됐고, `financial_freshness_audit`의 payload 증명 실패만 재수집 대상이다.

**중요한 발견 (Z.ai 리뷰가 지적한 우려가 실제로 맞았음)**: 재수집 후에도 stale 개수가 **정확히 그대로**(2023:67, 2024:65, 2025:101 — 1건도 안 줄어듦)였다. 원인을 실제 데이터로 확인한 결과, `fnlttSinglAcntAll.json` API는 `(corp_code, bsns_year, reprt_code, fs_div)` 파라미터만으로는 정정 이후에도 예전과 동일한 `rcept_no`를 계속 응답한다 — 이 API 자체가 "이 데이터가 어느 정정본 기준인지"를 신뢰성 있게 노출하지 않는 것으로 보인다(예: corp=00102618의 `[첨부정정]`은 애초에 재무제표 내용과 무관해서 값이 그대로인 게 정상이고, corp=00105101의 `[기재정정]`은 진짜 내용 정정인데도 재조회 시 CFS 응답이 예전과 동일해 `load_financials`의 raw_file 중복 판정(같은 내용은 새 fetch 행을 안 남기는 설계)에 걸려 확인이 아예 안 됨).

**결론**: "이 조합이 최신 정정본을 반영했는가"는 `rcept_no` 비교만으로는 L1a 단계에서 확정할 수 없다. 사용자 판단: 이 판별/확정 로직은 **L1a가 아니라 L1b에서 다룰 문제**다(처음엔 L2b로 적어뒀으나, L1b 설계 시 "L2는 계산만" 원칙에 따라 L1b 담당으로 확정). L1a의 역할은 "가능한 데이터를 누락 없이 긁어모으는 것"까지로 한정한다.

**그래도 실질적 성과는 있음**: 재수집으로 173건(52+44+77)의 조합에서 이전에 못 받았던 쪽(주로 최초 백필 때 CFS만 시도하고 멈춰서 못 받은 OFS 쪽 데이터)을 새로 확보함 — append-only 정책대로 새 `fetch`/`dart_financial_row` 행으로 쌓임, 기존 행은 그대로 보존.

**L1b에 넘길 것**: 어떤 `rcept_no`가 "현재 유효한 최신 정정본"인지 판정하려면 `rcept_no` 필드 비교가 아니라 다른 방법(예: 첨부/정정 원문 다운로드해 실제 값 비교, 또는 DART 쪽에 별도 확인 방법이 있는지 조사)이 필요함 — 이번 세션에서는 그 방법을 찾지 못했고 시도하지 않았음.

**정정공시 유형(`report_nm`의 `[...]` 접두사, `client.py`의 `AMENDMENT_PREFIXES`)**: 4종류가 있다. A2 이전 로직은 이들을 구분 없이 재수집 근거로 취급했지만, 현재 L1b 최신성은 이 접두사가 아니라 선택된 재무 API payload의 receipt로만 판정한다:
- `기재정정` — 신고서 **내용** 자체를 고친 것. 재무제표 값이 실제로 바뀔 수 있는 유일한 유형(단, 실측 결과 API가 값이 바뀌어도 `rcept_no`를 갱신 안 해서 L1a에서는 감지 불가 — 위 참고).
- `첨부정정` — **첨부서류**만 고친 것(예: 감사보고서 재첨부, 표지 수정 등). 실측 사례(corp=00102618)에서 재무제표 내용은 그대로였음 — 재무제표 재수집 대상으로 보기엔 과잉(오탐) 소지가 큼.
- `첨부추가` — 첨부서류를 추가로 낸 것. 첨부정정과 마찬가지로 재무제표 내용 자체와 무관할 가능성이 높음(실측 미확인).
- `정정명령부과` — 감독기관(금감원)이 정정을 명령했다는 공시. 실제 정정 내용은 뒤이은 별도 정정 신고서에 담기는 경우가 많아 보임(실측 미확인) — 이 자체는 정정 내용이 아니라 "정정하라는 명령이 내려왔다"는 알림성 공시일 수 있음.

### (참고, 위 조치 이전의 최초 발견) 정정공시 재무제표 재수집 공백

`dart backfill`의 스킵 로직(`has_report`)은 "그 (corp_code, bsns_year, reprt_code) 조합에 행이 하나라도 있으면 스킵"이다. 그런데 원본 신고서 재무제표를 이미 받아둔 뒤 나중에 **정정공시**가 나면, 그 조합은 이미 "행이 있다"고 판정되어 정정된 최신 재무제표를 **영원히 재수집하지 않는다**. 실측 결과:

| 연도 | 정정공시 건수 | 그중 예전(정정 전) 데이터가 이미 있어 영구 스킵되는 조합 |
|---|---|---|
| 2023 | 1,485 | 1,144 |
| 2024 | 1,647 | 1,412 |
| 2025 | 1,324 | 1,000 |

즉 L1a의 "무손실" 목표와 어긋나는 구조적 공백이다 — 지금 갖고 있는 재무제표 값 중 최소 연 1,000건 이상이 정정 전 구버전일 가능성이 있다. **사용자 지시로 재무제표 백필 작업은 지금 보류 중이라 코드 수정은 하지 않았고, 사실만 기록해뒀다.** 재개 시 `backfill_year`(`mystock/db/ingestion/dart/backfill.py`)의 스킵 판정을 "행이 있다"가 아니라 "그 조합의 최신 filing rcept_no로 받은 적 있다"로 바꿔야 한다.

### reconcile 3,219건(및 다른 연도) 전수 분류 완료 — 실제 결손 없음

2023/2024/2025년 전체(표본 아님)를 확인한 결과, "정기공시인데 재무제표 API로 못 받은 것"은 전부 셋 중 하나로 설명됨 — 실제 결손 0건:

| 연도 | 불일치 건수 | 비상장 | 정정으로 대체수신(정상) | 시도했지만 DART가 api_status=013("데이터 없음") 응답 |
|---|---|---|---|---|
| 2023 | 3,718 | 1,815 | 1,183 | 720 |
| 2024 | 3,413 | 1,758 | 1,366 | 289 |
| 2025 | 3,219 | 1,815 | 944 | 460 |

세 번째 범주는 `fetch` 테이블로 역추적해 100% `fnlttSinglAcntAll.json` 호출이 이미 있었고 DART가 데이터 없음으로 응답한 것으로 확인함(파이프라인 미실행 아님, DART 쪽 데이터 자체가 없는 케이스).

### `dart filings-update` — 신규

```
mystock-l1 dart filings-update [--max-calls N]   dart_filing의 MAX(rcept_dt)(포함)~오늘 자동 수집
```

- `krx update`/`dart backfill`과 동일하게 키 소진 시 2차 키로 자동 전환.
- **자동 실행 안전한 이유**: `dart_filing`은 `rcept_no`(전역 고유·불변) PK에 `INSERT ... ON CONFLICT DO NOTHING`만 하는 append-only 구조라, 겹치는 구간을 다시 훑어도 항상 무해한 no-op다. 그래서 사용자와 상의 후 확인 절차 없이 완전 자동으로 구현함.
- **의도적으로 자동화 안 한 것**: 새로 나타난 정정공시가 재무제표 재수집을 유발해야 하는지는 판단하지 않는다(위 "정정공시 재수집 공백" 참고) — 그 판단은 여전히 `dart reconcile`을 사람이 보고 수동으로 `dart backfill`을 실행하는 방식으로 남겨둠(사용자가 "자동은 금지, 안 맞는 값을 보여주고 물어보는 식으로"라고 명시).

## 왜 이 작업을 하는가

기존 `src/mystock/`(레포 루트) 파이프라인은 스키마/마이그레이션이 복잡해져 다루기 힘들어졌다. 그래서 Layer 1(원본 API 응답을 무손실로 저장하는 계층)을 `new/` 폴더에 처음부터 다시 설계했다:

- **L1a**: 벤더가 보낸 값을 그대로(텍스트로, 캐스팅 없이) 저장. 컬럼명은 벤더 필드명을 소문자화한 것. 목표는 "무손실" — 값 하나도 버리거나 바꾸지 않는다.
- **L1b**: L1a에서 파생되는 정규화/타입화 계층. **설계 완료, 구현 전** — `PLAN-L1B.md` 참고.

작업 순서: KRX 먼저 완료 → DART (corpCode → company → financials → list.json 순, 복잡도 오름차순).

DART는 KRX보다 근본적으로 어렵다: KRX는 `(시장,날짜)`가 고정되면 값이 절대 안 바뀌지만, DART 재무제표는 정정공시로 나중에 값이 바뀔 수 있다. 그래서 재무제표는 "같은 파라미터라도 매번 새 `fetch` 행을 추가"하는 정책을 쓴다(덮어쓰지 않음) — 자세한 설계 이유는 `mystock/db/storage/layer1a.sql`의 부분 유니크 인덱스 주석과 `mystock/db/ingestion/dart/backfill.py`의 모듈 docstring 참고.

## 지금까지 완료된 것

### KRX L1a — 완료, 검증됨
- `krx_daily_quote` 테이블에 2016-01-04 ~ 2026-07-31, 6,267,888행 적재 완료. 15개 필드 전수 무손실 확인함(수백만 행 전부 대조, 샘플링 아님).
- 원본 아카이브(`data/l1_raw/market/krx_openapi/`, json.gz 7,732개, 351MB)로 재구축하는 방식은 **폐기**했다 — 이제 라이브 API 호출 → 메모리에서 파싱 → DB 직접 적재 → 그 자리에서 즉시 검증(`verify_day`, 별도 오프라인 검증 스크립트 없음). 원본 파일은 더 이상 안 쓰지만 로컬에 아직 남아있음 — 필요없으면 `rm -rf data/l1_raw/market/krx_openapi`로 사용자가 직접 지우면 됨(내가 직접 지우진 않았음, 영구삭제라 사용자 승인 필요 정책).
- 매일 갱신: `uv run mystock-l1 krx update` — DB에 이미 있는 마지막 날짜(포함, 중간에 끊겨도 안전하게 재시도됨)부터 오늘까지 라이브로 채움.

### DART L1a — 완료, 검증됨
- `dart_corp`(118,578행), `dart_company`(3,981행), `dart_financial_row` 테이블 스키마 확정, 원본 파일 기반 재적재로 필드 전수 무손실 검증함(`scripts/verify_dart_l1a.py`로 재검증 가능).
- `dart_filing`(list.json)도 이제 실 데이터로 채워짐 — 아래 "list.json 수집 — 완료" 참고.

### DART 재무제표 백필 — 2023년까지 완료
목표: "최신부터 채우자"(2025 → 2024 → 2023 → ...), 사용자가 2024년까지 확정, 이후 2023년도 추가 지시.

- **2025년**: 완료 (11011=2677, 11012=2745, 11013=2708, 11014=2726개 기업 — 나머지는 진짜 데이터 없는 케이스).
- **2024년**: 완료 (15,924개 조합 전부 체크 완료).
- **2023년**: **완료** (15,924개 조합 전부 체크 완료, 백그라운드 프로세스 PID 20144는 정상 종료됨).
- 재실행/이어받기 명령(다음 연도로 확장하려면 `--year`만 바꾸면 됨):
  ```
  cd new && uv run mystock-l1 dart backfill --year 2023 --max-calls 40000
  ```

### list.json 수집 — 완료 (커밋 `d9b5fb1`)
이 세션과 별개로 `list.json` 수집기와 정합성 진단 도구가 추가되고 실제로 라이브 수집까지 완료됐다:

- `mystock/db/ingestion/dart/filings.py` — `collect_filings()`: 3개월 창 단위로 `list.json`을 페이지 순회하며 수집. **매 응답을 새 파일로 보존**(`_preserved_raw_path`) — list.json은 나중에 재조회하면 정정공시가 새로 잡힐 수 있는 mutable 응답이라, 재무제표와 같은 이유로 원본을 덮어쓰지 않고 옆에 쌓는다.
- `mystock/db/ingestion/dart/reconcile.py` — `reconcile_year()`: 두 방향 정합성 체크. (a) `dart_financial_row`에 있는 receipt가 `dart_filing`에도 있는지(재무제표 API로 받은 게 공시목록에서도 확인되는지), (b) 정기공시(`report_nm` 기준 사업/반기/분기 판별)인데 재무제표 API로는 못 받은 게 있는지(정정으로 다른 receipt가 대신 잡혔는지까지 구분).
- **실제 라이브 수집 결과**: `dart_filing` 50,098행, `rcept_dt` 2023-01-02 ~ 2026-07-31 커버. `mystock-l1 dart reconcile --year 2025` 실행 결과 재무제표→공시 방향은 **불일치 0건**(우리가 가진 재무제표 receipt는 전부 공시목록에서도 확인됨). 반대 방향(정기공시인데 재무제표 API로 못 받은 것)은 3,219건인데, 대부분 `listed_backfill=no`(비상장, 애초에 백필 대상 아님)이거나 `alternate=<다른 receipt>`(정정으로 나중 receipt를 대신 받은 정상 케이스)라 실제 결손은 아닌 걸로 보임 — 상세 원인 분류까지는 아직 안 했음.
- 새 CLI 명령:
  ```
  mystock-l1 dart filings --from D --to D [--max-calls N] [--regular-only]   list.json 기간 수집
  mystock-l1 dart reconcile --year Y [--strict]                              재무제표/공시 정합성 진단
  ```
- `mystock-l1 dart reload`도 이제 `filings/` 원본 파일까지 재적재 대상에 포함하도록 확장됨.
- 테스트 `new/tests/test_dart_filings_reconcile.py` 추가, 전체 69개 통과 확인함.

### CLI 통합 — 완료
`new/scripts/` 밑에 있던 임시/중복 스크립트들(`update_krx.py`, `cli_update_krx.py`, `backfill_dart_financials.py`, `load_dart_*_from_raw.py` 6개)을 전부 없애고, 원래부터 있던 `mystock-l1` 콘솔 커맨드(`new/mystock/presentation/cli.py`, `pyproject.toml`의 `project.scripts`)로 통합했다. 지금 정식 진입점(2026-08-01 20:30 기준, `d9b5fb1` 반영):

```
mystock-l1 krx update                                    마지막 적재일(포함)~오늘 라이브 갱신, 원본파일 안 씀
mystock-l1 krx replace --from D --to D                   지정 구간 재적재 — 코드는 있지만 기본 비활성화(_KRX_REPLACE_ENABLED=False)
mystock-l1 dart reload                                    원본 파일에서 L1a 재적재 (corp/company/financials/filings, API 호출 없음)
mystock-l1 dart backfill --year Y [--max-calls N]         라이브 재무제표 백필, 2차 키 자동 fallback
mystock-l1 dart filings --from D --to D [--max-calls N]   라이브 list.json 수집
mystock-l1 dart reconcile --year Y [--strict]             재무제표/공시 정합성 진단
mystock-l1 status                                         layer1a.db 현황 요약
```

`new/scripts/`에는 이제 `verify_dart_l1a.py`(DART 전수 무손실 재검증용) 하나만 남아있다. KRX는 별도 검증 스크립트 없음 — `verify_day()`가 매 적재 시점에 인라인으로 검증한다.

## 작업 우선순위 결정 (2026-08-01 밤, 사용자 지시)

- **항목 4(루트 `src/mystock/` 구 패키지 처리)와 항목 5(KRX 원본 아카이브 삭제)는 레이어2 구현 이후로 미룬다.** 지금은 언급도 하지 말고 건드리지 말 것 — 레이어2가 시작되기 전까지는 이 두 항목을 다시 꺼내지 않는다.
- **항목 1(2016~2022년 DART 재무제표 백필)은 사용자가 직접 매일매일 조금씩 채워넣는다.** 에이전트가 나서서 진행하지 않음 — `cd new && uv run mystock-l1 dart backfill --year Y --max-calls 40000` 재실행만 안내하면 됨.
- **다음 작업 순서: 항목 2(DART 정정공시 재무제표 재수집 공백) 마무리 → 항목 3(L1b 설계 착수).** 항목 2는 **완료** — 위 "정정공시 재수집 공백 — 조치 완료" 절 참고. 다음은 항목 3(L1b 설계)으로 넘어갈 차례.

## 남은 일 (미착수/미결정)

1. **2016~2022년을 어떻게 받을지 결정 안 됨** — 두 가지 옵션이 검증만 되고 구현은 안 됨:
   - (a) 지금 방식 그대로 라이브 API로 연도별 백필 계속 (느림, 하루 4만 쿼터 제약, 매년 며칠씩 걸림)
   - (b) DART 대량 다운로드(`opendart.fss.or.kr/cmm/downloadFnlttZip.do`, 인증키 불필요, 쿼터 무관)를 파싱해서 적재 — **실제로 2025년 데이터로 검증까지 했음**: 회사 커버리지 99%는 맞지만, 단순 `stock_code+account_id` 조인으로는 API와 완전히 똑같아지지 않는다(같은 종목코드가 결산기준일 다른 행으로 중복 등장, EPS 등 일부 필드 소수점 정밀도 손실). 이제 `list.json`(`dart_filing`)이 채워졌으니 `corp_code`+`rcept_no` 크로스워크를 만들 재료는 갖춰졌지만, **그 크로스워크/dedup 파이프라인 코드는 아직 안 만들었음**.
2. ~~`list.json` 워터마크 기반 자동 증분 갱신 오케스트레이션 미착수~~ — **완료**. `mystock-l1 dart filings-update`로 `MAX(rcept_dt)` 자동 계산 + 수집까지 구현함. 단, "새 receipt를 감지해 재무제표 재호출까지 트리거"하는 부분은 사용자 지시로 **의도적으로 자동화하지 않음**(위 "정정공시 재무제표 재수집 공백" 절 참고) — 사람이 `dart reconcile`로 보고 수동으로 `dart backfill` 실행하는 방식 유지.
3. ~~reconcile에서 나온 3,219건의 정확한 원인 분류 안 함~~ — **완료**. 2023/2024/2025년 전수 분류 결과 실제 결손 0건(비상장/정정대체/DART api_status=013 세 범주로 100% 설명됨). 위 "reconcile 3,219건 전수 분류 완료" 절 참고.
4. **L1b — 설계 완료(`PLAN-L1B.md`), 구현 미착수.** 결정사항 6개와 실측 근거가 그 문서에 있음. 구현은 1단계(price/corp) → 2단계(period.py) → 3단계(filing) → 4단계(fs_bs/is/cf) 순.
5. **루트 `src/mystock/` 구 패키지 처리 미결정** — 방금 전 세션에서 사용자에게 직접 물어봤고, "지금은 둘 다 놓고, `new/scripts` 안만" 정리하라고 답변받음. 즉 루트 `src/`, `tests/`, `pyproject.toml`(패키지명 `mystock`, 콘솔 커맨드 `mystock`)는 **아직 손대지 않았고, 언제 정리할지/새 `new/`로 승격할지 결정 안 됨**. README.md/AGENTS.md도 여전히 구 `src/mystock/`을 정식 위치로 설명하고 있어서 문서가 실제 상태와 안 맞음.
6. **KRX 원본 아카이브 파일 삭제 미완료** — `data/l1_raw/market/krx_openapi/`(7,732개, 351MB)가 로컬에 아직 남아있음. 이제 안 쓰는 게 확정되어 사용자 승인하에 `rm -rf`를 한 번 시도했으나 **권한 프롬프트에서 거부됨**(2026-08-01) — 재시도하지 않고 보류 중. 다시 진행하려면 사용자가 명시적으로 재요청해야 함.
7. ~~DART 정정공시 재무제표 재수집 공백~~ — **L1a 범위에서는 완료**. `dart refetch-stale`로 2023~2025년 233개 조합 전부 정정 유형 구분 없이 재수집 완료(173건 신규 데이터 확보). 다만 "이게 최신 정정본인지"는 `rcept_no`만으로 L1a에서 확정 불가능하다는 게 확인됨 — 그 판별은 **L1b로 명시적으로 이관**(`PLAN-L1B.md`). 자세한 내용은 위 "정정공시 재수집 공백 — 조치 완료" 절.

## 주요 파일 위치

```
new/mystock/presentation/cli.py           mystock-l1 CLI 전체 (krx/dart 서브커맨드)
new/mystock/config.py                     .env 설정 (DART_API_KEY, DART_API_KEY_2, KRX_API_KEY)
new/mystock/db/storage/layer1a.sql        L1a 스키마 (부분 유니크 인덱스 설계 이유 주석 있음)
new/mystock/db/ingestion/krx/             client.py(API), load.py(적재+verify_day), raw.py
new/mystock/db/ingestion/dart/            client.py, load.py, raw.py, backfill.py(재무제표 백필), filings.py(list.json 수집), reconcile.py(정합성 진단)
new/scripts/verify_dart_l1a.py            DART 전수 무손실 재검증 (원본 파일 vs DB)
data/db/layer1a.db                        실제 DB 파일 (git 추적 안 함)
data/l1_raw/                              원본 응답 아카이브 (DART는 계속 씀, KRX는 이제 안 씀)
.env                                      API 키 3종 (git 추적 안 함, 내용 절대 출력 금지)
```

## 주의사항

- DART 재무제표(`fnlttSinglAcntAll.json`)는 **절대 upsert 안 함** — 같은 파라미터라도 매번 새 `fetch`+`dart_financial_row` 행 추가가 의도된 설계(정정공시 보존용). 이상하게 보여도 버그 아님.
- `krx replace`, 예전 `_bootstrap` 류의 "전체 재수집" 경로는 실수로 실행되면 위험해서 일부러 비활성화해뒀다 — 활성화하려면 `cli.py`의 `_KRX_REPLACE_ENABLED`를 명시적으로 True로 바꿔야 함.
- 루트 `src/`와 `new/`는 완전히 별개 패키지(`mystock` vs `mystock-l1`)다. 헷갈려서 잘못된 쪽을 고치지 않도록 주의 — 지금은 `new/`만 활성 작업 대상.
