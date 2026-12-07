from fastapi import FastAPI

from shop.repositories.orders import OrderRepository
from shop.services.orders import OrderService

app = FastAPI()


@app.post("/orders")
def create_order(payload: dict):
    service = OrderService(OrderRepository(session=None))
    return service.place_order(payload["customer_id"], payload["items"])
