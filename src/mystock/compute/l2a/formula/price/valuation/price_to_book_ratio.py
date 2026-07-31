"""Price-to-book = 최신 시총 / 최신 instant 자본총계.

Latest market cap / latest annual (or instant) denominator - CURRENT
point-in-time only. Market-cap selection and the valuation denominator policy
(zero OR negative -> missing) live in compute/terms.py
(ValuationDefinition); this module only wires the denominator term.
"""

from mystock.compute.definitions import ValuationDefinition
from mystock.compute.terms import Term

DEFINITION = ValuationDefinition(
    code="price_to_book_ratio", denominator=Term("total_equity", "instant_current")
)

compute = DEFINITION.compute
