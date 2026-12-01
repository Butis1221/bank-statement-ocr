"""Statements of banks without an adapter: the column reader finds the columns by their titles.

Four synthetic layouts (tests/fixtures/make_banks.py) cover bilingual two-line titles, no ruling lines,
rules between rows only, a full grid with a group title, a single signed amount column, dots as thousand
separators, ".00" amounts, time in the date cell or under it, opening / totals / closing inside or
outside the table, and a header printed on the first page only. Text-layer copies must be read exactly;
scanned copies (rendered, tilted, noisy JPEG, OCR) must give every date and amount right.
"""
import math
import pytest

from config import Settings
from make_banks import make_transactions, write
from make_statement import make_scanned
from parsers.banks.generic import bank_name, column_key, header_info, parse_amount, parse_date, resolve_keys
from parsers.column_table import _split_titles, _text
from pipeline import Pipeline

LAYOUTS = ['vcb', 'tcb', 'tpb', 'acb']
BANK = {'vcb': 'Vietcombank', 'tcb': 'Techcombank', 'tpb': 'TPBank', 'acb': 'ACB'}


# ---------------------------------------------------------------------- titles and labels
def test_titles_any_language_order_and_ocr_damage():
    assert resolve_keys(['STT', 'Ngày GD', 'Số CT', 'Ghi nợ / Debit', 'Ghi có / Credit', 'Số dư', 'Nội dung chi tiết']) == \
        ['stt', 'booking', 'seq', 'debit', 'credit', 'balance', 'desc']
    # OCR: lost spaces, accents read as digits, one wrong letter
    assert resolve_keys(['Ngayhieu lurc', 'NgayGD', 'S6GD', 'Noidung', 'Rutra', 'Gurivao', 'S6dur']) == \
        ['value', 'booking', 'seq', 'desc', 'debit', 'credit', 'balance']
    assert resolve_keys(['Ngày giao dịch', 'Mô tả', 'Số tiền (+/-)', 'Số dư']) == ['booking', 'desc', 'amount', 'balance']
    # "No." is the row number unless a bare "Có" says it is "Nợ"
    assert resolve_keys(['LIS No.', 'Ngay GD', 'Ghino Debit', 'Ghico Credit', 'S6du']) == \
        ['stt', 'booking', 'debit', 'credit', 'balance']
    assert resolve_keys(['No.', 'Ngày', 'Nội dung', 'Nợ', 'Có', 'Số dư']) == ['stt', 'booking', 'desc', 'debit', 'credit', 'balance']
    assert column_key('Nội dung chi tiết')[0] == 'desc'          # not "Chi" (debit)
    assert column_key('Đối tác / Remitter')[0] == 'party'


def test_glued_titles_are_cut_apart():
    tok = {'text': 'Ngaygiaodich/TransactionDateD6itac/Remitter', 'x0': 0, 'x1': 430, 'y0': 0, 'y1': 10, 'yc': 5,
           'score': 1, 'box': 1}
    parts = _split_titles({'toks': [tok], 'x0': 0, 'x1': 430})
    assert [_text(p['toks']) for p in parts] == ['Ngaygiaodich/TransactionDate', 'D6itac/Remitter']


def test_header_details_and_bank_name():
    h = header_info('S6taikhoan/AccountNo:0071000123456 Tuipngay01/07/2026denngay30/09/2026\n'
                    'Tentaikhoan/Accountname:CONGTY MAU\nLoai tien/Currency:VND')
    assert h['account_no_ocr'] == '0071000123456' and h['currency'] == 'VND' and h['holder'] == 'CONGTY MAU'
    assert (h['period_from'].isoformat(), h['period_to'].isoformat()) == ('2026-07-01', '2026-09-30')
    assert bank_name('NGANHANGTMCPNGOAITHUONGVIETNAM') == 'Vietcombank'
    assert bank_name('NGÂN HÀNG TMCP SÀI GÒN - HÀ NỘI') == 'SHB'
    assert bank_name('Chuyển tiền') is None


def test_dates():
    assert parse_date('02-07-2026 11:22:02') == '02/07/2026'
    assert parse_date('2026-07-02') == '02/07/2026'
    assert parse_date('02 Jul 2026') == '02/07/2026'
    assert parse_date('2-JUL-26') == '02/07/2026'
    assert parse_date('Phí 05') is None
    assert parse_amount('99,999.999') == (99999999, True) and parse_amount('9.999,999') == (9999999, True)   # OCR mixed , and .
    assert parse_date('08/01/202609:42:28') == '08/01/2026'          # a two-line date cell read as one line (BIDV)


# ---------------------------------------------------------------------- whole statements
def _check(res, truth, opening, exact_text):
    assert len(res.transactions) == len(truth)
    for want, got in zip(truth, res.transactions):
        assert got.booking_date == want['booking_date'], got.stt
        assert (got.debit, got.credit, got.balance) == (want['debit'], want['credit'], want['balance']), got.stt
        if exact_text:
            assert got.description == want['description'], got.stt
    rec = res.reconciliation
    assert rec.opening_balance == opening
    assert rec.closing_printed == truth[-1]['balance']
    assert all(t.status == 'OK' for t in res.transactions)
    assert [c.name for c in rec.checks if not c.ok] == []          # tpb prints no totals: still all proven


@pytest.mark.parametrize('layout', LAYOUTS)
def test_text_layer(layout, tmp_path):
    truth, opening = make_transactions(n=40)
    write(layout, tmp_path / 's.pdf', n=40)
    res = Pipeline(Settings()).run(tmp_path / 's.pdf', tmp_path / 'work')
    assert res.source_type == 'text'
    assert res.bank == BANK[layout]
    _check(res, truth, opening, exact_text=True)
    if layout in ('tpb', 'acb'):
        assert [t.booking_time for t in res.transactions] == [t['time'] for t in truth]
    if layout in ('vcb', 'tpb', 'acb'):
        assert [t.txn_id for t in res.transactions] == [t['txn_id'] for t in truth]
    if layout == 'acb':
        assert [t.value_date for t in res.transactions] == [t['value_date'] for t in truth]
    if layout == 'tcb':
        assert [t.extra.get('c1') for t in res.transactions] == [t['partner'] for t in truth]
        assert ('extra.c1', 'Đối tác/Remitter') in res.columns
    if layout != 'tpb':                                       # tpb prints no totals
        assert res.reconciliation.total_debit_printed == sum(t['debit'] or 0 for t in truth)


@pytest.mark.parametrize('layout', LAYOUTS)
def test_scanned(layout, tmp_path):
    pytest.importorskip('rapidocr_onnxruntime')
    truth, opening = make_transactions(n=18)
    write(layout, tmp_path / 's.pdf', n=18)
    scan = make_scanned(tmp_path / 's.pdf', tmp_path / 'scan.pdf')
    res = Pipeline(Settings(allow_scan=True)).run(scan, tmp_path / 'work')
    assert res.source_type == 'scan'
    assert res.bank == BANK[layout]
    _check(res, truth, opening, exact_text=False)


def test_amounts_on_second_line_blank_zero_balances(tmp_path):
    """Vietcombank USD scan: date on the first line of a row, row number / doc no / amounts on the second;
    a balance of zero left blank; closing balance printed as "0,00"."""
    from models import Money
    from parsers.column_table import read_statement
    from validators.balance import resolve
    h = 40

    def tok(text, x0, x1, y):
        return {'text': text, 'x0': x0, 'x1': x1, 'y0': y - h / 2, 'y1': y + h / 2, 'xc': (x0 + x1) / 2, 'yc': y,
                'score': 0.99}
    boxes = [tok('STT', 60, 160, 100), tok('Ngày GD', 400, 700, 100), tok('Số tiền ghi nợ/ Debit', 900, 1300, 100),
             tok('Số tiền ghi có/ Credit', 1500, 1900, 100), tok('Số dư/ Balance', 2100, 2400, 100),
             tok('Nội dung chi tiết', 2800, 3300, 100)]
    y = 200
    rows = [('1', '20/07/2026', None, '29.836,56', '29.836,56'), ('2', '20/07/2026', '29.836,56', None, None),
            ('3', '10/08/2026', None, '38.740,00', '38.740,00'), ('4', '10/08/2026', '38.740,00', None, None)]
    for stt, date, deb, cre, bal in rows:
        boxes.append(tok(date, 400, 700, y))
        boxes += [tok(stt, 60, 120, y + 50), tok('3.249', 400, 600, y + 50), tok('PAYMENT FOR CONTRACT', 2600, 3400, y + 50)]
        for v, x0, x1 in ((deb, 1150, 1450), (cre, 1750, 2050), (bal, 2250, 2550)):
            if v:
                boxes.append(tok(v, x0, x1, y + 50))
        boxes.append(tok('INVOICE NO 12', 2600, 3200, y + 100))
        y += 260
    boxes += [tok('Tổng số:', 40, 300, y), tok('68.576,56', 1150, 1450, y), tok('68.576,56', 1750, 2050, y),
              tok('Số dư cuối kỳ:', 40, 500, y + 80), tok('0,00', 2250, 2450, y + 80)]
    Money.decimals = 2
    try:
        parsed = read_statement({1: boxes}, {1: 'scan'})
        recs = parsed['records']
        assert [r['debit'] for r in recs] == [None, 2983656, None, 3874000]
        assert [r['credit'] for r in recs] == [2983656, None, 3874000, None]
        assert [r['balance'] for r in recs] == [2983656, None, 3874000, None]
        assert parsed['footer'].get('ending_balance') == 0
    finally:
        Money.decimals = 0


def test_agribank_photo_shapes():
    """Agribank page photographed: description runs straight on from the date (no gap to cut at) and the
    date's end drifts right down the page; the first row's tall box reaches into the header; the balance
    is right-aligned far right of its title, glued to the reference; a header line holds two label/amount
    pairs, the amount glued to the next word."""
    from parsers.column_table import read_statement
    h = 40

    def tok(text, x0, x1, y, y0=None):
        return {'text': text, 'x0': x0, 'x1': x1, 'y0': y0 if y0 is not None else y - h / 2, 'y1': y + h / 2,
                'xc': (x0 + x1) / 2, 'yc': y, 'score': 0.99}
    boxes = [tok('Số dư cuối ngày /Ending balance', 100, 700, 40), tok('15/11/2026', 800, 1000, 40),
             tok('168,905,607Doanh', 1100, 1500, 40), tok('số có tháng /Monthly plus credit:', 1520, 2100, 40),
             tok('438,568,960', 2200, 2450, 40),
             tok('Ngày', 260, 340, 100), tok('Ghi chú', 560, 700, 100), tok('Nợ', 1040, 1100, 100),
             tok('Có', 1330, 1390, 100), tok('Số dư', 1630, 1740, 100), tok('Số tham chiếu', 2000, 2200, 100),
             tok('Date', 270, 340, 130), tok('Remark', 580, 690, 130), tok('Dr', 1050, 1090, 130),
             tok('Cr', 1340, 1380, 130), tok('Balance', 1640, 1740, 130), tok('Ref.no', 2050, 2160, 130)]
    rows = [('Phi DV SMS Banking T12/2025', '55,000', None, '2,945,700', None),
            ('Thu phi quan ly tai khoan', '11,000', None, '2,934,700', 'API000785578'),
            ('Lai tien gui', None, '500', '2,935,200', None),
            ('Cty TNHH MTV An Thanh Nam', None, '412,500,000', '415,435,200', 'EB20260420084906')]
    y = 190
    for i, (desc, deb, cre, bal, ref) in enumerate(rows):
        drift = 12 * i                                                    # the photo: dates end further right
        y0 = y - h / 2 - (30 if i == 0 else 0)                            # first row: a tall box
        boxes.append(tok(f'{10 + i:02d}/01/2026', 230 + drift, 400 + drift, y, y0))
        x = 404 + drift
        for w in desc.split():
            boxes.append(tok(w, x, x + 18 * len(w), y))
            x += 18 * len(w) + 14
        if deb:
            boxes.append(tok(deb, 1250 - 18 * len(deb), 1250, y))
        if cre:
            boxes.append(tok(cre, 1560 - 18 * len(cre), 1560, y))
        boxes.append(tok(bal + (ref or ''), 1900 - 18 * len(bal), 1900 + 18 * len(ref or ''), y))
        y += 70
    boxes.append(tok('chuyen tien phi thue xuong', 404 + 36, 404 + 36 + 18 * 26, y - 35))   # 2nd line of the last row
    boxes.append(tok('7604671', 404 + 36, 404 + 36 + 18 * 7, y))                            # 3rd line: digits only
    parsed = read_statement({1: boxes}, {1: 'scan'})
    recs = parsed['records']
    assert len(recs) == 4
    assert [r['description'] for r in recs] == ['Phi DV SMS Banking T12/2025', 'Thu phi quan ly tai khoan',
                                                'Lai tien gui', 'Cty TNHH MTV An Thanh Nam chuyen tien phi thue xuong 7604671']
    assert [r['balance'] for r in recs] == [2945700, 2934700, 2935200, 415435200]
    assert [r['txn_id'] for r in recs] == ['', 'API000785578', '', 'EB20260420084906']
    assert parsed['footer'].get('ending_balance') == 168905607


def test_fuse_keeps_words_whole():
    """Word spacing comes from the second reading, but never a space that splits one letter off a word."""
    from recovery.description import fuse
    assert fuse('Thuphiquanly', 'T hu phi quan ly') == 'Thu phi quan ly'
    assert fuse('MUAHANG', 'M UAHANG') == 'MUAHANG'
    assert fuse('Thu phi quanly', 'Thu ph i quan ly') == 'Thu phi quan ly'
    assert fuse('KY2THANG05.2026', 'KY 2 THANG 05.2026') == 'KY 2 THANG 05.2026'        # a digit may stand alone
    assert fuse('A Chau', 'A Chau') == 'A Chau'                                         # the first reading's own space


def test_sloping_rows_are_levelled():
    """A photographed page: rows slope, so the reference at the right edge sits at the height of the next
    row's date. The rows are levelled from the boxes themselves; cell boxes still point at the page image."""
    from parsers.column_table import read_statement
    h, slope = 40, math.tan(math.radians(1.3))

    def tok(text, x0, x1, y):
        y = y + slope * ((x0 + x1) / 2 - 1300)                      # where the camera put it
        return {'text': text, 'x0': x0, 'x1': x1, 'y0': y - h / 2, 'y1': y + h / 2, 'xc': (x0 + x1) / 2, 'yc': y,
                'score': 0.99, 'tilt': slope}                           # OCR reports each line's slope
    boxes = [tok('Ngày', 260, 340, 100), tok('Ghi chú', 560, 700, 100), tok('Nợ', 1040, 1100, 100),
             tok('Có', 1330, 1390, 100), tok('Số dư', 1630, 1740, 100), tok('Số tham chiếu', 2300, 2500, 100)]
    refs = ['REF0001', None, 'REF0003', None, 'REF0005', 'REF0006', None, 'REF0008']
    y, bal = 190, 1_000_000
    for i, ref in enumerate(refs):
        bal += 1000 * (i + 1)
        boxes += [tok(f'{10 + i:02d}/01/2026', 230, 400, y), tok('Thanh toan tien dien', 600, 960, y),
                  tok(f'{1000 * (i + 1):,}', 1420, 1560, y), tok(f'{bal:,}', 1700, 1900, y)]
        if ref:
            boxes.append(tok(ref, 2300, 2500, y))
        y += 52                                                     # rows closer than the drift across the page
    recs = read_statement({1: boxes}, {1: 'scan'})['records']
    assert [r['txn_id'] or None for r in recs] == refs
    assert [r['credit'] for r in recs] == [1000 * (i + 1) for i in range(len(refs))]
    x0, y0, x1, y1 = recs[0]['bboxes']['txn_id']
    seen = next(b for b in boxes if b['text'] == 'REF0001')
    assert y0 <= seen['y0'] + 0.3 * h and y1 >= seen['y1'] - 0.3 * h   # the crop is where the text really is


def test_balance_glued_to_reference_inside_its_column():
    """A page where most rows have a reference: OCR reads balance and reference as one word that lies in the
    balance column ("9,051,990API000785578", "9,029,990000785578"). The balance must come out clean and the
    reference go to its column; an amount that only lost a comma stays whole (and fails its format check)."""
    from parsers.column_table import read_statement
    h = 40

    def tok(text, x0, x1, y):
        return {'text': text, 'x0': x0, 'x1': x1, 'y0': y - h / 2, 'y1': y + h / 2, 'xc': (x0 + x1) / 2, 'yc': y, 'score': 0.99}
    boxes = [tok('Ngày', 260, 340, 100), tok('Ghi chú', 560, 700, 100), tok('Nợ', 1040, 1100, 100),
             tok('Có', 1330, 1390, 100), tok('Số dư', 1630, 1740, 100), tok('Số tham chiếu', 2300, 2500, 100)]
    rows = [('70,000,000', '9,051,990', 'API000785578'), ('22,000', '9,029,990', '000785578'), ('55,000', '8,974,990', None),
            ('11,000', '8,963,990', '8902255'), ('3,400', '8,960,590', 'BANKNETIBFT'), ('1,000', '8,959,590', None),
            ('2,000', '8,957,590', 'EB20260622182296')]
    y = 190
    for i, (deb, bal, ref) in enumerate(rows):
        w = 20
        boxes += [tok(f'{10 + i:02d}/01/2026', 230, 400, y), tok('Thanh toan tien dien', 600, 960, y), tok(deb, 1250 - w * len(deb), 1250, y)]
        boxes.append(tok(bal + (ref or ''), 1900 - w * len(bal), 1900 + w * len(ref or ''), y))      # right-aligned, then the ref
        y += 70
    boxes += [tok('17/01/2026', 230, 400, y), tok('Phi', 600, 660, y), tok('5,000', 1150, 1250, y), tok('8,952590', 1740, 1900, y)]
    recs = read_statement({1: boxes}, {1: 'scan'})['records']
    assert [r['balance'] for r in recs[:7]] == [9051990, 9029990, 8974990, 8963990, 8960590, 8959590, 8957590]
    assert [r['txn_id'] for r in recs[:7]] == ['API000785578', '000785578', '', '8902255', 'BANKNETIBFT', '', 'EB20260622182296']
    assert all(r['amount_ok']['balance'] for r in recs[:7])
    assert recs[7]['raw']['balance'] == '8,952590' and not recs[7]['amount_ok']['balance']      # a lost comma is not cut
