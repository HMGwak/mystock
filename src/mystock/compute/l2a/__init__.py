"""L2a: first-order indicators derived from L1b facts.

Layout (category packages under statements/ and price/):

  statements/profitability|solvency|efficiency|growth|cash_flow|quality
  price/valuation

Each leaf module exposes DEFINITION + pure compute(context). Shared term
semantics live in compute/terms.py. Callers import leaf modules by their
full path (see compute/catalog.py and the tests) - this package has no
re-exports.
"""
