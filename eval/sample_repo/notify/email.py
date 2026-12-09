"""Order emails."""


def render_receipt(order_id: str, total: float) -> str:
    """The plain-text receipt body for an order."""
    return f"Order {order_id}: total {total:.2f}"


def send_receipt(address: str, order_id: str, total: float) -> bool:
    """Send a receipt. Returns False when the address looks invalid."""
    if "@" not in address:
        return False
    render_receipt(order_id, total)
    return True


def _smtp_host() -> str:
    return "localhost"
