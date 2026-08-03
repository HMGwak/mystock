"""Pure domain rules shared by the financial data pipeline."""

from mystock.domain.amounts import Quantity, canonical_decimal

__all__ = ["Quantity", "canonical_decimal"]

