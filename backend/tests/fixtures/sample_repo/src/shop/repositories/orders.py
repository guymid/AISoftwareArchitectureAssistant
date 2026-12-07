from .base import BaseRepository


class OrderRepository(BaseRepository):
    """Persistence for orders."""

    def find_by_customer(self, customer_id: int):
        return self.session.query("Order").filter_by(customer_id=customer_id).all()
