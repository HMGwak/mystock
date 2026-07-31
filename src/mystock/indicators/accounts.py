"""Account mapping layer: resolve DART account rows to canonical metrics.

Pure functions/classes only - no DB, network, or clock access. Facts are passed
in and resolutions are returned; nothing here knows where facts came from.

Resolution priority (per plan todo 10):
  1. ``statement_kind`` (sj_div) + ``source_account_id`` (standard IFRS id,
     e.g. ``ifrs-full_Assets``) - highest confidence, taxonomy-driven.
  2. ``statement_kind`` + explicit Korean alias (``account_nm`` spellings such
     as ``자산총계`` / ``자산 총계``) from the versioned alias table.
  3. No match, or multiple facts competing for one metric in the same
     statement context -> explicit unresolved with a reason_code. The first
     row is NEVER picked arbitrarily.

No fuzzy string matching: aliases are exact (after surrounding-whitespace
strip). New spellings must be added explicitly and ACCOUNT_MAP_VERSION bumped.

Sector: l1b_corporation_profile.industry_code is a KSIC code; divisions 64-66
(finance/insurance) classify as ``financial``. v1 uses the same map for both
sectors - a dedicated financial map set is a planned placeholder; the sector
label drives not_applicable judgments downstream (todos 11/12/15).
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, get_args

from mystock.domain.facts import FinancialFact
from mystock.storage.naming_registry import (
    CANONICAL_REGISTRY,
    DEFAULT_MAPPING_DB_PATH,
    load_registry,
)

ACCOUNT_MAP_VERSION: Final = "1"

# Frozen fallback mirror of mapping.db canonical_metric (see
# storage/naming_registry.py); AccountResolver construction loads the
# registry and asserts it equals this fallback.
CANONICAL_REGISTRY_FALLBACK: Final = CANONICAL_REGISTRY

CanonicalMetric = Literal[
    "total_assets",
    "total_liabilities",
    "total_equity",
    "current_assets",
    "current_liabilities",
    "non_current_assets",
    "non_current_liabilities",
    "revenue",
    "operating_profit",
    "net_income",
    "gross_profit",
    "operating_cash_flow",
    "purchase_of_property_plant_and_equipment",
    "finance_costs",
    "shares_outstanding",
]

CANONICAL_METRICS: Final[tuple[CanonicalMetric, ...]] = get_args(CanonicalMetric)

Sector = Literal["financial", "non_financial"]

# KSIC divisions 64 (금융업), 65 (보험 및 연금업), 66 (금융·보험 보조업).
FINANCIAL_KSIC_DIVISIONS: Final = frozenset({"64", "65", "66"})

ResolutionStatus = Literal["resolved", "unresolved"]
MatchedBy = Literal["standard_id", "alias"]
UnresolvedReason = Literal[
    "missing_account_identifiers",  # no usable account id AND no usable name
    "no_matching_account",  # neither standard id nor alias matched
    "duplicate_candidates",  # >1 fact claimed the same metric in one context
]

# Priority 1: (sj_div, standard account id) -> metric.
# DART uses the IFRS full taxonomy (ifrs-full_*) plus DART-specific elements
# (dart_*) for aggregates IFRS does not define, e.g. 영업이익.
STANDARD_ID_ENTRIES: Final[tuple[tuple[str, str, CanonicalMetric], ...]] = (
    ("BS", "ifrs-full_Assets", "total_assets"),
    ("BS", "ifrs-full_Liabilities", "total_liabilities"),
    ("BS", "ifrs-full_Equity", "total_equity"),
    ("BS", "ifrs-full_CurrentAssets", "current_assets"),
    ("BS", "ifrs-full_CurrentLiabilities", "current_liabilities"),
    ("BS", "ifrs-full_NoncurrentAssets", "non_current_assets"),
    ("BS", "ifrs-full_NoncurrentLiabilities", "non_current_liabilities"),
    ("IS", "ifrs-full_Revenue", "revenue"),
    ("IS", "dart_OperatingIncomeLoss", "operating_profit"),
    ("IS", "ifrs-full_ProfitLoss", "net_income"),
    ("IS", "ifrs-full_GrossProfit", "gross_profit"),
    # Finance costs are the closest standard element to interest expense.
    ("IS", "ifrs-full_FinanceCosts", "finance_costs"),
    ("CIS", "ifrs-full_ProfitLoss", "net_income"),
    ("CF", "ifrs-full_CashFlowsFromUsedInOperatingActivities", "operating_cash_flow"),
    (
        "CF",
        "ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
        "purchase_of_property_plant_and_equipment",
    ),
)

# Priority 2: (sj_div, exact account_nm spelling) -> metric.
ALIAS_ENTRIES: Final[tuple[tuple[str, str, CanonicalMetric], ...]] = (
    ("BS", "자산총계", "total_assets"),
    ("BS", "자산 총계", "total_assets"),
    ("BS", "부채총계", "total_liabilities"),
    ("BS", "부채 총계", "total_liabilities"),
    ("BS", "자본총계", "total_equity"),
    ("BS", "자본 총계", "total_equity"),
    ("BS", "유동자산", "current_assets"),
    ("BS", "유동부채", "current_liabilities"),
    ("BS", "비유동자산", "non_current_assets"),
    ("BS", "비유동부채", "non_current_liabilities"),
    ("IS", "매출액", "revenue"),
    ("IS", "영업수익", "revenue"),
    ("IS", "영업이익", "operating_profit"),
    ("IS", "영업이익(손실)", "operating_profit"),
    ("IS", "당기순이익", "net_income"),
    ("IS", "당기순이익(손실)", "net_income"),
    ("IS", "매출총이익", "gross_profit"),
    ("IS", "매출총이익(손실)", "gross_profit"),
    ("IS", "이자비용", "finance_costs"),
    ("CIS", "당기순이익", "net_income"),
    ("CIS", "당기순이익(손실)", "net_income"),
    ("CF", "영업활동현금흐름", "operating_cash_flow"),
    ("CF", "영업활동 현금흐름", "operating_cash_flow"),
    ("CF", "영업활동으로 인한 현금흐름", "operating_cash_flow"),
    ("CF", "유형자산의 취득", "purchase_of_property_plant_and_equipment"),
    ("CF", "유형자산 취득", "purchase_of_property_plant_and_equipment"),
)


def classify_sector(industry_code: str | None) -> Sector:
    """KSIC industry_code -> sector. Divisions 64-66 are financial."""
    if not industry_code:
        return "non_financial"
    code = industry_code.strip()
    return "financial" if code[:2] in FINANCIAL_KSIC_DIVISIONS else "non_financial"


@dataclass(frozen=True)
class AccountResolution:
    """Outcome of resolving one fact against the account map.

    ``metric``/``matched_by`` are set iff status == "resolved"; ``reason_code``
    is set iff status == "unresolved". Unresolved facts are never silently
    dropped - the caller sees every fact exactly once.
    """

    fact: FinancialFact
    status: ResolutionStatus
    metric: CanonicalMetric | None
    matched_by: MatchedBy | None
    reason_code: UnresolvedReason | None


class AccountResolver:
    """Versioned resolver. Instances are immutable after construction.

    Construction loads the canonical_metric registry from mapping.db
    (bootstrap-creating it from the frozen fallback when missing) and
    REJECTS any standard-id/alias entry targeting an unregistered code:
    the registry is the only source of canonical names.
    """

    version: Final = ACCOUNT_MAP_VERSION

    def __init__(
        self,
        standard_id_entries: tuple[tuple[str, str, CanonicalMetric], ...] = STANDARD_ID_ENTRIES,
        alias_entries: tuple[tuple[str, str, CanonicalMetric], ...] = ALIAS_ENTRIES,
        mapping_db_path: Path = DEFAULT_MAPPING_DB_PATH,
    ) -> None:
        # load_registry bootstrap-creates mapping.db from the frozen fallback
        # when missing and asserts the table equals the fallback.
        registered = frozenset(row.code for row in load_registry(mapping_db_path))
        self._standard_ids = self._build_table(standard_id_entries, "standard id", registered)
        self._aliases = self._build_table(alias_entries, "alias", registered)

    @staticmethod
    def _build_table(
        entries: tuple[tuple[str, str, CanonicalMetric], ...],
        kind: str,
        registered: frozenset[str],
    ) -> dict[tuple[str, str], CanonicalMetric]:
        table: dict[tuple[str, str], CanonicalMetric] = {}
        for sj_div, key, metric in entries:
            if metric not in registered:
                raise ValueError(
                    f"{kind} entry for {(sj_div, key)!r} targets unregistered "
                    f"canonical metric {metric!r}"
                )
            table_key = (sj_div, key)
            if table_key in table:
                raise ValueError(
                    f"duplicate {kind} entry for {table_key!r}: "
                    f"{table[table_key]!r} vs {metric!r}"
                )
            table[table_key] = metric
        return table

    def _candidate(self, fact: FinancialFact) -> tuple[CanonicalMetric, MatchedBy] | None:
        account_id = fact.source_account_id
        if account_id:
            metric = self._standard_ids.get((fact.statement_kind, account_id.strip()))
            if metric is not None:
                return metric, "standard_id"
        name = fact.account_name
        if name:
            metric = self._aliases.get((fact.statement_kind, name.strip()))
            if metric is not None:
                return metric, "alias"
        return None

    def resolve(
        self, facts: list[FinancialFact] | tuple[FinancialFact, ...]
    ) -> list[AccountResolution]:
        """Resolve each fact; duplicates within one statement context lose.

        A context is (corporation, filing, statement, period role, period end):
        the current and comparative 자산총계 rows of one BS are distinct
        contexts, but two rows both claiming BS assets for the same period
        are ambiguous and BOTH are marked unresolved (duplicate_candidates).
        """
        matched: list[tuple[CanonicalMetric, MatchedBy] | None] = [
            self._candidate(fact) for fact in facts
        ]
        claimants: dict[tuple[object, ...], int] = {}
        for fact, candidate in zip(facts, matched, strict=True):
            if candidate is None:
                continue
            key = (
                fact.corporation_id,
                fact.receipt_no,
                fact.statement_kind,
                fact.period_role,
                fact.period_end,
                candidate[0],
            )
            claimants[key] = claimants.get(key, 0) + 1

        resolutions: list[AccountResolution] = []
        for fact, candidate in zip(facts, matched, strict=True):
            if candidate is None:
                has_id = bool(fact.source_account_id and fact.source_account_id.strip())
                has_name = bool(fact.account_name and fact.account_name.strip())
                reason: UnresolvedReason = (
                    "no_matching_account" if (has_id or has_name) else "missing_account_identifiers"
                )
                resolutions.append(AccountResolution(fact, "unresolved", None, None, reason))
                continue
            metric, matched_by = candidate
            key = (
                fact.corporation_id,
                fact.receipt_no,
                fact.statement_kind,
                fact.period_role,
                fact.period_end,
                metric,
            )
            if claimants[key] > 1:
                resolutions.append(
                    AccountResolution(fact, "unresolved", None, None, "duplicate_candidates")
                )
            else:
                resolutions.append(AccountResolution(fact, "resolved", metric, matched_by, None))
        return resolutions

    def resolve_metrics(
        self, facts: list[FinancialFact] | tuple[FinancialFact, ...]
    ) -> dict[CanonicalMetric, FinancialFact]:
        """Convenience: resolved metric -> fact (unresolved facts excluded)."""
        return {
            resolution.metric: resolution.fact
            for resolution in self.resolve(facts)
            if resolution.status == "resolved" and resolution.metric is not None
        }
