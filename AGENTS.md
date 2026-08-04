# mystock Contributor Guide

## Active project root and commands

- The repository root is the only active code root.
- Use Python 3.12+ and `uv`.

```bash
uv sync
uv run pytest
uv run ruff check mystock tests
uv run mystock --help
uv run mystock l2a --help
```

- `uv run mystock ...` is the supported CLI entrypoint.
- Real external API tests remain opt-in with `MYSTOCK_REAL=1`.
- Do not run real ingestion, refetch, or backfill unless explicitly requested.

## Physical data layers

The pipeline and module import graph are strictly one-way:

```text
External DART/KRX responses
  -> L1a preserved collection facts
  -> L1b normalized report-grain facts
  -> L2a atomic current indicator snapshot
```

- Each layer has its own SQLite file under `DATA_ROOT/db/`:
  `layer1a.db`, `layer1b.db`, and `layer2a.db`.
- Candidate files are `layer1b.next.db` and `layer2a.next.db`.
- Internal L1b/L2a table names are prefix-free. Layer identity comes from the
  physical database boundary, not `l1b_` or `l2_` table prefixes.
- L1a raw preservation records are append-only and never calculation inputs.
- L1b is deterministically rebuildable from L1a without API calls.
- L2a reads L1b through its dedicated read-only SQLite connection and never
  reads L1a, raw files, or external APIs.
- Lower layers must not import higher layers. Shared pure rules belong at or
  below their lowest consumer.

## Current schemas and behavior

- L1b report identity is keyed by
  `(corp_code, period_end, reprt_code)` in `fiscal_period`.
- `fs_bs`, `fs_is`, and `fs_cf` preserve statement temporal bases and
  currencies. Missing values remain `NULL`, never convenience zeroes.
- `mystock/reference/indicator_map.json` is the sole indicator-definition
  source. Python contains only the static executable formula whitelist.
- Formula code accepts immutable typed quantities and is free of SQLite,
  filesystem, network, environment, and clock access.
- L2a contains one table per indicator from `indicator_map.json`, named
  `{ABBR}_{code}` with uppercase abbreviation prefix (currently 33), each
  keyed by `(corp_code, period_end, reprt_code)`.
  - Stability: CR, QR, EQ, DE, CASH, CLR, ICR(x)
  - Profitability: GPM, OPM, NPM, ROA, ROE, ROAE, ROAA, COGS, SGA
  - Cash flow: CFO, CX, FCFM, CFD, FCF(currency)
  - Activity (x, annual_only): TAT, ITO, RTO
  - Valuation (x): PER, PBR, PSR, PCR
  - Cost structure: TCR, SGP
  - Coverage: BDR(%), FCC(x), SCC(x)
  - Units are `%` by default; multiples use `x` and FCF uses the report
    currency (`unit: "input"`) via the optional per-indicator `unit` field.
  - Inputs may declare `"period": "prior_year"` (same corp/reprt, period_end
    exactly one year earlier) or read `market_cap_daily` (latest
    trade_date <= period_end). Both stay inside L1b.
- An L2a run calculates in memory, then atomically inserts, updates, preserves,
  and deletes rows so every indicator table exactly matches the current report
  universe. It does not preserve append-only run history.
- Status values are `ok`, `missing`, `not_applicable`, and `invalid_input`.
  Percentages are stored at display scale with explicit unit and canonical
  formula-input JSON.

## Code layout

- `mystock/domain/`: pure identifiers and typed values.
- `mystock/reference/`: canonical metric and indicator JSON definitions.
- `mystock/l1a/`: DART/KRX collection and preserved-source verification.
- `mystock/l1b/`: deterministic L1a-to-L1b derivation.
- `mystock/manage/`: SQLite connections and physical schemas.
- `mystock/l2a/`: read-only loading, pure calculation, reconciliation,
  candidate building, and compact reports.
- `mystock/cli.py`: CLI parsing and concise operator output; domain rules do
  not belong here.
- `scripts/`: disposable one-time or short-lived automation only; persistent
  workflows and pipeline operations belong in `mystock/` and the supported CLI.
- `tests/`: deterministic unit, integration, architecture, and CLI tests.

## Data and security constraints

- Read `DART_API_KEY` and `KRX_API_KEY` only from `.env`.
- Never print, log, persist, fixture, or commit API keys.
- Respect `DATA_ROOT` and its derived paths.
- Never modify or delete preserved L1 raw files.
- Never fill missing financial or market facts with zero.
- Candidate builds refuse overwrite and clean partial DB/WAL/SHM artifacts.
- Live database cutover requires separate explicit approval. Until then, do
  not move, replace, or modify active DB files for remediation QA.

## Verification and change discipline

- Behavior changes require a failing test before production edits.
- Run targeted tests while implementing, then the full test and Ruff suites.
- For schema/persistence changes, test fresh, incompatible-existing,
  read-only, rollback, and deterministic rerun paths.
- Manually exercise matching surfaces: CLI help, success, bad input, candidate
  overwrite refusal, compact report contents, and cleanup.
- Treat pre-existing working-tree changes as user-owned. Do not revert or
  reformat files outside the requested scope.
- Do not create commits unless explicitly authorized.
