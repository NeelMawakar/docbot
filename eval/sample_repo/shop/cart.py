"""A shopping cart."""
from billing.pricing import total_with_tax


class Cart:
    def __init__(self, country: str = "US"):
        self.country = country
        self._items: list[tuple[str, float, int]] = []

    def add_item(self, sku: str, price: float, quantity: int = 1) -> None:
        """Add `quantity` units of a product."""
        self._items.append((sku, price, quantity))

    def checkout_total(self) -> float:
        """Total of all items including tax."""
        subtotal = sum(price * qty for _, price, qty in self._items)
        return total_with_tax(subtotal, self.country)

    def _clear(self) -> None:
        self._items.clear()


def empty_cart(country: str = "US") -> Cart:
    return Cart(country)
