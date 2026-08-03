# mystock

`mystock` is a Python 3.12+ financial-data pipeline with physically separated
SQLite layers and a strict one-way data flow:

```text
DART/KRX responses -> L1a preserved facts -> L1b normalized facts
                   -> L2a current indicator snapshot
```

The repository root is the active code root. Contributor commands, architecture, layer
contracts, data-safety rules, and verification expectations are maintained in
[`AGENTS.md`](AGENTS.md).

## Setup and verification

```bash
uv sync
uv run pytest
uv run ruff check mystock tests
uv run mystock --help
uv run mystock dart verify --help
uv run mystock l2a --help
```

Real API tests are opt-in with `MYSTOCK_REAL=1`. Do not run ingestion,
refetch, reload, or backfill without explicit approval.

`uv run mystock dart verify` performs a read-only losslessness check between
preserved DART source responses and the corresponding Layer 1a tables.

## Physical databases

Under `DATA_ROOT/db/`:

- `layer1a.db`: preserved collection history; append-only source facts.
- `layer1b.db`: prefix-free normalized report-grain facts.
- `layer2a.db`: prefix-free atomic current indicator snapshot.
- `layer1b.next.db` and `layer2a.next.db`: rebuild candidates.

L1b is rebuilt deterministically from L1a without network access. L2a opens
L1b read-only and never reads L1a, raw files, or external APIs.

## L2a

The authoritative three-indicator definition map is
`mystock/reference/indicator_map.json`. Formula inputs are immutable typed
quantities with explicit units. Results use `ok`, `missing`,
`not_applicable`, or `invalid_input`.

```bash
uv run mystock l2a run
uv run mystock l2a build-candidate
```

- `run` reads active `layer1b.db` and atomically reconciles `layer2a.db`.
- `build-candidate` reads `layer1b.next.db`, refuses overwrite, and creates
  `layer2a.next.db`.
- Both commands use fixed settings paths and write compact, collision-safe
  JSON reports under `DATA_ROOT/logs/`.

L2a stores one table per indicator code. Each table keeps exactly one row per
normalized report identity `(corp_code, period_end, reprt_code)`. A successful
run atomically inserts, updates, preserves, and deletes rows until every
indicator table matches the current input universe; no append-only run history
is retained.

## Safety

- Missing financial values remain `NULL`, never convenience zeroes.
- API keys are read only from `.env` and must never be logged or persisted.
- Candidate builds refuse existing DB/WAL/SHM artifacts and remove partial
  artifacts after failure.
- Candidate creation is not cutover. Moving candidates onto live database
  paths requires separate explicit approval.
