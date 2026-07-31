# 계정·지표 명칭: registry → JSON 방향

상태: **구현됨**. SSOT = `src/mystock/storage/ref/canonical_metrics.json`.  
`mapping.db` 는 더 이상 필수가 아니다.

---

## 지금 (`naming_registry` + `mapping.db`)

- 코드: `src/mystock/storage/naming_registry.py`  
- 파일: `data/db/mapping.db` 테이블 `canonical_metric`  
- 역할: 시스템이 인정하는 **계정·지표 코드 사전**  
  (예: `total_assets`, `return_on_equity`, 한글명, aka, layer)

`accounts.py` 는 DART 원문 계정명을 이 사전의 코드로만 매핑한다.  
사전에 없는 코드는 거부.

---

## 목표 방향 (사용자 합의 초안)

- **고정 키워드·허용 코드 목록은 JSON으로 관리**하는 편이 직관적이다.  
- SQLite `mapping.db` 이중 관리(코드 튜플 ↔ DB 행 equality assert)를 줄인다.

### 스케치

```text
src/mystock/…/canonical_metrics.json   # 또는 config/canonical_metrics.json
# 또는
data/ref/canonical_metrics.json        # 데이터? 코드? → 버전관리 대상이면 src 쪽이 나음
```

예시 shape (미확정):

```json
{
  "version": "1",
  "metrics": [
    {
      "code": "total_assets",
      "kind": "account",
      "name_ko": "자산총계",
      "name_en": "Total Assets",
      "aka": ["Assets", "ifrs-full_Assets"],
      "statement_kind": "BS",
      "unit": "KRW",
      "layer": "l2a"
    }
  ]
}
```

### 이전 시 고려점

1. `AccountResolver` 가 JSON을 로드하고 동일하게 “미등록 코드 거부”  
2. 테스트 fixture 와 단일 소스 유지  
3. `mapping.db` 폐기 또는 JSON 시드 전용으로 축소  
4. git diff 가 읽기 쉬운 포맷 (한 메트릭 한 블록)

---

## 지금 하지 말 것

- registry 삭제  
- JSON 전환 중 매핑 공백으로 compute 깨뜨리기  

폴더 재배치·FDR 제거와 **별 트랙**으로 진행한다.
