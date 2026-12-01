"""Fallback for banks without a dedicated adapter: text-layer PDF with a ruled table.

Columns are recognised from the header row by name (Vietnamese or English), so the
statement's column order does not matter. Used only when no specific adapter matches.
"""
import re
import unicodedata
from datetime import datetime
from functools import lru_cache

from models import Money

from .base import BankAdapter


def plain(s):
    s = unicodedata.normalize('NFD', str(s or '').replace('đ', 'd').replace('Đ', 'D'))
    s = s.encode('ascii', 'ignore').decode().upper()
    return ' '.join(re.sub(r'[^A-Z0-9]+', ' ', s).split())


OCR_LETTER = {'0': 'O', '1': 'I', '4': 'A', '5': 'S', '6': 'O', '8': 'B'}


def ocr_letters(s):
    """OCR reads accented letters as digits ("Số" -> "S6"): a digit right after a letter, not followed by
    another digit, is that letter. Numbers ("thang 05", "2026") are left alone."""
    return re.sub(r'(?<=[A-Z])[014568](?![0-9])', lambda m: OCR_LETTER[m.group(0)], s)


def title_plain(s):
    return ocr_letters(plain(s))


def flat(s):
    """Upper case, no accents, no spaces, punctuation kept: for labels that OCR glued together
    ("S6taikhoan/AccountNo:0071000123456" -> "SOTAIKHOAN/ACCOUNTNO:0071000123456")."""
    s = unicodedata.normalize('NFD', str(s or '').replace('đ', 'd').replace('Đ', 'D'))
    s = re.sub(r'\s+', '', s.encode('ascii', 'ignore').decode().upper())
    return ocr_letters(s)


def near(pat, text, k):
    """True if some part of `text` is within `k` edits of `pat` (OCR slips: "Gurivao" ~ "GUIVAO")."""
    prev = list(range(len(pat) + 1))             # Sellers: a match may start anywhere in text
    m = len(pat)
    for ch in text:
        cur = [0]
        for i in range(1, m + 1):
            cur.append(min(prev[i - 1] + (pat[i - 1] != ch), prev[i] + 1, cur[i - 1] + 1))
        if cur[m] <= k:
            return True
        prev = cur
    return False


# (key, phrases), most specific first; matched as whole words on the plain (no accents, upper case) title.
# Short words ("Nợ", "Có", "Thu", "Chi", "Ngày"...) count only at the start of a short title, so
# "Nội dung chi tiết" is a description, not a "Chi" (debit) column.
COLUMN_PHRASES = [
    ('value', ['NGAY HIEU LUC', 'VALUE DATE', 'EFFECTIVE DATE', 'EFD DATE', 'NGAY GIA TRI', 'NGAY HL']),
    ('booking', ['NGAY GIAO DICH', 'TRANSACTION DATE', 'NGAY THUC HIEN', 'NGAY HACH TOAN', 'POSTING DATE',
                 'BOOKING DATE', 'TRANS DATE', 'TXN DATE', 'NGAY GHI SO', 'NGAY GD', 'BOOKING']),
    ('debit', ['PHAT SINH NO', 'SO TIEN GHI NO', 'SO TIEN RUT', 'SO TIEN CHI', 'GHI NO', 'DEBIT', 'WITHDRAWALS',
               'WITHDRAWAL', 'RUT RA', 'TIEN RA', 'CHI RA', 'CHI', 'NO', 'DR']),
    ('credit', ['PHAT SINH CO', 'SO TIEN GHI CO', 'SO TIEN GUI', 'SO TIEN THU', 'GHI CO', 'CREDIT', 'DEPOSITS',
                'DEPOSIT', 'GUI VAO', 'TIEN VAO', 'THU VAO', 'THU', 'CO', 'CR']),
    ('balance', ['SO DU', 'BALANCE']),
    ('desc', ['TRANSACTIONS IN DETAIL', 'DIEN GIAI', 'NOI DUNG', 'DESCRIPTION', 'DETAILS', 'DETAIL', 'MO TA',
              'REMARKS', 'REMARK', 'NARRATIVE', 'PARTICULARS', 'CONTENT']),
    ('amount', ['SO TIEN GIAO DICH', 'TRANSACTION AMOUNT', 'SO TIEN', 'AMOUNT', 'PHAT SINH']),
    ('seq', ['SO CHUNG TU', 'SO THAM CHIEU', 'SO GIAO DICH', 'MA GIAO DICH', 'TRANSACTION ID', 'TRANSACTION NO',
             'REFERENCE NO', 'SO BUT TOAN', 'REFERENCE', 'REF NO', 'SEQ NO', 'TXN ID', 'DOC NO', 'SO GD', 'SO CT',
             'MA GD', 'TRACE', 'SEQ', 'REF']),
    ('stt', ['SO TT', 'STT', 'NO']),
    ('party', ['TAI KHOAN DOI UNG', 'NGAN HANG DOI TAC', 'NH DOI TAC', 'TEN DOI UNG', 'DOI UNG', 'DOI TAC',
               'NGUOI HUONG', 'NGUOI CHUYEN', 'BENEFICIARY', 'REMITTER', 'COUNTERPARTY', 'PARTNER']),
    ('other', ['LOAI GIAO DICH', 'TRANSACTION TYPE', 'KENH GIAO DICH', 'PHI GIAO DICH', 'CHI NHANH', 'MA GDV',
               'MA CN', 'TELLER', 'BRANCH', 'CHANNEL', 'FEE']),
    ('date', ['NGAY', 'DATE']),
]
EXTRA_KEYS = {'party', 'other'}                 # known columns that go to Excel as they are
SHORT = {'NO', 'CO', 'THU', 'CHI', 'DR', 'CR', 'REF', 'SEQ', 'NGAY', 'DATE', 'STT', 'BOOKING', 'DETAIL'}
GENERIC_KEYS = {'amount', 'date'}       # a more specific key in the same title wins
DATE_KEYS = ('booking', 'value', 'date')


def column_key(title, fuzzy=False):
    """Best (key, score) for one column title, or (None, 0)."""
    return column_match(title, fuzzy)[:2]


@lru_cache(maxsize=8192)
def column_match(title, fuzzy=False):
    """Best (key, score, phrase) for one column title, or (None, 0, None). Tolerates what OCR does to
    titles: lost spaces ("Ghino"), accents read as digits ("S6 du"), with `fuzzy` one wrong letter in six."""
    p = title_plain(title)
    words = p.split()
    padded = f' {p} '
    q = p.replace(' ', '')
    best = (None, 0, None)
    for key, phrases in COLUMN_PHRASES:
        for ph in phrases:
            n = len(ph.split())
            pq = ph.replace(' ', '')
            slip = 0
            if f' {ph} ' in padded:
                if ph in SHORT and not (p.startswith(ph + ' ') or p == ph or len(words) <= n + 1):
                    continue
            elif ph in SHORT or len(pq) < 4:
                continue
            elif pq in q:
                pass
            elif fuzzy and len(pq) >= 6 and near(pq, q, len(pq) // 6):
                slip = 12                       # a near match never beats an exact one ("Phát sinh có" is not "... nợ")
            else:
                continue
            score = n * 10 + len(ph) - (5 if key in GENERIC_KEYS else 0) - slip
            if score > best[1]:
                best = (key, score, ph)
            if not slip:
                break                           # this key's most specific phrase (keep looking after a near match)
    return best


def resolve_keys(titles):
    """Column titles (left to right) -> [key or None], one column per key; ambiguous titles are settled
    by the other titles of the header."""
    found = [column_match(t, True) for t in titles]
    keys = [None if k in EXTRA_KEYS else k for k, _, _ in found]
    # a bare "Nợ"/"No." (plain "NO") is the debit column only when a bare "Có" stands next to it and no
    # other title says debit; otherwise it is the row number ("STT No.", OCR "LIS No.")
    bare_no = [i for i, (k, _, ph) in enumerate(found) if k == 'debit' and ph == 'NO']
    strong_debit = any(k == 'debit' and ph != 'NO' for k, _, ph in found)
    co = [i for i, (k, _, ph) in enumerate(found) if k == 'credit' and ph == 'CO']
    for i in bare_no:
        keys[i] = 'stt'
    if bare_no and co and not strong_debit:
        left = [i for i in bare_no if i < co[0]]
        keys[left[-1] if left else bare_no[-1]] = 'debit'
    out, seen = [], set()
    for k in keys:
        if k == 'date':
            k = next((d for d in ('booking', 'value') if d not in seen and d not in keys), None)
        elif k == 'booking' and 'booking' in seen and 'value' not in keys:
            k = 'value'
        if k in seen:
            k = None
        if k:
            seen.add(k)
        out.append(k)
    if {'debit', 'credit', 'amount'} <= seen:
        out = [None if k == 'amount' else k for k in out]
    return out


def table_ok(keys):
    ks = set(k for k in keys if k)
    return (bool(ks & {'booking', 'value'}) and ({'debit', 'credit'} <= ks or 'amount' in ks)
            and bool(ks & {'balance', 'desc'}))


def classify_header(cells):
    """cells -> {key: column index}; None if the row does not look like a transactions header."""
    keys = resolve_keys(cells)
    if not table_ok(keys) or not ({'debit', 'credit'} <= set(keys) and 'desc' in keys):
        return None
    return {k: j for j, k in enumerate(keys) if k}


# rows that are not transactions (matched on flat() text, so glued OCR text still matches)
OPENING_RE = re.compile(r'SODUDAU|DAUKY|OPENINGBALANCE|BEGINNINGBALANCE|BROUGHTFORWARD|SODUMANGSANG|PRIORSTATEMENT')
CLOSING_RE = re.compile(r'SODUCUOI|CUOIKY|CLOSINGBALANCE|ENDINGBALANCE|CARRIEDFORWARD|SODUCHUYENSANG')
TOTALS_RE = re.compile(r'CONGPHATSINH|TONGPHATSINH|TONGCONG|TONGSOTIEN|TOTAL|^(CONG|TONG)(?!TY)')
TOTAL_DEBIT_RE = re.compile(r'TONG(SOTIEN)?(GHI)?NO|TONG(SOTIEN)?RUT|TONGCHI|TOTALDEBIT|TOTALWITHDRAWAL')
TOTAL_CREDIT_RE = re.compile(r'TONG(SOTIEN)?(GHI)?CO(?!NG)|TONG(SOTIEN)?GUI|TONGTHU|TOTALCREDIT|TOTALDEPOSIT')
HOLDER_RE = re.compile(r'TENTAIKHOAN|TENKHACHHANG|CHUTAIKHOAN|ACCOUNTNAME|ACCOUNTHOLDER|CUSTOMERNAME')

# Vietnamese banks, to name the bank of a statement no adapter knows (searched above the table only).
# Order matters where names share words (Sài Gòn Hà Nội / Sài Gòn Công Thương before Sài Gòn).
BANK_NAMES = [
    ('Vietcombank', ['VIETCOMBANK', 'NGOAI THUONG VIET NAM', 'FOREIGN TRADE OF VIETNAM']),
    ('VietinBank', ['VIETINBANK', 'CONG THUONG VIET NAM', 'INDUSTRY AND TRADE']),
    ('Agribank', ['AGRIBANK', 'NONG NGHIEP VA PHAT TRIEN NONG THON']),
    ('BIDV', ['BIDV', 'DAU TU VA PHAT TRIEN VIET NAM', 'INVESTMENT AND DEVELOPMENT']),
    ('Sacombank', ['SACOMBANK', 'SAI GON THUONG TIN']),
    ('Techcombank', ['TECHCOMBANK', 'KY THUONG VIET NAM']),
    ('MB', ['MBBANK', 'MB BANK', 'TMCP QUAN DOI', 'MILITARY COMMERCIAL']),
    ('ACB', ['TMCP A CHAU', 'ASIA COMMERCIAL BANK', 'ACB']),
    ('VPBank', ['VPBANK', 'VIET NAM THINH VUONG']),
    ('TPBank', ['TPBANK', 'TMCP TIEN PHONG']),
    ('HDBank', ['HDBANK', 'PHAT TRIEN THANH PHO HO CHI MINH', 'PHAT TRIEN TP HO CHI MINH']),
    ('VIB', ['TMCP QUOC TE VIET NAM', 'VIB']),
    ('SHB', ['TMCP SAI GON HA NOI', 'SHB']),
    ('Saigonbank', ['SAIGONBANK', 'SAI GON CONG THUONG']),
    ('SeABank', ['SEABANK', 'TMCP DONG NAM A']),
    ('OCB', ['TMCP PHUONG DONG', 'OCB']),
    ('MSB', ['TMCP HANG HAI', 'MSB']),
    ('Eximbank', ['EXIMBANK', 'XUAT NHAP KHAU VIET NAM']),
    ('LPBank', ['LPBANK', 'LOC PHAT VIET NAM', 'LIENVIETPOSTBANK', 'BUU DIEN LIEN VIET']),
    ('Nam A Bank', ['NAM A BANK', 'TMCP NAM A']),
    ('Bac A Bank', ['BAC A BANK', 'TMCP BAC A']),
    ('PVcomBank', ['PVCOMBANK', 'TMCP DAI CHUNG']),
    ('KienlongBank', ['KIENLONGBANK', 'TMCP KIEN LONG']),
    ('ABBANK', ['ABBANK', 'TMCP AN BINH']),
    ('VietABank', ['VIETABANK', 'TMCP VIET A']),
    ('NCB', ['TMCP QUOC DAN', 'NCB']),
    ('SCB', ['TMCP SAI GON', 'SCB']),
    ('BaoViet Bank', ['BAOVIET BANK', 'BAOVIETBANK', 'TMCP BAO VIET']),
    ('Vietbank', ['VIETBANK', 'VIET NAM THUONG TIN']),
    ('Shinhan Bank', ['SHINHAN']), ('HSBC', ['HSBC']), ('Standard Chartered', ['STANDARD CHARTERED']),
    ('UOB', ['UOB']), ('Woori Bank', ['WOORI']), ('Citibank', ['CITIBANK']), ('Cake', ['CAKE BY VPBANK']),
    ('Timo', ['TIMO']), ('Public Bank', ['PUBLIC BANK']), ('Hong Leong Bank', ['HONG LEONG']),
]


def bank_name(text):
    p = f' {title_plain(text)} '
    q = p.replace(' ', '')
    for name, phrases in BANK_NAMES:
        for ph in phrases:
            if f' {ph} ' in p or (len(ph.replace(' ', '')) >= 7 and ph.replace(' ', '') in q):
                return name
    return None


DATE_TEXT = r'\d{1,2}[/.-]\d{1,2}[/.-]\d{4}'


def header_info(text):
    """Period, account number, currency and holder from the lines above the table (any bank)."""
    header = {}
    for line in text.split('\n'):
        f = flat(line)
        if 'account_no_ocr' not in header:
            m = re.search(r'(?:TAIKHOAN|ACCOUNTNO|ACCOUNTNUMBER|SOTK|STK)[^0-9]{0,25}?(\d{6,20})(?![\d/.-])', f)
            if m:
                header['account_no_ocr'] = m.group(1)
        if 'currency' not in header:
            m = re.search(r'(?:LOAITIEN(?:TE)?|DONVITIEN(?:TE)?|CURRENCY|TIENTE)[^A-Z]{0,5}(?:CURRENCY[^A-Z]{0,5})?'
                          r'(VND|USD|EUR|JPY|GBP|AUD|SGD|CNY|KRW|THB|HKD|CAD|CHF)', f)
            if m:
                header['currency'] = m.group(1)
        if 'holder' not in header and HOLDER_RE.search(f) and ':' in line:
            header['holder'] = line.rsplit(':', 1)[1].strip() or None
        if 'period_from' not in header:
            ds = re.findall(DATE_TEXT, f)
            if len(ds) >= 2:
                d1, d2 = parse_date(ds[0]), parse_date(ds[1])
                if d1 and d2:
                    d1, d2 = datetime.strptime(d1, '%d/%m/%Y').date(), datetime.strptime(d2, '%d/%m/%Y').date()
                    if d1 <= d2:
                        header['period_from'], header['period_to'] = d1, d2
    return header


def scaled(whole, frac):
    """(amount in the statement's smallest unit, format ok). VND: the fraction must be zero. With cents
    (Money.decimals = 2): "1,234.5" -> 123450."""
    d = Money.decimals
    if not d:
        return int(whole), frac.strip('0') == ''
    return int(whole) * 10 ** d + int((frac + '0' * d)[:d] or 0), len(frac.rstrip('0')) <= d


def parse_amount(s):
    s = (s or '').strip().replace(' ', '')
    if not s or s in ('-', '0'):
        return (0 if s == '0' else None), True
    neg = s.startswith('-') or (s.startswith('(') and s.endswith(')'))
    s = s.strip('-()')
    if not Money.decimals and ',' in s and '.' in s and re.fullmatch(r'\d{1,3}([.,]\d{3}){2,}', s):
        # "99,999.999" / "9.999,999" on a statement without cents: OCR mixed up the two separators; with
        # every group three digits long they can only be thousands separators
        whole, frac = re.sub(r'[.,]', '', s), ''
    elif re.fullmatch(r'\d{1,3}(,\d{3})*(\.\d+)?', s):
        whole, _, frac = s.replace(',', '').partition('.')
    elif re.fullmatch(r'\d{1,3}(\.\d{3})*(,\d+)?', s):
        whole, _, frac = s.replace('.', '').partition(',')
    elif re.fullmatch(r'\d+([.,]\d{1,2})?', s):
        whole, _, frac = re.split(r'[.,]', s)[0], '', (re.split(r'[.,]', s) + [''])[1]
    elif re.fullmatch(r'\d+([.,]\d+)?', s):
        whole, frac = re.split(r'[.,]', s)[0], ''
    else:
        return None, False
    v, ok = scaled(whole, frac)
    return (-v if neg else v), ok


FRACTION = re.compile(r'\d[.,](\d{1,2})$')


def has_cents(raw):
    """True for an amount printed with a fraction that is not zero ("1,234.56"): a currency with cents."""
    m = FRACTION.search((raw or '').strip().rstrip(')').replace(' ', ''))
    return bool(m) and m.group(1).strip('0') != ''


DATE_FORMATS = ((r'(?<!\d)\d{1,2}/\d{1,2}/\d{4}(?!\d)', '%d/%m/%Y'), (r'(?<!\d)\d{1,2}-\d{1,2}-\d{4}(?!\d)', '%d-%m-%Y'),
                (r'(?<!\d)\d{1,2}\.\d{1,2}\.\d{4}(?!\d)', '%d.%m.%Y'), (r'(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)', '%Y-%m-%d'),
                (r'(?<!\d)\d{1,2}/\d{1,2}/\d{2}(?![\d/])', '%d/%m/%y'), (r'(?<!\d)\d{1,2}-\d{1,2}-\d{2}(?![\d-])', '%d-%m-%y'))


MONTHS = {m: i for i, m in enumerate(['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV',
                                       'DEC'], 1)}
MONTH_DATE = re.compile(r'(?<!\d)(\d{1,2})[ \-/.]?(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)[A-Z]*[ \-/.,]*'
                        r'(\d{4}|\d{2})(?!\d)')


def parse_date(s):
    """First date in the text ("31/07/2026", "31-07-26", "2026-07-31", "31 Jul 2026"), as dd/mm/yyyy.
    A time glued to the date ("08/01/202609:42:28": a two-line cell read as one) is split off first."""
    s = re.sub(r'(\d{4})(\d{1,2}:\d{2})', r'\1 \2', s or '')
    for rx, fmt in DATE_FORMATS:
        m = re.search(rx, s)
        if m:
            try:
                return datetime.strptime(m.group(0), fmt).strftime('%d/%m/%Y')
            except ValueError:
                return None
    m = MONTH_DATE.search(s.upper())
    if m:
        y = int(m.group(3))
        try:
            return datetime(y + 2000 if y < 100 else y, MONTHS[m.group(2)], int(m.group(1))).strftime('%d/%m/%Y')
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
        id_cols = []                            # every column whose title reads like a transaction / document number
        for page, texts, boxes in read_tables(path, password):
            h = classify_header(texts)
            if h:
                cols = h
                head_texts = [' '.join((t or '').split()) for t in texts]
                id_cols = [j for j, t in enumerate(texts) if column_match(t or '', True)[0] == 'seq']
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
                '_ids': {j: texts[j].strip() for j in id_cols if j < len(texts)},
                'bboxes': {name: boxes[cols[k]] for name, k in
                           (('booking_date', 'booking'), ('time', 'booking'), ('value_date', 'value'),
                            ('debit', 'debit'), ('credit', 'credit'), ('balance', 'balance'),
                            ('txn_id', 'seq'), ('description', 'desc'))
                           if k in cols and cols[k] < len(boxes) and boxes[cols[k]]},
            })
        # two code columns ("Mã giao dịch" = kind, "Số chứng từ" = number): the id is the one that differs per row
        def distinct(vals):
            vals = [v for v in vals if v]
            return len(set(vals)) / len(vals) if len(vals) >= 0.6 * len(records) else 0.0
        if len(records) >= 4 and distinct(r['txn_id'] for r in records) < 0.6:
            ratio, j = max(((distinct(r['_ids'].get(j) for r in records), j) for j in id_cols), default=(0, None))
            if ratio >= 0.9:
                for r in records:
                    r['txn_id'] = r['_ids'].get(j, '')
                    r['bboxes'].pop('txn_id', None)
        for r in records:
            r.pop('_ids', None)
        if not records:
            raise ValueError('Chưa đọc được bố cục sao kê này (không tìm thấy bảng giao dịch có tiêu đề Ngày / Nợ / Có / '
                             'Diễn giải). Gửi file mẫu để bổ sung adapter cho ngân hàng này.')
        # Excel columns in the statement's order, with its own titles
        field = {'stt': 'stt', 'booking': 'booking_date', 'value': 'value_date', 'seq': 'txn_id', 'desc': 'description',
                 'debit': 'debit', 'credit': 'credit', 'balance': 'balance'}
        columns = []
        for k, j in sorted(cols.items(), key=lambda kj: kj[1]):
            if k in field:
                columns.append((field[k], head_texts[j] or k))
                if k == 'booking' and any(r['time'] for r in records):
                    columns.append(('booking_time', 'Giờ GD'))
        return {'header': header, 'records': records, 'footer': footer, 'columns': columns}
