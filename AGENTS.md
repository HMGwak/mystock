# mystock Contributor Guide

## Project overview

- `mystock` is a Python CLI that ingests DART financial statements and KRX OpenAPI market data into local SQLite, then computes indicators. Market data is KRX-only (no FinanceDataReader/FDR).
- Use Python 3.12+ and `uv`. Package code lives in `src/mystock/`; tests live in `tests/`.
- `uv run mystock ...` and `uv run python -m mystock ...` are equivalent entry points (`main.py` is deleted).

## Common commands

```bash
uv sync
uv run pytest
uv run ruff check src tests
uv run mystock --help
```

- Tests that call real external APIs are excluded by default. Run them only when needed, with `MYSTOCK_REAL=1` explicitly set.
- Ingestion commands can consume API quota or make large numbers of remote calls. Do not run real ingestion or backfills unless the user asks for them.

## Code structure and change principles

- `domain/`: identifiers and core data models. Keep it free of external I/O and SQLite dependencies.
- `reference/`: canonical metrics dictionary (`canonical_metrics.json`) and sector classifications.
- `db/ingestion/`: DART/KRX clients, raw-source preservation, collectors, and normalization.
- `db/storage/`: SQLite database connections, paths, and DDL versioning (`schema.py`, `schema_versions/`).
- `compute/`: indicator definitions, catalog, context, engine, account mapping, and pure formula functions.
- `screening/`: universes, scorecards, and screening services.
- `presentation/cli.py`: CLI argument parsing and user-facing output. Do not put domain rules in this layer.

Refer to [docs/architecture.md](docs/architecture.md) for the authoritative system structure and layer definitions. Prefer small changes that preserve existing layer boundaries. When behavior changes, update the relevant unit or integration tests. For amounts and ratios, follow the existing `Decimal` and status conventions: `ok`, `missing`, `not_applicable`, and `invalid_input`.

## Data flow and layer boundaries

Detailed layer definitions, package architecture, and formula classifications are documented in [docs/architecture.md](docs/architecture.md).

The pipeline is strictly directional:

```text
External DART/KRX responses
  -> L1a: collection history and immutable raw-source preservation
  -> normalization
  -> L1b: normalized, queryable financial and market facts
  -> L2a/L2b: derived indicators
  -> screening and exports
```

- **L1a** (`l1a_ingestion_run`, `l1a_raw_file`, `l1a_normalization_run`) stores collection and normalization provenance. It is not the direct input to indicator formulas.
- **L1b** is the sole data input layer for calculation: corporations and profiles, filings, report periods, account values, market observations, and daily prices.
- **L2a** (`--layer l2a`) is every first-order indicator derived from L1b facts (financial statements and valuation ratios).
- **L2b** (`--layer l2b`) is reserved for second-order / non-L1b inputs (derivatives of L2 results, external series). Empty in v1.
- L2 indicator `input_refs_json` records normalized L1b fact IDs, not L1a raw-file IDs. Do not make formulas depend on raw payload files; improve provenance links explicitly if raw-to-fact traceability is required.

### The layer flow is one-way, for data and for code

This applies to both the data pipeline and the module import graph. There are no exceptions.

- **L2 reads L1b only.** A calculation never queries L1a and never re-reads a raw payload. If a value L2 needs is not in L1b, the fix is to derive it into L1b first (`L1a -> L1b -> L2`), never to reach past L1b.
- **Imports point downward only.** A lower layer must not import from a higher one: L1a code must not import L1b or L2 modules, and L1b code must not import L2 modules. A reverse import is a design error, not a shortcut — fix the placement, do not add an indirection to hide it.
- **Shared logic lives at or below its lowest consumer.** When two layers need the same pure rule (fiscal-period math, report identity, numeric parsing), it belongs in the lower layer's package — or a layer-neutral module beneath both — and the higher layer imports it. Never place it in the higher layer and import upward.
- **Layer-neutral means genuinely neutral**: pure functions with no SQLite, filesystem, network, environment, or clock access. If a shared module needs any of those, it is not neutral and does not belong below the layers.
- The same direction governs derived state: L1b is rebuildable from L1a alone, and L2 is rebuildable from L1b alone. A rebuild must never require re-fetching from an external API.

## Data and security constraints

- Read API keys only from `.env`: `DART_API_KEY` and `KRX_API_KEY` (required for market ingest). Never print, log, persist, fixture, or commit keys.
- Canonical metric codes live in `src/mystock/reference/canonical_metrics.json` (not `mapping.db`).
- Respect `DATA_ROOT` and individual path overrides. The default data root is `data/`.
- L1 raw source files are append-only preservation records. Do not modify or delete existing raw files.
- Compute and screening runs are historical records. Publish a new run instead of editing an existing result in place.
- Preserve missing market and financial data as `NULL`/status; do not fill it with zero for convenience.

## SQLite migrations

- For schema changes, add the next sequential `NNNN_description.sql` file in `src/mystock/db/storage/schema_versions/`.
- Apply with `apply_schema(conn)`. This is **DDL versioning**, not data merge between databases.
- Never edit a schema file that may already have been applied. The runner verifies SHA-256 checksums and will reject modified files.
- Keep table prefixes consistent: `l1a_` for raw ingestion, `l1b_` for normalized facts, `l2_` for derived results, and `meta_` for metadata.
- When changing schema or persistence behavior, test both new-database and existing-database migration paths.

## Verification expectations

- Run relevant tests before and after code changes; when practical, run the full `uv run pytest` and `uv run ruff check src tests` checks.
- Prefer fixed fixtures in `tests/fixtures/raw/` over network access to keep tests reproducible.
- Treat pre-existing working-tree changes as user-owned. Do not revert or reformat files outside the requested scope.

