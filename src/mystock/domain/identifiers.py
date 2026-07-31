"""Typed identifiers and shared literal domains.

NewTypes are zero-cost int wrappers: at runtime they are plain ints, but static
typing prevents mixing e.g. a CorporationId with a SecurityId. Literal types
enumerate the closed vocabularies shared across layers.
"""

from typing import Literal, NewType

CorporationId = NewType("CorporationId", int)
SecurityId = NewType("SecurityId", int)
RawFileId = NewType("RawFileId", int)
NormalizationRunId = NewType("NormalizationRunId", int)
ComputeRunId = NewType("ComputeRunId", int)

# DART reprt_code: 1분기 / 반기 / 3분기 / 사업보고서(annual).
ReportCode = Literal["11013", "11012", "11014", "11011"]

# Consolidated (연결재무제표) vs separate (별도재무제표); never mixed within a report.
StatementScope = Literal["CFS", "OFS"]

# Upstream data providers; used for quota accounting and raw-file provenance.
SourceName = Literal["dart", "market"]

# Semantics of a reported value's time window (thstrm vs thstrm_add_amount etc.).
ValueSemantics = Literal["instant", "quarter", "ytd", "annual", "unknown"]

# Indicator computation outcomes; missing data is never coerced to zero.
IndicatorStatus = Literal["ok", "missing", "not_applicable", "invalid_input"]
