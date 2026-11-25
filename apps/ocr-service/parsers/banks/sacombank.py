"""Sacombank "SO PHU TK TIEN GUI KHONG KY HAN / ACCOUNT STATEMENT" layout.

Columns: STT | Ngay GD (+ gio) | Ngay HL | So GD | Dien giai | So tien rut | So tien gui | So du
Transaction ids look like FT26182KB1B4: 2 letters + YY + day-of-year + 5 chars.
Interest rows use "<account>-<YYYYMMDD>" instead.
"""
import re
from datetime import date, datetime

from .base import BankAdapter


class SacombankAdapter(BankAdapter):
    name = 'sacombank'
    display_name = 'Sacombank'

    @classmethod
    def detect(cls, first_page_text: str) -> bool:
        t = first_page_text.upper().replace(' ', '')
        return 'SACOMBANK' in t or 'SACOMBANK' in t.replace('Ả', 'A')

    def account_from_transactions(self, txs, header_digits=None):
        """The interest row repeats the full account number ("CHI LAI TK TIEN GUI <acct>",
        txn id "<acct>-YYYYMMDD"). Use it when a stamp hides the header; accept it only if
        it agrees with whatever digits the header OCR did read."""
        for t in reversed(txs):
            m = re.search(r'TK TIEN GUI (\d{9,14})', t.description) or re.match(r'^(\d{9,14})-\d{8}$', t.txn_id)
            if m:
                acct = m.group(1)
                if not header_digits or acct.endswith(header_digits[-4:]):
                    return acct
        return None

    def txn_id_date_ok(self, txn_id, booking, value):
        if not txn_id:
            return None
        m = re.match(r'^[A-Z]{2}(\d{2})(\d{3})', txn_id)
        if m:
            codes = set()
            for d in (booking, value):
                if d:
                    codes.add((d.strftime('%y'), d.timetuple().tm_yday))
            return (m.group(1), int(m.group(2))) in codes if codes else None
        m = re.match(r'^\d{9,14}-(\d{8})$', txn_id)
        if m:
            try:
                d = datetime.strptime(m.group(1), '%Y%m%d').date()
            except ValueError:
                return False
            return d in (booking, value)
        return False
