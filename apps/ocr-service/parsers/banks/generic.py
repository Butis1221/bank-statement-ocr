"""Fallback for banks without a dedicated adapter: text-layer PDF with a ruled table.

Columns are recognised from the header row by name (Vietnamese or English), so the
statement's column order does not matter. Used only when no specific adapter matches.
"""
import re
import unicodedata
from datetime import datetime

from .base import BankAdapter


def plain(s):
    s = unicodedata.normalize('NFD', str(s or '')).replace('đ', 'd').replace('Đ', 'D')
    s = s.encode('ascii', 'ignore').decode().upper()
    return ' '.join(re.sub(r'[^A-Z0-9]+', ' ', s).split())


# (key, phrases) — longest/most specific phrases first; matched as whole words
COLUMN_PHRASES = [
    ('value', ['NGAY HIEU LUC', 'VALUE DATE', 'EFD DATE', 'EFFECTIVE DATE', 'NGAY HL']),
    ('booking', ['NGAY GIAO DICH', 'NGAY GD', 'TRANS DATE', 'TRANSACTION DATE', 'NGAY THUC HIEN', 'POSTING DATE']),
    ('debit', ['PHAT SINH NO', 'SO TIEN RUT', 'GHI NO', 'DEBIT', 'WITHDRAWAL', 'RUT RA', 'TIEN RA', 'CHI']),
    ('credit', ['PHAT SINH CO', 'SO TIEN GUI', 'GHI CO', 'CREDIT', 'DEPOSIT', 'GUI VAO', 'TIEN VAO', 'THU']),
    ('balance', ['SO DU', 'BALANCE']),
    ('desc', ['DIEN GIAI', 'NOI DUNG', 'DESCRIPTION', 'DETAILS', 'MO TA', 'REMARK']),
    ('seq', ['SO CHUNG TU', 'SO THAM CHIEU', 'SO GIAO DICH', 'SO GD', 'SEQ', 'REFERENCE', 'REF NO', 'TXN ID',
             'TRANSACTION ID', 'MA GIAO DICH']),
    ('stt', ['STT', 'SO TT', 'NO']),
    ('date', ['NGAY', 'DATE']),
]


def classify_header(cells):
    """cells -> {key: column index}; None if the row does not look like a transactions header."""
    found = {}
    padded = [' ' + plain(c) + ' ' for c in cells]
    for key, phrases in COLUMN_PHRASES:
        for ph in phrases:                      # most specific phrase first
            hit = next((j for j, p in enumerate(padded) if j not in found.values() and f' {ph} ' in p), None)
            if hit is None and len(ph) >= 6:    # narrow header cells may lose their spaces ("SOCHUNGTU")
                hit = next((j for j, p in enumerate(padded) if j not in found.values()
                            and ph.replace(' ', '') in p.replace(' ', '')), None)
            if hit is not None:
                found[key] = hit
                break
    if 'date' in found and 'booking' not in found:
        found['booking'] = found.pop('date')
    have_amount = ('debit' in found and 'credit' in found)
    if have_amount and 'desc' in found and ('booking' in found or 'value' in found):
        return found
    return None


def parse_amount(s):
    s = (s or '').strip().replace(' ', '')
    if not s or s in ('-', '0'):
        return (0 if s == '0' else None), True
    neg = s.startswith('-') or (s.startswith('(') and s.endswith(')'))
    s = s.strip('-()')
    if re.fullmatch(r'\d{1,3}(,\d{3})*(\.\d+)?', s):
        whole, _, frac = s.replace(',', '').partition('.')
    elif re.fullmatch(r'\d{1,3}(\.\d{3})*(,\d+)?', s):
        whole, _, frac = s.replace('.', '').partition(',')
    elif re.fullmatch(r'\d+([.,]\d+)?', s):
        whole, _, frac = re.split(r'[.,]', s)[0], '', ''
    else:
        return None, False
    v = int(whole)
    return (-v if neg else v), (frac.strip('0') == '')


def parse_date(s):
    s = s or ''
    for rx, fmt in ((r'\d{2}/\d{2}/\d{4}', '%d/%m/%Y'), (r'\d{2}-\d{2}-\d{4}', '%d-%m-%Y'),
                    (r'\d{2}\.\d{2}\.\d{4}', '%d.%m.%Y'), (r'\d{4}-\d{2}-\d{2}', '%Y-%m-%d')):
        m = re.search(rx, s)
        if m:
            try:
                return datetime.strptime(m.group(0), fmt).strftime('%d/%m/%Y')
            except ValueError:
                return None
    return None


class GenericRuledAdapter(BankAdapter):
    name = 'generic'
    display_name = 'Ngân hàng khác (tự nhận diện cột)'
    strategy = 'ruled'
    export_columns = [
        ('stt', 'STT'), ('booking_date', 'Ngày giao dịch'), ('booking_time', 'Giờ GD'),
        ('value_date', 'Ngày hiệu lực'), ('txn_id', 'Số GD / chứng từ'), ('debit', 'Rút / Nợ'),
        ('credit', 'Gửi / Có'), ('balance', 'Số dư'), ('description', 'Diễn giải'),
    ]

    @classmethod
    def detect(cls, first_page_text):
        return True   # last resort; only used when no specific adapter matches

    def parse_ruled(self, path, password=None):
        from parsers.ruled_table import page_text, read_tables

        txt = page_text(path, 0, password)
        t_plain = plain(txt)
        header = {}
        m = re.search(r'(?:TU NGAY|FROM DATE|FROM)\D{0,20}(\d{2} \d{2} \d{4})\D{0,40}?(?:DEN NGAY|TO DATE|TO)\D{0,20}(\d{2} \d{2} \d{4})', t_plain)
        if m:
            header['period_from'] = datetime.strptime(m.group(1), '%d %m %Y').date()
            header['period_to'] = datetime.strptime(m.group(2), '%d %m %Y').date()
        m = re.search(r'(?:SO TAI KHOAN|ACCOUNT NO|ACCOUNT NUMBER)\D{0,15}(\d{6,20})', t_plain)
        if m:
            header['account_no_ocr'] = m.group(1)
        m = re.search(r'(?:LOAI TIEN TE|CURRENCY|LOAI TIEN)\W{0,5}([A-Z]{3})\b', t_plain)
        if m:
            header['currency'] = m.group(1)

        cols, records, footer = None, [], {}
        auto_stt = 0
        for page, texts, boxes in read_tables(path, password):
            h = classify_header(texts)
            if h:
                cols = h
                continue
            if cols is None:
                continue
            cell = lambda k: texts[cols[k]] if k in cols and cols[k] < len(texts) else ''
            label = plain(' '.join(texts[:3]))
            if 'DAU KY' in label or 'OPENING' in label:
                v, ok = parse_amount(cell('balance') or next((x for x in texts if parse_amount(x)[0]), ''))
                header.update(opening_ocr=cell('balance'), opening_ocr_value=v, opening_ocr_fmt_ok=ok and v is not None)
                continue
            if 'CONG PHAT SINH' in label or 'TOTAL' in label or label.startswith('TONG'):
                footer['total_debit'] = parse_amount(cell('debit'))[0]
                footer['total_credit'] = parse_amount(cell('credit'))[0]
                continue
            if 'CUOI KY' in label or 'CLOSING' in label:
                footer['ending_balance'] = parse_amount(cell('balance'))[0]
                continue
            bdate = parse_date(cell('booking')) if 'booking' in cols else None
            vdate = parse_date(cell('value')) if 'value' in cols else None
            if not (bdate or vdate):
                continue   # not a transaction row
            deb, deb_ok = parse_amount(cell('debit'))
            cre, cre_ok = parse_amount(cell('credit'))
            bal, bal_ok = parse_amount(cell('balance'))
            auto_stt += 1
            stt = cell('stt').strip()
            tm = re.search(r'(\d{2}:\d{2}(?::\d{2})?)', cell('booking'))
            records.append({
                'page': page, 'stt_printed': int(stt) if stt.isdigit() else auto_stt,
                'booking_date': bdate, 'time': tm.group(1) if tm else None, 'value_date': vdate,
                'debit': deb or None, 'credit': cre or None, 'balance': bal,
                'amount_ok': {'debit': deb_ok, 'credit': cre_ok, 'balance': bal_ok},
                'raw': {'debit': cell('debit'), 'credit': cell('credit'), 'balance': cell('balance')},
                'txn_id': cell('seq'), 'description': cell('desc'), 'extra': {},
                'bboxes': {name: boxes[cols[k]] for name, k in
                           (('booking_date', 'booking'), ('time', 'booking'), ('value_date', 'value'),
                            ('debit', 'debit'), ('credit', 'credit'), ('balance', 'balance'),
                            ('txn_id', 'seq'), ('description', 'desc'))
                           if k in cols and cols[k] < len(boxes) and boxes[cols[k]]},
            })
        if not records:
            raise ValueError('Chưa đọc được bố cục sao kê này (không tìm thấy bảng giao dịch có tiêu đề Ngày / Nợ / Có / '
                             'Diễn giải). Gửi file mẫu để bổ sung adapter cho ngân hàng này.')
        return {'header': header, 'records': records, 'footer': footer}
