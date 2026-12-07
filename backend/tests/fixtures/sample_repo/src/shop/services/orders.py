from shop.repositories.orders import OrderRepository

MAX_ITEMS = 50
DISCOUNT_RATE = 0.1
CURRENCY = "EUR"


class OrderService:
    """Business rules for placing orders."""

    def __init__(self, repo: OrderRepository):
        self.repo = repo

    def place_order(self, customer_id: int, items: list) -> dict:
        if len(items) > MAX_ITEMS:
            raise ValueError("too many items")
        total = calculate_total(items)
        return self.repo.add({"customer_id": customer_id, "total": total})


def calculate_total(items: list) -> float:
    """Sum item prices and apply the discount."""
    subtotal = sum(i["price"] for i in items)
    return round(subtotal * (1 - DISCOUNT_RATE), 2)
