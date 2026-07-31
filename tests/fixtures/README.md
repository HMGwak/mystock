# Test fixtures

```
dart/   fnlttSinglAcntAll response bodies (financial statements)
krx/    KRX OpenAPI stk/ksq_bydd_trd response bodies (daily price/marcap)
real/   raw responses captured by the @pytest.mark.real smoke (test_e2e.py)
```

## DART report codes (`reprt_code`)

See `mystock.db.ingestion.dart.normalize.REPORT_CODES`.

| code | report |
| --- | --- |
| `11011` | 사업보고서 (annual) |
| `11012` | 반기보고서 (half-year) |
| `11013` | 1분기보고서 (Q1) |
| `11014` | 3분기보고서 (Q3) |

## Filename qualifiers

- `*_sample.json` / no qualifier — small hand-built or trimmed fixtures used
  by ordinary offline unit/integration tests (mocked httpx, no network).
- `*_e2e_*.json` — fixtures with hand-calculated expected ratios, consumed by
  the offline end-to-end cycle in `test_e2e.py` (ingest -> compute -> screen).
- `*_real_*.json` under `real/` — **output**, not input: written by the
  `@pytest.mark.real` smoke test when it hits the live DART/KRX APIs
  (`MYSTOCK_REAL=1`). Never read by any test; kept as a record of the last
  real capture and scanned to confirm no API key leaked into the file.
