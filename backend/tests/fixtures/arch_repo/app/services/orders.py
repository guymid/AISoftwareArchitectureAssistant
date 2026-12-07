from app.domain.order import Order
from app.repositories.orders import SqlOrderRepository


class OrderService:
    def __init__(self) -> None:
        self.repo = SqlOrderRepository()

    def get(self, order_id: int) -> Order:
        return self.repo.load(order_id)
