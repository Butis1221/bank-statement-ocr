"""Things real statements do that the reader must take in its stride: newest transaction first, a foreign
currency with cents, a scan fed in sideways or upside down."""
import openpyxl
import pytest

import jobfiles
from config import Settings
from corrections import apply_corrections
from exporters import template_io
from make_banks import write
from make_statement import make_scanned
from models import Money
from parsers.banks.generic import has_cents, parse_amount
from pipeline import Pipeline


def _same(res, tx):
    assert len(res.transactions) == len(tx)
    for w, g in zip(tx, res.transactions):
        assert (g.booking_date, g.debit, g.credit, g.balance) == (w['booking_date'], w['debit'], w['credit'], w['balance']), g.stt
    assert all(t.status == 'OK' for t in res.transactions)
    assert [c.name for c in res.reconciliation.checks if not c.ok] == []


@pytest.mark.parametrize('layout', ['vcb', 'tcb', 'tpb', 'acb'])
def test_newest_first_is_turned_around(layout, tmp_path):
    tx, opening = write(layout, tmp_path / 's.pdf', n=40, newest_first=True)
    pl = Pipeline(Settings())
    res = pl.run(tmp_path / 's.pdf', tmp_path / 'w')
    assert pl.diag['newest_first'] and res.reconciliation.checks[0].name == 'Thứ tự giao dịch'
    assert res.reconciliation.opening_balance == opening and res.reconciliation.closing_printed == tx[-1]['balance']
    _same(res, tx)
    assert [t.stt for t in res.transactions] == list(range(1, 41))


def test_oldest_first_is_left_alone(tmp_path):
    write('vcb', tmp_path / 's.pdf', n=20)
    pl = Pipeline(Settings())
    pl.run(tmp_path / 's.pdf', tmp_path / 'w')
    assert pl.diag['newest_first'] is False


def test_amounts_with_cents():
    Money.decimals = 0
    assert parse_amount('1,234.00') == (1234, True) and parse_amount('1,234.56') == (1234, False)   # VND: a fraction is an error
    assert has_cents('1,234.56') and has_cents('(0.05)') and not has_cents('1,234.00') and not has_cents('1.234.567')
    Money.decimals = 2
    try:
        assert parse_amount('1,234.56') == (123456, True) and parse_amount('1,234.5') == (123450, True)
        assert parse_amount('1.234,56') == (123456, True) and parse_amount('0.07') == (7, True)
        assert parse_amount('1,234') == (123400, True) and parse_amount('-12.30') == (-1230, True)
    finally:
        Money.decimals = 0


def test_foreign_currency_statement(tmp_path):
    tx, opening = write('usd', tmp_path / 's.pdf', n=40)
    assert any(t['debit'] for t in tx) and any(t['credit'] for t in tx)
    res = Pipeline(Settings()).run(tmp_path / 's.pdf', tmp_path / 'w')
    assert res.decimals == 2 and res.currency == 'USD'
    assert res.reconciliation.opening_balance == opening
    _same(res, tx)                                                   # everything in cents, checked exactly
    assert '.' in res.reconciliation.checks[1].detail                # shown with its cents

    tpl = dict(template_io.DEFAULT_TEMPLATE, name='Mặc định')
    pv = jobfiles.build_preview(res, tpl)
    amount = next(i for i, c in enumerate(pv['columns']) if c['source'] == 'amount')
    first = tx[0]['debit'] or tx[0]['credit']
    assert pv['decimals'] == 2 and pv['rows'][0]['cells'][amount]['v'] == first / 100
    out = template_io.write_output(res, tpl, tmp_path / 'out.xlsx')
    ws = openpyxl.load_workbook(out).worksheets[0]
    cell = next(c for row in ws.iter_rows(min_row=2, max_row=2) for c in row if c.value == first / 100)
    assert cell.number_format == '#,##0.00'

    # a correction typed by a person arrives in cents and is re-checked in cents
    t3 = res.transactions[2]
    side = 'debit' if t3.debit else 'credit'
    apply_corrections(res, [{'stt': 3, 'cell': side, 'value': str(getattr(t3, side))}])
    assert res.transactions[2].status == 'CONFIRMED' and res.decimals == 2
    assert Pipeline(Settings()).run(_vnd(tmp_path), tmp_path / 'w2').decimals == 0   # the next statement starts clean


def _vnd(tmp_path):
    write('vcb', tmp_path / 'vnd.pdf', n=8)
    return tmp_path / 'vnd.pdf'


def test_foreign_currency_scan(tmp_path):
    pytest.importorskip('rapidocr_onnxruntime')
    tx, _ = write('usd', tmp_path / 's.pdf', n=18)
    res = Pipeline(Settings(allow_scan=True)).run(make_scanned(tmp_path / 's.pdf', tmp_path / 'scan.pdf'), tmp_path / 'w')
    assert res.decimals == 2
    _same(res, tx)


@pytest.mark.parametrize('layout,turn', [('vcb', 90), ('vcb', 180), ('acb', 90), ('acb', 270), ('tcb', 270), ('usd', 180)])
def test_scan_fed_in_turned(layout, turn, tmp_path):
    pytest.importorskip('rapidocr_onnxruntime')
    from engines import get_tesseract
    if not get_tesseract(Settings()).available():
        pytest.skip('needs Tesseract (orientation detection)')
    tx, _ = write(layout, tmp_path / 's.pdf', n=18)
    pl = Pipeline(Settings(allow_scan=True))
    res = pl.run(make_scanned(tmp_path / 's.pdf', tmp_path / 'scan.pdf', turn=turn), tmp_path / 'w')
    assert pl.diag['turned_pages'] == [1]
    _same(res, tx)


def test_upright_scan_is_not_turned(tmp_path):
    pytest.importorskip('rapidocr_onnxruntime')
    tx, _ = write('acb', tmp_path / 's.pdf', n=18)
    pl = Pipeline(Settings(allow_scan=True))
    res = pl.run(make_scanned(tmp_path / 's.pdf', tmp_path / 'scan.pdf'), tmp_path / 'w')
    assert pl.diag['turned_pages'] == []
    _same(res, tx)
