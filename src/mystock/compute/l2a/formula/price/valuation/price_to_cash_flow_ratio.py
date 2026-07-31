"""Price-to-cash-flow = 최신 시총 / 최근 annual 영업CF.

Latest market cap / latest annual (or instant) denominator - CURRENT
point-in-time only. Market-cap selection and the valuation denominator policy
(zero OR negative -> missing) live in compute/terms.py
(ValuationDefinition); this module only wires the denominator term.
"""

from mystock.compute.definitions import ValuationDefinition
from mystock.compute.terms import Term

DEFINITION = ValuationDefinition(
    code="price_to_cash_flow_ratio", denominator=Term("operating_cash_flow", "flow_annual")
)

compute = DEFINITION.compute
