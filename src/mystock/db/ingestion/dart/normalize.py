"""Normalizer: DART fnlttSinglAcntAll response -> filing/l1b_report_period/l1b_account_value.

PURE module: no sqlite3, no network, no clock. The ingest service
(:mod:`mystock.db.ingestion.dart.collector`) fetches the bytes, preserves the raw file,
calls :func:`normalize_fnltt_singl_acnt_all`, and commits the returned batch in
one transaction. Bodies are data only: json.loads, never eval/exec.

Column semantics (plan todo 5; research .omo/drafts/research/opendart-api.md):

- Each list[] row carries up to five amount cells; every cell becomes one
  l1b_account_value under its own l1b_report_period, so column meaning never blends:
    - thstrm_amount: current period. BS -> instant; IS/CIS/CF/SCE -> annual
      for 사업보고서 (11011), quarter for interim reports (11013/11012/11014).
    - thstrm_add_amount: current cumulative (누적) -> ytd.
    - frmtrm_amount / frmtrm_add_amount: same rules, one period back
      (period_role='comparative').
    - bfefrmtrm_amount: same rules, two periods back ('comparative').
    - an unrecognized sj_div stores value_semantics='unknown' (never guessed).
- l1b_report_period.period_end stores the fiscal-YEAR LABEL of the column period
  for annual reports (bsns_year for thstrm, bsns_year-1 for frmtrm,
  bsns_year-2 for bfefrmtrm). Interim reports (11013/11012/11014) end their
  current period at the quarter/half-year end, not the fiscal year end, so
  their labels carry the quarter: "YYYY-Q1" (1Q), "YYYY-Q2" (half-year),
  "YYYY-Q3" (3Q). For instant statements (BS) only the thstrm columns are
  quarter ends - interim comparatives are prior fiscal-YEAR ends and keep
  bare year labels; for duration statements every comparative column is the
  same quarter of a prior year, so the quarter label combines with the
  column's year offset (e.g. frmtrm in a 2024 1Q report -> "2023-Q1").
  The compute layer resolves these labels against the corporation's fiscal
  month. Exact start dates and duration_days need XBRL context refs (v2), so
  period_start/duration_days stay NULL; value_semantics carries the meaning.
- Quarter derivation (Q4 = annual - 3Q ytd) and TTM are v2: only raw column
  semantics are stored here, never derived facts.

Cell rules:

- source_value_text keeps the cell text verbatim; amount_text is the canonical
  Decimal string (commas/whitespace stripped, plain notation). Empty/blank
  cells keep the row with amount NULL - never coerced to zero.
- Unparseable amounts, duplicate account keys, and unknown/missing currency
  units are collected as explicit errors (NormalizedReport.errors, recorded in
  the l1a_normalization_run detail); rows are never silently dropped.
- account_id '-표준계정코드 미사용-' becomes NULL source_account_id;
  account_nm/account_detail are preserved verbatim as reported.
- currency unit multipliers: 원=1, 천원=1000, 백만원=1000000. Unknown units
  keep the raw unit text with multiplier NULL + a collected error.

Structural problems (missing 'list' key, non-list 'list', non-dict rows,
missing/inconsistent rcept_no/bsns_year/reprt_code/corp_code across rows,
unknown reprt_code, missing sj_div, corp_code not matching the request) raise
FinancialNormalizeError; the raw file stays preserved and the service records
l1a_normalization_run outcome='error'. A structurally valid envelope with zero
rows returns None (the service records outcome='no_data').
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, cast

from mystock.db.ingestion.dart.client import DartError
from mystock.domain.identifiers import ReportCode, ValueSemantics

logger = logging.getLogger(__name__)

NORMALIZER_FINANCIALS = "financials.v1"

REPORT_CODES: frozenset[str] = frozenset({"11013", "11012", "11014", "11011"})
ANNUAL_REPORT_CODE = "11011"
NO_STANDARD_ACCOUNT_ID = "-표준계정코드 미사용-"

UNIT_MULTIPLIERS: dict[str, int] = {"원": 1, "천원": 1_000, "백만원": 1_000_000}

# BS columns are point-in-time; IS/CIS/CF/SCE columns are durations.
_INSTANT_STATEMENTS = frozenset({"BS"})
_DURATION_STATEMENTS = frozenset({"IS", "CIS", "CF", "SCE"})

# The five amount cells of one list[] row, in canonical column order.
_AMOUNT_COLUMNS: tuple[str, ...] = (
    "thstrm_amount",
    "thstrm_add_amount",
    "frmtrm_amount",
    "frmtrm_add_amount",
    "bfefrmtrm_amount",
)
# Fiscal-year offset of each column relative to bsns_year.
_COLUMN_YEAR_OFFSET: dict[str, int] = {
    "thstrm_amount": 0,
    "thstrm_add_amount": 0,
    "frmtrm_amount": -1,
    "frmtrm_add_amount": -1,
    "bfefrmtrm_amount": -2,
}

# Interim report_code -> which quarter end its current period closes at
# (11012 half-year closes at the Q2 end). Annual reports are absent: their
# current period IS the fiscal year end and keeps the bare year label.
_INTERIM_QUARTER: dict[str, int] = {"11013": 1, "11012": 2, "11014": 3}


def _period_label(
    column: str, *, year: int, statement_kind: str, report_code: str
) -> str:
    """Fiscal-period label for one (statement, column) of one report.

    The fnlttSinglAcntAll payload carries no dates, so the label encodes what
    the column header means: annual reports and all instant comparatives use
    the bare fiscal-year label; interim current columns (and interim duration
    comparatives) name their quarter so the compute layer can resolve a real
    end date instead of collapsing every interim instant onto the fiscal
    year end (which made one filing's Q1 balance collide with another's
    annual balance at the same resolved period_end).
    """
    label_year = year + _COLUMN_YEAR_OFFSET[column]
    quarter = _INTERIM_QUARTER.get(report_code)
    if quarter is None:
        return str(label_year)
    if statement_kind in _INSTANT_STATEMENTS and _COLUMN_YEAR_OFFSET[column] != 0:
        return str(label_year)  # interim BS comparatives are prior fiscal-year ends
    return f"{label_year}-Q{quarter}"

_CELL_STRIP_RE = re.compile(r"[\s,]+")


class FinancialNormalizeError(DartError):
    """A fnlttSinglAcntAll body with vendor status 000 could not be normalized.

    The raw bytes are already preserved by the caller; the service records
    l1a_normalization_run outcome='error' and the raw file is never deleted.
    """


@dataclass(frozen=True)
class ReportPeriodData:
    """One l1b_report_period row: one column of one statement within the filing."""

    statement_kind: str  # sj_div: BS | IS | CIS | CF | SCE | ...
    source_column: str  # thstrm_amount | thstrm_add_amount | frmtrm_amount | ...
    period_role: str  # current | comparative
    value_semantics: ValueSemantics
    period_start: str | None  # always None in v1 (needs XBRL contexts)
    period_end: str  # fiscal-year label, e.g. "2025" (see module docstring)
    duration_days: int | None  # always None in v1


@dataclass(frozen=True)
class AccountValueData:
    """One l1b_account_value row: one account's cell under one report column."""

    statement_kind: str  # + source_column identify the owning l1b_report_period
    source_column: str
    row_ordinal: int  # ord field (positional fallback) within the statement
    source_account_id: str | None  # None for '-표준계정코드 미사용-'
    account_name: str  # account_nm as reported
    account_detail: str | None  # account_detail as reported
    source_value_text: str | None  # verbatim cell text
    amount_text: str | None  # canonical Decimal string; None for empty/unparseable
    currency: str | None  # raw unit text, e.g. "천원"
    unit_multiplier: int | None  # 원=1, 천원=1000, 백만원=1000000


@dataclass(frozen=True)
class NormalizedReport:
    """Parsed batch for one fnlttSinglAcntAll response (one filing)."""

    receipt_no: str  # rcept_no
    business_year: str  # bsns_year label
    report_code: ReportCode
    corp_code: str
    periods: tuple[ReportPeriodData, ...]
    values: tuple[AccountValueData, ...]
    errors: tuple[str, ...]  # explicit row-level problems; rows never dropped silently


def _value_semantics(statement_kind: str, source_column: str, report_code: str) -> ValueSemantics:
    if statement_kind in _INSTANT_STATEMENTS:
        return "instant"
    if statement_kind not in _DURATION_STATEMENTS:
        return "unknown"  # unrecognized sj_div: stored, but semantics not guessed
    if source_column.endswith("_add_amount"):
        return "ytd"
    return "annual" if report_code == ANNUAL_REPORT_CODE else "quarter"


def _column_role(source_column: str) -> str:
    return "current" if source_column.startswith("thstrm") else "comparative"


def _required_text(row: Mapping[str, Any], field: str, *, index: int) -> str:
    value = row.get(field)
    if not isinstance(value, str) or not value.strip():
        raise FinancialNormalizeError(f"list[{index}]: missing or blank {field!r}")
    return value.strip()


def _row_ordinal(
    row: Mapping[str, Any], fallback: int, *, label: str, errors: list[str]
) -> int:
    """DART ord field as int; explicitly report a malformed positional fallback."""
    raw = row.get("ord")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return fallback
    try:
        return int(str(raw).strip())
    except ValueError:
        errors.append(f"invalid_ordinal:{label}:{raw!r}")
        return fallback


def _cell_text(
    row: Mapping[str, Any], column: str, *, label: str, errors: list[str]
) -> str | None:
    """Verbatim cell text; non-string cells are coerced with an explicit error."""
    value = row.get(column)
    if value is None:
        return None
    if isinstance(value, str):
        return value
    errors.append(f"non_text_cell:{label}:{column}:{value!r}")
    return str(value)


def _has_nonblank_value(row: Mapping[str, Any], column: str) -> bool:
    value = row.get(column)
    if value is None:
        return False
    return bool(value.strip()) if isinstance(value, str) else True


def _original_text(
    row: Mapping[str, Any], field: str, *, label: str, errors: list[str]
) -> str | None:
    """Preserve a reported text field verbatim; flag non-text coercion."""
    value = row.get(field)
    if value is None:
        return None
    if isinstance(value, str):
        return value
    errors.append(f"non_text_field:{label}:{field}:{value!r}")
    return str(value)


def _parse_amount(raw: str | None, *, label: str, column: str, errors: list[str]) -> str | None:
    """Canonical Decimal string; None for empty cells; unparseable -> error + None."""
    if raw is None:
        return None
    cleaned = _CELL_STRIP_RE.sub("", raw)
    if not cleaned:
        return None
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        errors.append(f"unparseable_amount:{label}:{column}:{raw!r}")
        return None
    if not value.is_finite():
        errors.append(f"unparseable_amount:{label}:{column}:{raw!r}")
        return None
    return format(value, "f")


def _currency_and_multiplier(
    row: Mapping[str, Any], *, label: str, has_amount: bool, errors: list[str]
) -> tuple[str | None, int | None]:
    raw_unit = row.get("currency")
    unit = raw_unit.strip() if isinstance(raw_unit, str) else ""
    if not unit:
        if has_amount:
            errors.append(f"missing_currency_unit:{label}")
        return None, None
    multiplier = UNIT_MULTIPLIERS.get(unit)
    if multiplier is None:
        errors.append(f"unknown_currency_unit:{label}:{unit!r}")
    return unit, multiplier


def normalize_fnltt_singl_acnt_all(
    body: bytes, *, expected_corp_code: str | None = None
) -> NormalizedReport | None:
    """Parse one fnlttSinglAcntAll response body into a normalized batch.

    Returns None for a structurally valid envelope with an empty ``list``
    (vendor status 000 but zero rows: the service records no_data). Raises
    FinancialNormalizeError on structural problems. ``expected_corp_code``
    guards against a response that does not match the request.
    """
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FinancialNormalizeError(f"response body is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise FinancialNormalizeError("response body is not a JSON object")
    if "list" not in data:
        raise FinancialNormalizeError("response body has no 'list' key")
    rows = data["list"]
    if not isinstance(rows, list):
        raise FinancialNormalizeError("response 'list' is not an array")
    if not rows:
        return None
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise FinancialNormalizeError(f"list[{index}] is not an object")

    receipt_no = _required_text(rows[0], "rcept_no", index=0)
    business_year = _required_text(rows[0], "bsns_year", index=0)
    report_code = _required_text(rows[0], "reprt_code", index=0)
    corp_code = _required_text(rows[0], "corp_code", index=0)
    if report_code not in REPORT_CODES:
        raise FinancialNormalizeError(
            f"unknown reprt_code {report_code!r}: expected one of {sorted(REPORT_CODES)}"
        )
    if not (len(business_year) == 4 and business_year.isdigit()):
        raise FinancialNormalizeError(f"bsns_year {business_year!r} is not a 4-digit year label")
    if expected_corp_code is not None and corp_code != expected_corp_code:
        raise FinancialNormalizeError(
            f"response corp_code {corp_code!r} does not match the request {expected_corp_code!r}"
        )
    identity = {
        "rcept_no": receipt_no,
        "bsns_year": business_year,
        "reprt_code": report_code,
        "corp_code": corp_code,
    }
    for index, row in enumerate(rows):
        for field, expected in identity.items():
            actual = row.get(field)
            actual_text = actual.strip() if isinstance(actual, str) else ""
            if actual_text != expected:
                raise FinancialNormalizeError(
                    f"inconsistent {field} at list[{index}]: {actual_text!r} != {expected!r}"
                )

    errors: list[str] = []
    statements: dict[str, list[Mapping[str, Any]]] = {}
    for index, row in enumerate(rows):
        sj_div_raw = row.get("sj_div")
        sj_div = sj_div_raw.strip() if isinstance(sj_div_raw, str) else ""
        if not sj_div:
            raise FinancialNormalizeError(f"list[{index}]: missing or blank 'sj_div'")
        statements.setdefault(sj_div, []).append(row)

    year = int(business_year)
    periods: list[ReportPeriodData] = []
    values: list[AccountValueData] = []
    for sj_div, statement_rows in statements.items():
        # Materialize every amount column present in the response, including
        # an all-empty column. An explicit empty cell is source information and
        # must survive as l1b_account_value.amount_text=NULL; only a wholly absent
        # JSON field is not fabricated.
        active_columns = [
            column
            for column in _AMOUNT_COLUMNS
            if any(column in row for row in statement_rows)
        ]
        for column in active_columns:
            periods.append(
                ReportPeriodData(
                    statement_kind=sj_div,
                    source_column=column,
                    period_role=_column_role(column),
                    value_semantics=_value_semantics(sj_div, column, report_code),
                    period_start=None,
                    period_end=_period_label(
                        column,
                        year=year,
                        statement_kind=sj_div,
                        report_code=report_code,
                    ),
                    duration_days=None,
                )
            )
        seen_accounts: dict[tuple[str | None, str, str | None], list[int]] = {}
        for position, row in enumerate(statement_rows, start=1):
            row_label = f"{sj_div}:row{position}"
            account_name_text = _original_text(
                row, "account_nm", label=row_label, errors=errors
            )
            account_name = account_name_text if account_name_text is not None else ""
            normalized_account_name = account_name.strip()
            if not normalized_account_name:
                errors.append(f"blank_account_nm:{sj_div}:row{position}")
            account_id_raw = row.get("account_id")
            if account_id_raw is not None and not isinstance(account_id_raw, str):
                errors.append(f"non_text_field:{row_label}:account_id:{account_id_raw!r}")
            account_id_text = (
                account_id_raw.strip() if isinstance(account_id_raw, str) else ""
            )
            source_account_id = (
                None if account_id_text in ("", NO_STANDARD_ACCOUNT_ID) else account_id_text
            )
            account_detail = _original_text(
                row, "account_detail", label=row_label, errors=errors
            )
            label = f"{sj_div}:{normalized_account_name or f'row{position}'}"
            ordinal = _row_ordinal(row, position, label=label, errors=errors)
            duplicate_name = normalized_account_name if source_account_id is None else ""
            duplicate_detail = account_detail.strip() if account_detail is not None else None
            seen_accounts.setdefault(
                (source_account_id, duplicate_name, duplicate_detail), []
            ).append(ordinal)
            has_amount = any(
                _has_nonblank_value(row, column) for column in active_columns
            )
            currency, multiplier = _currency_and_multiplier(
                row, label=label, has_amount=has_amount, errors=errors
            )
            for column in active_columns:
                cell = _cell_text(row, column, label=label, errors=errors)
                values.append(
                    AccountValueData(
                        statement_kind=sj_div,
                        source_column=column,
                        row_ordinal=ordinal,
                        source_account_id=source_account_id,
                        account_name=account_name,
                        account_detail=account_detail,
                        source_value_text=cell,
                        amount_text=_parse_amount(
                            cell, label=label, column=column, errors=errors
                        ),
                        currency=currency,
                        unit_multiplier=multiplier,
                    )
                )
        for (dup_id, dup_name, _dup_detail), ordinals in seen_accounts.items():
            if len(ordinals) > 1:
                errors.append(
                    f"duplicate_account:{sj_div}:{dup_name or dup_id or '(blank)'}"
                    f":ordinals={ordinals}"
                )

    if errors:
        logger.warning(
            "fnlttSinglAcntAll %s/%s: %d collected row errors",
            corp_code,
            receipt_no,
            len(errors),
        )
    return NormalizedReport(
        receipt_no=receipt_no,
        business_year=business_year,
        report_code=cast(ReportCode, report_code),
        corp_code=corp_code,
        periods=tuple(periods),
        values=tuple(values),
        errors=tuple(errors),
    )
