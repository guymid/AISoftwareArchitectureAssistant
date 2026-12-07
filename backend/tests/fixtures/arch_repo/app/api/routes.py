from fastapi import APIRouter

from app.services.orders import OrderService

router = APIRouter()
API_VERSION = "v1"


@router.get("/orders/{order_id}")
def get_order(order_id: int) -> dict:
    return OrderService().get(order_id).to_dict()
