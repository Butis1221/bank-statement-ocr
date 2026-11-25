"""Bank adapter contract (Adapter Pattern).

Each bank describes its layout and rules here; the table parser, validators and
exporters stay bank-agnostic and only see the standard Transaction model.
Pixel values are for a 300 DPI render and are scaled for other DPIs.
"""
import re
from datetime import date


class BankAdapter:
    name = 'generic'
    display_name = 'Generic'
    # 'anchors': rows found from date/txn/time signals (works on OCR boxes and text boxes)
    # 'ruled'  : text-layer PDF with a ruled grid, cells read directly (adapter.parse_ruled)
    strategy = 'anchors'
    # Excel columns: (field, header). field is a Transaction attribute or 'extra.<key>'
    export_columns = [
        ('stt', 'STT'), ('booking_date', 'Ngày GD'), ('booking_time', 'Giờ GD'), ('value_date', 'Ngày HL'),
        ('txn_id', 'Số GD'), ('description', 'Diễn giải'), ('debit', 'Số tiền rút'),
        ('credit', 'Số tiền gửi'), ('balance', 'Số dư'),
    ]

    # --- text patterns
    header_re = re.compile(r'Description|Balance|Booking')          # table header row (page 1)
    totals_label_re = re.compile(r'phat ?sinh|Total ?recorded', re.I)
    ending_label_re = re.compile(r'cuoi ?k|Ending ?balance', re.I)
    opening_label_re = re.compile(r'dau ?k|Opening ?balance', re.I)
    account_label_re = re.compile(r'tai ?khoan|Account ?no', re.I)
    holder_label_re = re.compile(r'khach ?hang|Account ?holder', re.I)
    currency_label_re = re.compile(r'tien ?te|Currency', re.I)
    txn_id_re = re.compile(r'[A-Z]{2}[\dO]{5}[A-Za-z0-9]{5}')

    # --- column geometry, relative to the right edge of the balance column
    # numbers are right-aligned; a number whose right edge is to the right of
    # (balance_right - debit_credit_split) is in the credit column
    balance_band = 120
    debit_credit_split = 372
    cell_offsets = {'debit': (-700, -440), 'credit': (-440, -222), 'balance': (-222, 45)}
    txn_col_width = 280     # from the right edge of the date column to the description column
    amount_min_x = 900      # amounts start at least this far right of the date column

    @classmethod
    def detect(cls, first_page_text: str) -> bool:
        return False

    def account_from_transactions(self, txs, header_digits=None):
        """Bank-specific fallback when the header account number is unreadable."""
        return None

    def txn_id_date_ok(self, txn_id: str, booking: date | None, value: date | None) -> bool | None:
        """True/False if the bank encodes the date in the transaction id; None if unknown."""
        return None
