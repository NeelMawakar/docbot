"""Tax and discount rules."""

TAX_RATES = {"US": 0.07, "DE": 0.19}


def tax_rate(country: str) -> float:
    """The tax rate for a country, 0.0 when unknown."""
    return TAX_RATES.get(country, 0.0)


def apply_discount(amount: float, percent: float) -> float:
    """Reduce `amount` by `percent` percent."""
    return amount * (1 - percent / 100)


def total_with_tax(amount: float, country: str) -> float:
    return round(amount * (1 + tax_rate(country)), 2)


def _round_cents(value: float) -> float:
    return round(value, 2)
