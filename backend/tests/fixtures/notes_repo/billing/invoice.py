"""Invoices for completed orders."""

from dataclasses import dataclass
from datetime import date

VAT_RATE = 0.21


@dataclass
class Invoice:
    number: str
    net: float
    vat: float

    @property
    def gross(self) -> float:
        return round(self.net + self.vat, 2)


class InvoiceService:
    def __init__(self) -> None:
        self._sequence = 0

    def issue(self, order_total: float, today: date) -> Invoice:
        self._sequence += 1
        number = f"INV-{today.year}-{self._sequence:05d}"
        return Invoice(number, order_total, round(order_total * VAT_RATE, 2))
