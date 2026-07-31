"""Revenue year-over-year growth (매출액, annual).

YoY growth = (current annual flow - prior annual flow) / prior annual flow.
The prior-year lookup window and duration-compatibility rule live in
compute/terms.py (GrowthDefinition); this module only wires the metric.
"""

from mystock.compute.definitions import GrowthDefinition

DEFINITION = GrowthDefinition(code="revenue_year_over_year_growth", metric="revenue")

compute = DEFINITION.compute
