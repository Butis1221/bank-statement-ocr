"""Adapter registry. To add a bank: write parsers/banks/<bank>.py and register it here."""
from .base import BankAdapter
from .bidv import BidvAdapter
from .sacombank import SacombankAdapter

ADAPTERS = [SacombankAdapter, BidvAdapter]


def detect_adapter(first_page_text: str, forced: str | None = None) -> BankAdapter:
    if forced:
        for a in ADAPTERS:
            if a.name == forced:
                return a()
        raise ValueError(f'Unknown bank adapter: {forced}')
    for a in ADAPTERS:
        if a.detect(first_page_text):
            return a()
    raise ValueError('Không nhận diện được ngân hàng của sao kê (chưa có adapter).')
