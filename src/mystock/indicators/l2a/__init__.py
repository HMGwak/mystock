"""Statements-layer (L2a) indicator modules: one pure calculator per indicator.

Every module exposes DEFINITION (code, layer, required input terms with
period semantics) and compute(context) -> IndicatorResult. Modules are pure:
no DB, network, clock, or file IO - the compute engine supplies the
IndicatorContext, they return the result. Shared term-resolution semantics
live in indicators/terms.py and are never duplicated here.
"""
