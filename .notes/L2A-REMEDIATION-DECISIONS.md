# L1b/L2a Remediation Decisions

Status: implemented and independently verified
Updated: 2026-08-03

This file records binding decisions from the L1b/L2a remediation interview.
Implementation through Phase K is complete and independently verified. The
decisions remain authoritative for the final worktree and candidate gates.

## Layer contract

```text
L1a (raw/history)
  -> L1b (normalized facts and conservative gap-filling)
  -> L2a (current derived indicator snapshot)
```

- L1a preserves raw external responses and collection history.
- L1b retains only calculation- or display-relevant normalized facts.
- L2a reads L1b only. It never queries L1a, raw files, or external APIs.
- L2 formula functions receive variables only and have no I/O.
- L2b remains unimplemented.

## Physical databases and table names

- `layer1a.db`, `layer1b.db`, and `layer2a.db` are physically separate.
- Layer prefixes in table names are unnecessary and will be removed:
  - L1a retains its existing internal names such as `fetch` and `dart_filing`.
  - L1b will use names such as `corp`, `fiscal_period`, `fs_bs`, `fs_is`, and `fs_cf`.
  - L2a will use `indicator_value`.
- L1a schema renaming is out of scope.

## L1b corporation snapshot

`corp` retains only the latest normalized values:

```text
corp_code
stock_code
corp_name
corp_cls
fiscal_month
induty_code
```

- Profile history remains in L1a.
- L1b rebuild overwrites the current corporation snapshot.
- Current `corp.fiscal_month` is never used to infer historical report periods.

## Fiscal period normalization and gap-filling

- L1b owns fiscal-period normalization and conservative gap-filling.
- L1a filing-list `report_nm` suffixes are the primary historical evidence
  for every report's `period_end`.
- Historical fiscal-year classification uses direct report evidence first, then
  only the immediately prior proven fiscal-year end for carry-forward.
  Current `corp.fiscal_month` and L1a `acc_mt` are never used to infer a past
  report period.
- Each L1b report period must have:

```text
corp_code
reprt_code
period_start
period_end
period_months
fiscal_year
fiscal_quarter
is_transition_period
evidence/source
```

- L2 reads the normalized L1b fiscal-period fact and does not infer periods.
- A fiscal-year change creates a transition period. It is never silently
  normalized to twelve months.
- Same-period indicators may calculate during a transition period; comparison
  indicators require comparable proven periods.
- When fiscal-year classification cannot be proven, same-period indicators may
  calculate from otherwise valid L1b statements. Comparison indicators are
  `not_applicable` with a fiscal-period reason.

### Deferred correction refresh

- L1b continues to select the latest valid financial payload for a report
  period during a rebuild.
- Incremental refresh after L1a receives a corrected filing is deferred.
- The future feature must detect that the latest valid receipt/payload changed,
  refresh the affected L1b facts, and reconcile the corresponding current L2a
  values. It must not retain both receipts as separate fiscal periods.

### Evidence measured from the current preserved L1a database

- 34,346 distinct financial reports were checked.
- All 34,346 joined to a filing-list record and all had a period suffix in
  `report_nm`.
- Existing fiscal-calendar analysis found 11,087 cells:
  - 10,970 accepted
  - 8,070 directly supported by annual-report evidence
  - 2,900 carried forward
  - 117 blocked

The existing analysis demonstrates that filing-list evidence is available.
The remaining design task is to materialize that evidence at report grain in
L1b rather than only at `(corp_code, bsns_year)` grain.

## L2a execution and persistence

- Fixed configured database paths are used; no database-path CLI options.
- The command will be `uv run mystock l2a run`.
- L2a opens L1b read-only:
  - missing L1b path: fail before L2 writes;
  - incompatible/pre-A2 L1b schema: fail before L2 writes;
  - runtime failure after a valid input snapshot: rollback all L2 changes.
- L2 keeps a current snapshot only; compute-run history, staging history, and
  blocked-report logs are not retained.
- All calculated results are prepared first, then reconciled atomically:
  - changed rows are upserted;
  - rows absent from the current L1b snapshot are deleted;
  - any unexpected execution failure leaves the old L2 snapshot unchanged.
- The normalized L1b `fiscal_period` rows define the report universe.
- Every normalized report gets one current row for every registered indicator.
  Missing statements or columns produce explicit `missing` rows rather than
  causing the indicator row to be absent.

`indicator_value` identity is:

```text
corp_code
period_end
reprt_code
indicator_code
```

Rows store:

```text
value_text
status
reason_code
unit
formula_inputs_json
```

- A row is updated when any of value, status, reason, or passed formula inputs
  changes.
- Unavailable results remain rows with `NULL` value and a status/reason.
- An unavailable row retains all inspected formula inputs, including explicit
  JSON `null` values for missing inputs, even when the formula is not called.
- Formula inputs preserve both canonical values and units/currencies.
- A single non-KRW currency is valid when the formula's inputs are
  unit-compatible; L2a is not KRW-only.
- Incompatible or mixed units prevent formula dispatch for that result only.
  The row is stored with `status=invalid_input`, `reason_code=unit_mismatch`,
  and the observed values/units. Other results continue calculating.
- A zero denominator is `not_applicable` with `zero_denominator`.

## Formula definition

- `account_map.json` remains responsible for raw DART account IDs to L1b
  normalized columns.
- A separate indicator-definition JSON will map L1b columns to formula
  variables and declare the formula and period policy.
- `indicator_map.json` uses short formula names such as
  `calculate_operating_profit_margin`, not Python module paths.
- Each indicator definition contains `code`, `formula`, `period_policy`, and
  an `inputs` map from formula variable to L1b table/column. Required
  statements are derived from those inputs rather than duplicated.
- The current scope has no period-selector language. Every mapped input comes
  from the current normalized report. Previous-period, TTM, YoY, CAGR, and
  other future selectors are not designed or implemented in this work.
- `uv run mystock l2a run` executes all registered indicator definitions in
  one invocation; operators do not supply formula mappings or selectors.
- Formula functions are statically whitelisted in Python; JSON cannot cause
  arbitrary imports or dynamic file scanning.
- Formula operands are pure typed values containing canonical Decimal value
  and unit/currency; formulas do not receive bare unlabelled numbers.
- Formula functions remain I/O-free and return a value/status/reason plus the
  resulting unit. Unit compatibility is enforced before or within the pure
  calculation boundary, never by reading external state.
- Each formula owns its indicator-specific output unit, scale, precision, and
  Decimal rounding. These are not duplicated in `indicator_map.json`.
- A successful formula returns the final stored numeric value and unit after
  its required quantization.
- `value_text` stores the numeric value in the scale named by `unit`. For
  example, twenty percent is stored as `value_text="20"` and `unit="%"`, not
  `0.2 ratio`.
- Unit-bearing arithmetic preserves or composes units explicitly. For example,
  a supported mass/concentration calculation would be represented as a numeric
  value with `unit="mg/mL"`. The implementation supports only validated unit
  operations needed by registered indicators rather than accepting arbitrary
  unit expressions.
- Conventional, unambiguous financial units do not require further interview:
  OPM, debt-to-equity, and return-on-ending-equity are stored as percentages.
  Additional interviews are reserved for choices that materially alter
  behavior or architecture.
- CLI startup validates the JSON against that whitelist, the formula parameter
  names, and the L1b table/column schema before calculation begins.
- The current simplified ROE is renamed to `return_on_ending_equity`.
  Standard average-equity ROE is deferred until fiscal-period comparison
  inputs are ready.

## Operator output

- Terminal output is concise: `success` or `fail`, counts, and report path.
- Every invocation writes a timestamped JSON report:

```text
data/logs/l2a-YYMMDD-HHMMSS.json
```

- If that second already has a report, append `-02`, `-03`, and so on; reports
  are never overwritten.
- The report records command, timestamps, outcome, changed/deleted counts,
  and structured failure details when applicable.
- Successful reports contain aggregate counts only: total, inserted, updated,
  unchanged, deleted, and counts by result status.
- Successful reports do not embed per-corporation or per-indicator result rows.
- Structured runtime failures include code, message, indicator, corporation,
  and period when known.

## One-time L1b cutover

```text
build candidate: data/db/layer1b.next.db
preserve current: data/legacy/layer1b-YYMMDD.db
activate candidate: data/db/layer1b.db
```

- The current pre-A2 L1b remains untouched until explicit approval for the
  destructive final replacement.
- The candidate gate requires:
  1. new-schema validation;
  2. successful transactional L1b build;
  3. no external API or raw re-collection;
  4. successful L2a dry calculation and result-status summary.

## One-time L2a cutover

```text
build candidate:   data/db/layer2a.next.db
preserve current: data/legacy/layer2a-YYMMDD.db
activate candidate: data/db/layer2a.db
```

- The existing run-history schema is not migrated into the new current-snapshot
  schema.
- A fresh candidate is calculated and validated before the active L2a file is
  moved. This prevents a failed initial calculation from leaving no active DB.
- The existing L2a file is preserved immediately before the validated
  candidate is activated.
- The final file move/replacement requires explicit user approval.

## Repository documentation and scope

- `AGENTS.md` becomes the active repository and pipeline structure authority.
- `docs/architecture.md` is obsolete and approved for deletion.
- `new/` remains the active project root for this work.
- Promoting `new/` to the repository root is a separate follow-up after this
  pipeline work is complete.
