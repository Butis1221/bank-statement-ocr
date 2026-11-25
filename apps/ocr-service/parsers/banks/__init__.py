"""Adapter registry. To add a bank: write parsers/banks/<bank>.py and register it here."""
from .base import BankAdapter
from .bidv import BidvAdapter
from .generic import GenericRuledAdapter
from .sacombank import SacombankAdapter

ADAPTERS = [SacombankAdapter, BidvAdapter]


def detect_adapter(first_page_text: str, forced: str | None = None) -> BankAdapter:
    if forced:
        for a in ADAPTERS + [GenericRuledAdapter]:
            if a.name == forced:
                return a()
        raise ValueError(f'Unknown bank adapter: {forced}')
    for a in ADAPTERS:
        if a.detect(first_page_text):
            return a()
    # unknown bank: read a ruled text-layer table by its column names
    return GenericRuledAdapter()
