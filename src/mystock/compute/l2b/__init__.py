"""L2b indicator modules: second-order / non-L1b-derived indicators.

L2b is reserved for indicators whose inputs are NOT (only) L1b facts — for
example second-order derivatives of L2a results, cross-sectional ranks, or
external series outside the L1b store. Same module contract as L2a:
DEFINITION + pure compute(context).

v1 ships no L2b modules: all current indicators (including price_to_*) read
L1b and live under compute/l2a/formula/.
"""
