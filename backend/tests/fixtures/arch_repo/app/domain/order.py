from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class Order:
    id: int
    source: str = ""

    def to_dict(self) -> dict:
        return {"id": self.id, "source": self.source}


class OrderRepositoryPort(ABC):
    @abstractmethod
    def load(self, order_id: int) -> Order: ...
