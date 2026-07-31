# mystock 정리 마스터 플랜 (실행 추적)

상세 계획 원본은 세션 plan과 동일. 여기서는 **완료/남음** 만 갱신한다.

## 완료

| Phase | 내용 |
| --- | --- |
| A | formula `statements/*` + `price/valuation` import 복구, 테스트 통과 |
| B | FDR 코드 삭제, CLI/compute/universe → KRX `price_daily`, README·AGENTS 시세 문구 |
| C | `schema.py` + `schema_versions/`, AGENTS 반영 |
| D | `storage/ref/canonical_metrics.json` SSOT, mapping.db 불필요 |
| E | pre-merge·backup DB 파일 삭제 (`mystock.db` 유지) |
| F | formula 계약 테스트 갱신 |

## 의도적 후순위 (미실행)

| Phase | 내용 |
| --- | --- |
| G | 패키지 rename `db/` + `compute/` |
| H | accounts/models/terms/catalog 이름 개선 |
| 선택 | `l1b_market_observation` 스키마 DROP (0006) |

## 용어 한 줄

- **schema_versions**: 테이블 DDL 버전 (데이터 머지 아님)
- **L2a**: L1b 1차 전부 / **L2b**: 2차 (비움)
- **시세**: KRX only → `l1b_price_daily`
