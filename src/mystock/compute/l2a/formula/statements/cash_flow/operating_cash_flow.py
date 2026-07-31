"""Operating cash flow level (영업활동현금흐름, latest annual, statement currency).

Note the deliberate name collision: "operating_cash_flow" is BOTH a canonical
metric (the input term) and this indicator's code (the pass-through level).
The level is not a ratio - the value is the reported amount, may be negative,
and carries the observation's currency as its unit.
"""

from mystock.compute.definitions import CashLevelDefinition

DEFINITION = CashLevelDefinition(code="operating_cash_flow", metric="operating_cash_flow")

compute = DEFINITION.compute
