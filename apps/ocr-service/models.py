"""Standard data structures shared by every bank adapter, validator and exporter."""
from __future__ import annotations

from datetime import date
from typing import Literal, Optional

from pydantic import BaseModel, Field

Status = Literal['OK', 'FIXED', 'REVIEW', 'CONFIRMED']
CellName = Literal['booking_date', 'value_date', 'time', 'txn_id', 'description', 'debit', 'credit', 'balance']


class Money:
    """Amounts are whole numbers of the currency's smallest unit. VND has none below the đồng (decimals 0);
    a USD / EUR statement is kept in cents (decimals 2), so every balance check stays exact integer
    arithmetic. Set per statement by the pipeline (one statement per process) and by corrections."""
    decimals = 0


def money_text(v):
    """An amount for a note or a check: "1,234,567" or, with cents, "1,234.56"."""
    if v is None:
        return ''
    d = Money.decimals
    return f'{v:,}' if not d else f'{v / 10 ** d:,.{d}f}'


def money_out(v, decimals):
    """An amount as it goes to Excel / the screen: units of the currency, not of its smallest unit."""
    return v if v is None or not decimals else v / 10 ** decimals


class CellBox(BaseModel):
    """Pixel box of a cell on the rendered page (at Settings.render_dpi)."""
    page: int
    x0: int
    y0: int
    x1: int
    y1: int


class Transaction(BaseModel):
    stt: int
    page: int
    booking_date: Optional[date] = None
    booking_time: Optional[str] = None
    value_date: Optional[date] = None
    txn_id: str = ''
    description: str = ''
    debit: Optional[int] = None
    credit: Optional[int] = None
    balance: Optional[int] = None

    status: Status = 'OK'
    review_cells: list[str] = Field(default_factory=list)   # cells a human must check
    fixed_cells: list[str] = Field(default_factory=list)    # cells corrected by the 2nd OCR pass
    confirmed_cells: list[str] = Field(default_factory=list)  # cells confirmed by a human
    suggestions: dict[str, Optional[int]] = Field(default_factory=dict)  # proposed value per review cell
    notes: list[str] = Field(default_factory=list)
    ocr_raw: dict = Field(default_factory=dict)              # first-pass readings, kept for audit
    confidence: dict[str, float] = Field(default_factory=dict)
    cells: dict[str, CellBox] = Field(default_factory=dict)  # where each cell is on the page
    stt_printed: Optional[int] = None                        # STT as read on the page (may be None)
    extra: dict[str, str] = Field(default_factory=dict)      # bank-specific columns (e.g. BIDV Mã GDV)


class Check(BaseModel):
    name: str
    ok: bool
    detail: str = ''


class Reconciliation(BaseModel):
    opening_balance: Optional[int] = None
    opening_source: str = ''
    opening_printed_ocr: Optional[str] = None
    total_debit: int = 0
    total_credit: int = 0
    total_debit_printed: Optional[int] = None
    total_credit_printed: Optional[int] = None
    closing_balance: Optional[int] = None
    closing_printed: Optional[int] = None
    checks: list[Check] = Field(default_factory=list)


class StatementResult(BaseModel):
    bank: str
    account_no: Optional[str] = None
    account_holder: Optional[str] = None
    currency: Optional[str] = None
    period_from: Optional[date] = None
    period_to: Optional[date] = None
    source_type: Literal['text', 'scan', 'mixed'] = 'scan'
    pages: int = 0
    engine: str = ''
    transactions: list[Transaction] = Field(default_factory=list)
    reconciliation: Reconciliation = Field(default_factory=Reconciliation)
    timings: dict[str, float] = Field(default_factory=dict)
    columns: list[tuple[str, str]] = Field(default_factory=list)  # Excel/UI columns, from the bank adapter
    decimals: int = 0     # amounts are in units of 10^-decimals of the currency (2: cents of a USD statement)

    @property
    def review_count(self) -> int:
        return sum(1 for t in self.transactions if t.status == 'REVIEW')
