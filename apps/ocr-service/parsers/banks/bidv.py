"""BIDV "SAO KÊ TÀI KHOẢN TIỀN GỬI KHÁCH HÀNG / ACCOUNT STATEMENT" (mẫu CT001/KH, BC03a).

Ruled table, text-layer PDF. Columns:
STT | Ngày giao dịch (+ giờ) | Ngày hiệu lực | Mã giao dịch | Phát sinh nợ | Phát sinh có |
Số dư | Số chứng từ (SEQ No.) | Mã GDV | Mã CN | Diễn giải
Amounts carry two decimals ("3,078,011.00"). Special rows: Số dư đầu kỳ, Cộng phát
sinh, Số dư cuối kỳ.
"""
import re
from datetime import datetime

from .base import BankAdapter
from .generic import parse_date, scaled

AMOUNT = re.compile(r'^-?\d{1,3}(,\d{3})*(\.\d{1,2})?$')


def parse_amount(s):
    """'3,078,011.00' -> (3078011, ok). VND has no minor unit, a non-zero fraction is flagged; a foreign
    currency account is kept in cents (see models.Money)."""
    s = (s or '').replace(' ', '')
    if not s:
        return None, True
    if not AMOUNT.match(s):
        return None, False
    whole, _, frac = s.lstrip('-').replace(',', '').partition('.')
    return scaled(whole, frac)


class BidvAdapter(BankAdapter):
    name = 'bidv'
    display_name = 'BIDV'
    strategy = 'ruled'      # text-layer PDF with a ruled grid -> parsers/ruled_table.py

    # columns as they appear on the statement (field, Excel header)
    export_columns = [
        ('stt', 'STT'), ('booking_date', 'Ngày giao dịch'), ('booking_time', 'Giờ GD'),
        ('value_date', 'Ngày hiệu lực'), ('extra.trans_code', 'Mã giao dịch'),
        ('debit', 'Phát sinh nợ'), ('credit', 'Phát sinh có'), ('balance', 'Số dư'),
        ('txn_id', 'Số chứng từ (SEQ No.)'), ('extra.teller', 'Mã GDV'), ('extra.branch', 'Mã CN'),
        ('description', 'Diễn giải'),
    ]
    HEADER_KEYS = [('stt', 'STT'), ('booking', 'Ngày giao'), ('value', 'hiệu lực'), ('code', 'Mã giao'),
                   ('debit', 'Phát sinh nợ'), ('credit', 'Phát sinh có'), ('balance', 'Số dư'),
                   ('seq', 'chứng'), ('teller', 'GDV'), ('branch', 'Mã CN'), ('desc', 'Diễn giải')]

    @classmethod
    def detect(cls, first_page_text: str) -> bool:
        t = first_page_text.upper()
        return ('ĐẦU TƯ VÀ PHÁT TRIỂN' in t or 'INVESTMENT AND DEVELOPMENT' in t or 'BIDV' in t) \
            and ('SAO KÊ' in t or 'ACCOUNT STATEMENT' in t)

    # ------------------------------------------------------------------ parsing
    def parse_ruled(self, path, password=None):
        from parsers.ruled_table import read_tables, value_right_of, page_text

        txt = page_text(path, 0, password)
        header = {}
        m = re.search(r'From Date:\s*(\d{2}/\d{2}/\d{4}).*?To Date:\s*(\d{2}/\d{2}/\d{4})', txt, re.S)
        if m:
            header['period_from'] = datetime.strptime(m.group(1), '%d/%m/%Y').date()
            header['period_to'] = datetime.strptime(m.group(2), '%d/%m/%Y').date()
        m = re.search(r'Account No:\s*(\d{6,20})', txt)
        if m:
            header['account_no_ocr'] = m.group(1)
        m = re.search(r'Currency:\s*([A-Z]{3})', txt)
        if m:
            header['currency'] = m.group(1)
        holder = value_right_of(path, 'Account name:', 'Loại tiền', password=password, height=20)
        if holder:
            header['holder'] = holder

        cols = None
        records, footer = [], {}
        for page, texts, boxes in read_tables(path, password):
            joined = ' '.join(texts)
            if 'STT' in texts[0] and 'Diễn giải' in joined:
                cols = {}
                for key, needle in self.HEADER_KEYS:
                    for j, t in enumerate(texts):
                        if needle in t and j not in cols.values():
                            cols[key] = j
                            break
                continue
            if cols is None:
                continue
            first = texts[0]
            cell = lambda k: texts[cols[k]] if k in cols and cols[k] < len(texts) else ''
            if 'đầu kỳ' in first or 'Opening' in first:
                v, ok = parse_amount(cell('balance'))
                header['opening_ocr'] = cell('balance')
                header['opening_ocr_value'] = v
                header['opening_ocr_fmt_ok'] = ok and v is not None
                continue
            if 'Cộng phát sinh' in first or 'Total Amount' in first:
                footer['total_debit'] = parse_amount(cell('debit'))[0]
                footer['total_credit'] = parse_amount(cell('credit'))[0]
                continue
            if 'cuối kỳ' in first or 'Closing' in first:
                footer['ending_balance'] = parse_amount(cell('balance'))[0]
                continue
            if not first.strip().isdigit():
                continue
            # the date cell may hold date and time on one or two lines, letter-spaced, or in another date format
            dt = cell('booking')
            dts = re.sub(r'\s+', '', dt)
            booking = parse_date(dt) or parse_date(dts)
            tm = re.search(r'(\d{1,2}:\d{2}(?::\d{2})?)(?!\d)', re.sub(r'(\d{4})(\d{1,2}:)', r'\1 \2', dts))
            value = parse_date(cell('value')) or parse_date(re.sub(r'\s+', '', cell('value')))
            deb, deb_ok = parse_amount(cell('debit'))
            cre, cre_ok = parse_amount(cell('credit'))
            bal, bal_ok = parse_amount(cell('balance'))
            records.append({
                'page': page, 'stt_printed': int(first),
                'booking_date': booking, 'time': tm.group(1).zfill(8) if tm and tm.group(1).count(':') == 2 else (tm.group(1) if tm else None),
                'value_date': value,
                'debit': deb or None, 'credit': cre or None, 'balance': bal,
                'amount_ok': {'debit': deb_ok, 'credit': cre_ok, 'balance': bal_ok},
                'raw': {'debit': cell('debit'), 'credit': cell('credit'), 'balance': cell('balance')},
                'txn_id': cell('seq'), 'description': cell('desc'),
                'extra': {'trans_code': cell('code'), 'teller': cell('teller'), 'branch': cell('branch')},
                'bboxes': {name: boxes[cols[k]] for name, k in
                           (('booking_date', 'booking'), ('time', 'booking'), ('value_date', 'value'),
                            ('debit', 'debit'), ('credit', 'credit'), ('balance', 'balance'),
                            ('txn_id', 'seq'), ('description', 'desc'))
                           if k in cols and cols[k] < len(boxes) and boxes[cols[k]]},
            })
        return {'header': header, 'records': records, 'footer': footer}
