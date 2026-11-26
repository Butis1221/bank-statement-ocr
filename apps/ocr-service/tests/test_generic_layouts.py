"""Statements of banks without an adapter: the column reader finds the columns by their titles.

Four synthetic layouts (tests/fixtures/make_banks.py) cover bilingual two-line titles, no ruling lines,
rules between rows only, a full grid with a group title, a single signed amount column, dots as thousand
separators, ".00" amounts, time in the date cell or under it, opening / totals / closing inside or
outside the table, and a header printed on the first page only. Text-layer copies must be read exactly;
scanned copies (rendered, tilted, noisy JPEG, OCR) must give every date and amount right.
"""
import pytest

from config import Settings
from make_banks import make_transactions, write
from make_statement import make_scanned
from parsers.banks.generic import bank_name, column_key, header_info, parse_date, resolve_keys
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
