"""The built-in "as on the statement" output: the statement's own columns in its order (Nợ, Có, Số dư side by
side), the opening balance first, and Excel formulas that re-check every balance."""
import re

import openpyxl
import pytest

import jobfiles
from config import Settings
from exporters import template_io
from make_banks import bidv_like, write
from pipeline import Pipeline


def _evaluate(ws):
    """Compute the two formula columns like Excel would (=Bprev+C-D, =IF(ROUND(calc-B,2)=0,"✓","✗"))."""
    def num(ref):
        v = ws[ref].value
        return 0 if v in (None, '') else v
    marks = {}
    for r in range(3, ws.max_row + 1):
        calc = ws.cell(row=r, column=ws.max_column - 1).value
        ok = ws.cell(row=r, column=ws.max_column).value
        if not (isinstance(calc, str) and calc.startswith('=')):
            continue
        m = re.fullmatch(r'=([A-Z]+)(\d+)\+([A-Z]+)(\d+)-([A-Z]+)(\d+)', calc)
        value = num(f'{m[1]}{m[2]}') + num(f'{m[3]}{m[4]}') - num(f'{m[5]}{m[6]}')
        bal = re.search(r'-([A-Z]+\d+),2\)', ok)[1]
        marks[r] = '✓' if round(value - num(bal), 2) == 0 else '✗'
    return marks


def _out(res, tmp_path):
    path = template_io.write_output(res, template_io.STATEMENT_TEMPLATE, tmp_path / 'out.xlsx')
    return openpyxl.load_workbook(path).active


def test_bidv_columns_and_formulas(tmp_path):
    tx, opening = bidv_like(tmp_path / 's.pdf', n=12)
    res = Pipeline(Settings()).run(tmp_path / 's.pdf', tmp_path / 'w')
    ws = _out(res, tmp_path)
    head = [c.value for c in ws[1]]
    # the statement's order: STT, dates, code, Nợ, Có, Số dư side by side, then the other columns
    i = head.index('Phát sinh nợ')
    assert head[i + 1] == 'Phát sinh có' and head[i + 2] == 'Số dư' and head[0] == 'STT'
    assert head[-2].startswith('Số dư tính lại') and head[-1] == 'Khớp số dư?'
    assert ws['A2'].value == 'Số dư đầu kỳ' and ws.cell(row=2, column=i + 3).value == opening
    D, C, B = (openpyxl.utils.get_column_letter(i + k) for k in (1, 2, 3))
    calc = openpyxl.utils.get_column_letter(len(head) - 1)
    assert ws[f'{calc}3'].value == f'={B}2+{C}3-{D}3'                  # the first row starts from the opening balance
    marks = _evaluate(ws)
    assert len(marks) == 12 and set(marks.values()) == {'✓'}
    assert ws.freeze_panes == 'A3'
    assert ws.parent.calculation.fullCalcOnLoad


def test_a_wrong_balance_shows_up(tmp_path):
    write('vcb', tmp_path / 's.pdf', n=10)
    res = Pipeline(Settings()).run(tmp_path / 's.pdf', tmp_path / 'w')
    res.transactions[4].balance += 1000
    marks = _evaluate(_out(res, tmp_path))
    assert marks[3 + 4] == '✗' and marks[3 + 3] == '✓'


@pytest.mark.parametrize('layout', ['vcb', 'tcb', 'tpb', 'acb', 'usd'])
def test_statement_order_and_units(layout, tmp_path):
    write(layout, tmp_path / 's.pdf', n=10)
    res = Pipeline(Settings()).run(tmp_path / 's.pdf', tmp_path / 'w')
    ws = _out(res, tmp_path)
    fields = [f for f, _ in res.columns]
    assert {'debit', 'credit', 'balance'} <= set(fields)
    assert set(_evaluate(ws).values()) == {'✓'}
    money = next(c for c in ws[3] if isinstance(c.value, (int, float)) and c.number_format.startswith('#,##0'))
    assert money.number_format == ('#,##0.00' if layout == 'usd' else '#,##0')
    if layout == 'vcb':                                                 # Nợ, Có, Số dư come before Nội dung, as printed
        assert fields.index('debit') < fields.index('credit') < fields.index('balance') < fields.index('description')
    tpl = jobfiles.build_preview(res, dict(template_io.STATEMENT_TEMPLATE))
    assert [c['source'] for c in tpl['columns']][:3] == [template_io.STATEMENT_FIELDS.get(f, f) for f in fields][:3]
