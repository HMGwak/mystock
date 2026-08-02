# L1b/L2a Remediation Execution Plan

Status: implemented and independently verified
Date: 2026-08-03
Decision source: `.notes/L2A-REMEDIATION-DECISIONS.md`
Active code root: `new/`

## 1. Ownership

- **Plan author and root orchestrator: Senpi**
  - owns scope, phase gates, integration, independent verification, and stop
    decisions;
  - reviews every diff and test result;
  - requests approval before any legacy move or live DB replacement.
- **L1b implementation worker**
  - owns L1b schema, report-period normalization, derive code, and candidate
    build tooling;
  - does not edit L2a formulas or persistence.
- **L2a implementation worker**
  - starts after the L1b schema contract is stable;
  - owns typed quantities, indicator JSON, formula dispatch, current-snapshot
    persistence, CLI, and JSON reports.
- **Independent L1b reviewer and tester**
  - read-only audit of L1a-to-L1b direction, historical-period evidence,
    deterministic rebuild, and candidate gate.
- **Independent L2a reviewer and tester**
  - read-only audit of the L1b-only boundary, unit/formula purity, atomic
    reconciliation, CLI behavior, and failure rollback.

Workers do not commit. The root does not create commits unless the user
explicitly requests them.

## 2. Fixed scope

### Included

- Prefix-free tables in physically separate L1b and L2a databases.
- Current normalized L1b corporation snapshot.
- Report-grain L1b fiscal-period identity from preserved filing-list evidence.
- Existing latest-valid financial-payload selection.
- Three current-report indicators:
  - `operating_profit_margin`;
  - `debt_to_equity_ratio`;
  - `return_on_ending_equity`.
- One atomic current L2a snapshot with changed-row upsert and stale-row delete.
- `uv run mystock l2a run`.
- Compact timestamped JSON execution reports.
- One-time candidate/cutover readiness tooling.
- Active project guidance in `AGENTS.md`.

### Excluded

- External API calls, ingestion, refetch, and backfill.
- L1a schema or table renaming.
- Incremental corrected-filing refresh.
- Previous-period selectors, standard average-equity ROE, YoY, CAGR, TTM,
  valuation expansion, and L2b.
- Promotion of `new/` to the repository root.
- Automatic destructive cutover.

## 3. Non-negotiable invariants

1. L1a is read-only input to L1b builds.
2. L2a opens L1b read-only and never applies L1b DDL.
3. L2a never queries L1a, raw files, or an external API.
4. Historical period identity never uses current `acc_mt` or
   `corp.fiscal_month`.
5. Formula modules are pure and receive typed Decimal values with units.
6. Expected data gaps become result statuses; unexpected code/schema/mapping
   failures abort the whole L2 reconciliation.
7. A failed L2 execution leaves the previous current snapshot unchanged.
8. Existing live DBs are not moved or replaced without explicit approval.

## 4. Target data contracts

### 4.1 L1b tables

The new `layer1b.sql` uses prefix-free names:

```text
price_daily
corp
filing
meta
fiscal_period
fs_bs
fs_is
fs_cf
financial_provenance
financial_quarantine
market_cap_daily
identity_quarantine
```

`corp` is a latest normalized snapshot containing only:

```text
corp_code, stock_code, corp_name, corp_cls, fiscal_month, induty_code
```

`fiscal_period` has one current normalized row per report identity:

```text
corp_code, period_end, reprt_code
dart_bsns_year
period_start
period_months
fiscal_year
fiscal_quarter
fiscal_year_end
is_transition_period
identity_status
source
evidence_json
```

Primary key:

```text
(corp_code, period_end, reprt_code)
```

`period_start/end/months` describe the report's fiscal-year-to-date identity.
`evidence_json` contains normalized L1b evidence such as the source receipt and
parsed filing suffix; it is not copied into L2a. Statement-specific temporal
bases remain on statement rows:

- BS: instant at `period_end`;
- IS/CIS: current quarter or annual span;
- CF: fiscal-year-to-date span.

This prevents the report-level fiscal-year-to-date span from falsely claiming
that a standalone quarterly IS and YTD CF have the same statement basis.

`fs_bs`, `fs_is`, and `fs_cf` use the same report identity:

```text
PRIMARY KEY (corp_code, period_end, reprt_code)
FOREIGN KEY (corp_code, period_end, reprt_code)
  REFERENCES fiscal_period(corp_code, period_end, reprt_code)
```

`dart_bsns_year` remains source metadata, not a temporal identity key.

### 4.2 L2a table

The new `layer2a.sql` contains only `indicator_value`:

```text
corp_code
period_end
reprt_code
indicator_code
value_text
status
reason_code
unit
formula_inputs_json
```

Primary key:

```text
(corp_code, period_end, reprt_code, indicator_code)
```

There are no run, blocked-ledger, staging-history, fingerprint, raw-reference,
or provenance tables.

## 5. Implementation phases

### Phase A — freeze contracts and baseline

Owner: root

1. Add failing contract tests before product edits:
   - active schemas use prefix-free L1b/L2a table names;
   - L2 path opening cannot create or modify L1b;
   - formulas and domain code remain I/O-free;
   - lower layers do not import L2a;
   - L2 modules do not query L1a table names or attach L1a.
2. Capture baseline:
   - `uv run pytest`;
   - `uv run ruff check mystock tests`;
   - `git diff --check`.
3. Add a decision/plan consistency test or review checklist for the fixed
   three-indicator scope.
4. Treat Phases B–H as one integrated, uncommitted contract transition.
   Intermediate targeted suites must pass, but no commit or release is allowed
   until Phase H restores the full suite. Do not add compatibility views,
   dual-name tables, or upward-import shims for the intermediate state.

Gate:

- New contract tests fail for the intended old behavior.
- Existing baseline failures, if any, are recorded separately.

### Phase B — replace the L1b schema

Owner: L1b worker

1. Refactor the L1b writer opener before changing DDL:
   - if the DB does not exist, create it and apply the new schema;
   - if it exists, inspect it before DDL and reject an incompatible/pre-A2
     schema without mutation;
   - never apply `CREATE TABLE IF NOT EXISTS` to an unverified existing DB.
2. Make the existing live-target `l1b build` command fail safely against the
   current pre-A2 DB before any schema application. Candidate building receives
   its own fixed target in Phase D.
3. Attach L1a using a read-only SQLite URI so accidental L1a writes fail at the
   database boundary.
4. Rewrite `new/mystock/db/storage/layer1b.sql` with prefix-free names and the
   report-grain `fiscal_period` contract.
5. Update `new/mystock/db/storage/connection.py`:
   - writer opener may create/apply L1b schema;
   - schema assertion recognizes only the new complete schema;
   - obsolete or hybrid schemas fail before row mutation.
6. Update all L1b derive SQL and tests to use prefix-free names.
7. Preserve L1a's existing internal table names.
8. Keep the entire L1b full build in one transaction.

Test-first coverage:

- fresh database has exactly the intended tables, keys, constraints, and
  foreign keys;
- old/prefix schema is rejected before mutation;
- full build rollback leaves no partial rows;
- no derive step can write L1a, enforced by the read-only attachment.

Gate:

- Fresh-schema and incompatible-schema tests pass.
- Every L1b derive test uses only the new names.

### Phase C — materialize report-grain fiscal periods

Owner: L1b worker

1. Refactor `new/mystock/db/derive/fiscal_calendar.py` and related identity
   modules into report-grain fiscal-period normalization.
2. Use filing-list `report_nm` suffix as direct `period_end` evidence.
3. Classify fiscal year/quarter using:
   - direct annual-report evidence first;
   - only the immediately prior proven fiscal-year end for carry-forward;
   - never current `acc_mt` or current corporation fiscal month.
4. Mark fiscal-year changes as transition periods without normalizing them to
   twelve months.
5. Every admitted `fiscal_period` row has a directly parsed `period_end`.
   Preserve rows whose fiscal-year/quarter classification is unresolved with an
   explicit identity status; this is distinct from a missing report end.
6. Update FS derivation so BS/IS/CF rows reference report identity and retain
   their own temporal basis.
7. Retain latest-valid CFS/OFS payload selection and quarantine behavior.
Test-first fixtures:

- December and non-December closers;
- March closer where annual and interim reports in one DART business year
  belong to different fiscal years;
- fiscal-year-end change with a short transition period;
- missing annual evidence with immediate-prior carry-forward;
- no direct or prior evidence;
- current `acc_mt` disagreement that must not alter historical identity;
- corrected receipts proving that rebuild selects the latest valid
  receipt/payload as one current period/fact, not duplicate periods;
- IS quarter versus CF YTD temporal bases.

Read-only real-data check:

- all 34,346 observed report suffixes normalize deterministically;
- accepted/blocked differences from the previous 10,970/117 baseline are
  explained by the new report-grain model, never silently accepted.

Gate:

- L1b alone contains every temporal fact needed by current L2a.
- L2a will not need fiscal-period arithmetic or L1a evidence.
- Targeted L1b tests are green. The full-suite gate remains open until the L2a
  report-grain refactor in Phases G–H; this state is never committed or
  released.

### Phase D — build and verify `layer1b.next.db`

Owner: root with L1b tester

1. Add a fixed candidate build surface that writes only:

   ```text
   data/db/layer1b.next.db
   ```

2. Refuse to overwrite an existing candidate without explicit operator action.
3. Build from existing `layer1a.db` only; do not call API clients or reload raw
   files.
4. Validate schema, foreign keys, deterministic counts, period statuses,
   latest-payload selection, transactionality, and read-only L1a behavior.
5. Reserve the successful read-only L2 dry calculation as the final candidate
   cutover gate after Phase H.

Gate:

- Candidate passes schema validation, transactional build, and no-API/raw-
  recollection gates. The fourth L2 dry-calculation gate passed after Phase H
  became green.
- `data/db/layer1b.db` remains untouched.
- Immediately before an approved cutover, rebuild the candidate from the then-
  current L1a and rerun every candidate gate to prevent stale activation.

### Phase E — introduce typed quantities and pure formulas

Owner: L2a worker

1. Add a layer-neutral immutable quantity type:
   - `Decimal | None` value;
   - explicit unit/currency;
   - canonical JSON/text serialization;
   - no DB, file, network, environment, or clock access.
2. Refactor formulas to accept only typed quantities.
3. Each formula owns:
   - unit compatibility;
   - output unit;
   - percentage scaling;
   - Decimal precision and rounding;
   - status and reason.
4. Store percentages as display-scale values:
   - `0.2` mathematical ratio becomes `value_text="20"`, `unit="%"`.
5. Change zero denominator to:
   - `status=not_applicable`;
   - `reason_code=zero_denominator`.
6. Rename simplified ROE to `return_on_ending_equity`.

Test-first coverage:

- KRW/KRW and USD/USD ratios calculate;
- mixed currencies return `invalid_input/unit_mismatch` for that result only;
- missing values retain explicit JSON null and unit;
- each indicator's precision, rounding boundary, negative denominator, and
  zero denominator;
- formula purity AST checks include all formula descendants recursively.

Gate:

- Formula tests run without SQLite.
- Output values and units match each formula contract exactly.

### Phase F — make `indicator_map.json` authoritative

Owner: L2a worker

1. Add `new/mystock/reference/indicator_map.json`.
2. Define only:
   - code;
   - short whitelisted formula name;
   - period policy (`same_period` or `annual_only`);
   - formula variable to L1b table/column mappings.
3. Do not add future period selectors; every input is from the current report.
4. Replace the duplicated registry/probe indicator definitions with:
   - one JSON loader/validator;
   - one static Python formula whitelist;
   - generic current-report input selection and dispatch.
5. Validate before calculation:
   - JSON schema/version;
   - unique indicator codes;
   - whitelisted formula name;
   - exact formula parameter names;
   - existing L1b table/column;
   - allowed period policy.

Test-first coverage:

- unknown formula, duplicate code, missing/extra parameter, missing
  table/column, malformed JSON, and unsupported policy fail before any L2
  write;
- adding one valid definition needs no dispatch `if` branch;
- every registered report/indicator pair produces one result row.

Gate:

- JSON is the only indicator-definition source of truth.
- Python remains the only executable formula source.

### Phase G — enforce the read-only L1b boundary

Owner: L2a worker

1. Add a dedicated L1b read-only connection using SQLite URI `mode=ro`.
2. It must not create directories, create a DB, apply schema, change journal
   mode, or execute DDL.
3. Validate the complete new L1b schema before opening L2a for writes.
4. Begin the L1b read snapshot before reading schema/data.
5. Missing, empty, old, prefix-era, partial, or hybrid L1b inputs fail before
   L2a changes.
6. Remove caller-supplied writable L1b connections from the production runner
   API. The public runner uses fixed `Settings` paths and creates its own
   read-only connection; calculation helpers receive a materialized snapshot,
   not a database handle.
7. Re-grain every L2 read and join to
   `(corp_code, period_end, reprt_code)`. Remove L2 fiscal-period derivation
   from DART business year, report code, or corporation fiscal month.

Test-first coverage:

- nonexistent path remains nonexistent;
- filesystem and DB bytes are unchanged after a path-based L2 run;
- pre-A2 scratch copy remains byte/schema identical;
- read-only valid L1b succeeds;
- same L1b/L2a physical path is rejected.

Gate:

- No L2a execution path calls the schema-applying L1b writer opener.
- Callers cannot bypass read-only opening by injecting a writable connection.

### Phase H — implement atomic current-snapshot reconciliation

Owner: L2a worker

1. Replace run-based publisher/staging history with in-memory calculation
   followed by one durable transaction.
2. Use `fiscal_period` as the report universe.
3. Produce every registered indicator row for every report:
   - valid formula result: `ok`;
   - absent statement/column: `missing`;
   - annual-only on interim or zero denominator: `not_applicable`;
   - incompatible statement/receipt/unit: `invalid_input`.
   - `return_on_ending_equity` requires an annual report code and a proven
     twelve-month statement basis. If annual basis is unproven, store
     `not_applicable/annual_period_unproven`. Unresolved fiscal-year numbering
     alone does not block otherwise valid same-report OPM or debt-to-equity.
4. Preserve all inspected formula input values and units in canonical,
   key-sorted `formula_inputs_json`, including nulls.
5. Compare new and existing rows by primary key:
   - insert new;
   - update when value, status, reason, unit, or inputs differ;
   - count identical rows as unchanged;
   - delete rows absent from the new report/indicator universe.
6. Apply changed upserts and stale deletes in one transaction.
7. Unexpected errors before or during reconciliation roll back and preserve the
   old snapshot.

Test-first coverage:

- initial insert;
- identical rerun changes zero rows;
- same output with changed inputs updates the row;
- changed status/reason/unit updates the row;
- removed report or indicator deletes stale rows;
- one unexpected formula/mapping/SQLite failure leaves the old snapshot
  byte-for-byte logically unchanged;
- expected unit mismatch does not abort unrelated results.

Gate:

- `indicator_value` is the only L2a table.
- Current snapshot exactly matches the current L1b report/indicator universe.

### Phase I — add CLI and compact JSON reports

Owner: L2a worker

1. Update `new/pyproject.toml` to expose the agreed `mystock` command.
2. Add fixed derived settings for `layer1b.next.db`, `layer2a.next.db`,
   `data/logs`, and `data/legacy`.
3. Add `mystock l2a run` with fixed active `Settings` paths and no DB path
   options.
4. Add maintenance-only `mystock l2a build-candidate`, also with no path
   options. It writes only `layer2a.next.db`, refuses overwrite, reads
   `layer1b.next.db` read-only, and uses the same calculation/reconciliation
   code.
5. Print only concise terminal output:
   - success/fail;
   - aggregate counts or problem code;
   - JSON report path.
6. Allocate the collision-safe report path with exclusive creation before
   validating L1b, L2a, or the indicator map so concurrent invocations cannot
   overwrite each other and even startup failures receive a report.
7. Always write:

   ```text
   data/logs/l2a-YYMMDD-HHMMSS.json
   ```

   with `-02`, `-03`, and so on if needed; never overwrite.

8. Success JSON contains only:
   - command and timestamps;
   - total, inserted, updated, unchanged, deleted;
   - counts by result status.
9. Failure JSON contains a structured problem:
   - code and message;
   - indicator, corporation, and period when known.
10. JSON logs never include API keys, raw payloads, full result sets, or
   `raw_file` paths.

Manual QA:

- `uv run mystock --help`;
- `uv run mystock l2a --help`;
- `uv run mystock l2a run` against a controlled valid fixture/candidate;
- `uv run mystock l2a build-candidate` with fixed candidate paths;
- missing L1b;
- incompatible L1b;
- malformed indicator map;
- expected data-level unit mismatch;
- verify report file and concise terminal output.

Gate:

- All CLI paths produce the expected exit code and JSON report.

### Phase J — documentation and obsolete-code removal

Owner: root

1. Update `AGENTS.md` to describe:
   - `new/` as the active root for this work;
   - physical L1a/L1b/L2a DB separation;
   - prefix-free internal table naming;
   - L1a -> L1b -> L2a boundaries;
   - current-snapshot L2a behavior;
   - current verification commands.
2. Update `CLAUDE.md` so it no longer points to the obsolete architecture
   document.
3. Delete `docs/architecture.md` as approved.
4. Update `.notes/L2A-EXECUTION.md` to mark the old append-only C/D result as a
   superseded historical baseline and point to this remediation plan.
5. Remove obsolete L2a run/publisher/staging/fingerprint/loader compatibility
   code only after all references and replacement tests are green.

Gate:

- No active instruction points to `src/mystock/` or deleted architecture docs.
- Text search finds no old L1b/L2a prefixed table references in active product
  code, tests, or active instructions.

### Phase K — full verification and independent audit

Owner: root, independent reviewers/testers

Automated verification:

```bash
cd new
uv run pytest
uv run ruff check mystock tests
uv run mystock --help
uv run mystock l2a --help
git diff --check
```

Additional checks:

- fresh L1b and L2a database creation;
- incompatible existing database rejection;
- L1b candidate deterministic rebuild;
- L1a and live L1b/L2a files unchanged;
- import-direction and formula-purity audit;
- result-universe and status-count reconciliation;
- no API calls or raw-source writes.

Independent audit loop:

```text
implementation
-> L1b code audit + QA
-> L2a code audit + QA
-> worker fixes
-> full rerun
-> root review
```

Gate:

- Blocking/high/medium findings are zero.
- All requested behavior passes Manual QA.

## 6. Cutover procedure — approval required

Cutover is not part of ordinary implementation verification.

Before moving any live file, rebuild and validate both candidates against the
same L1a/L1b evidence:

```text
data/db/layer1b.next.db
data/db/layer2a.next.db  # calculated from layer1b.next.db
```

Both candidates and every agreed gate must be green before the first live move.

### L1b

After candidate approval:

```text
checkpoint WAL and close every L1b connection

data/db/layer1b.db
  -> data/legacy/layer1b-YYMMDD.db

data/db/layer1b.next.db
  -> data/db/layer1b.db
```

Never overwrite an existing legacy filename; add a numeric suffix if needed.
Run `wal_checkpoint(TRUNCATE)`, close all connections, and handle each DB's
`.db`, `-wal`, and `-shm` files as one set. Do not leave an old sidecar beside
the activated database. If candidate activation fails after preservation,
restore the preserved legacy set to the active path before returning failure.

### L2a

After both candidates and the CLI are approved:

```text
checkpoint WAL and close every L2a connection

data/db/layer2a.db
  -> data/legacy/layer2a-YYMMDD.db

data/db/layer2a.next.db
  -> data/db/layer2a.db
```

Never migrate old run-history rows into the new current-snapshot schema.
Handle `.db`, `-wal`, and `-shm` as one set. If activation fails after the old
DB is preserved, restore that preserved set before returning failure.

Post-cutover checks:

- fixed paths resolve to new schemas;
- `mystock l2a run` succeeds;
- terminal and JSON counts reconcile with `indicator_value`;
- legacy files exist and remain readable;
- rollback instructions are reported before any destructive action.

## 7. Stop conditions

Stop implementation and report evidence if any of these occurs:

- L2a needs L1a/raw/API data to calculate a current indicator.
- Historical fiscal identity requires current `acc_mt`.
- Report suffix evidence conflicts with statement receipt or period identity.
- The new report-grain model cannot distinguish IS quarter from CF YTD.
- A formula mapping requires dynamic import or arbitrary SQL.
- A failed reconciliation changes the prior L2 snapshot.
- Candidate verification requires modifying a live DB.
- Real-data observations contradict an accepted decision.

## 8. Completion criteria

The remediation is complete only when:

- L1b is deterministically rebuildable from L1a without API calls.
- L1b materializes report-grain period identity and statement temporal bases.
- L2a reads only valid L1b through a read-only connection.
- The three indicators use authoritative JSON mappings and pure unit-aware
  formulas.
- `indicator_value` is a collision-free, atomic current snapshot.
- Recalculation updates only changed rows and removes stale rows.
- Every normalized report/registered indicator pair has a current status row.
- CLI and JSON reports behave as specified.
- Full tests, lint, diff check, Manual QA, and independent audits pass.
- Live DB cutover remains pending until separately approved.
