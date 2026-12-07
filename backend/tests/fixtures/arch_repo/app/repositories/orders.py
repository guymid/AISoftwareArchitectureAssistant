from app.api.routes import API_VERSION
from app.domain.order import Order, OrderRepositoryPort


class SqlOrderRepository(OrderRepositoryPort):
    def load(self, order_id: int) -> Order:
        return Order(order_id, source=API_VERSION)
