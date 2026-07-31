"""Asset turnover = 매출액 / 평균자산 (Piotroski 자산회전율 개선 항목이 재사용).

Pure calculator: the compute engine feeds an IndicatorContext in, this module
returns the IndicatorResult. Term-resolution semantics (period selection,
averaging, zero/missing policy) live in indicators/terms.py.
"""

from mystock.indicators.terms import RatioDefinition, Term

DEFINITION = RatioDefinition(
    code="asset_turnover_ratio",
    numerator=Term("revenue", "flow_annual"),
    denominator=Term("total_assets", "instant_average"),
)

compute = DEFINITION.compute
