"""A monthly e-statement that was read badly in production, rebuilt with made-up data (make_banks.bidv_like):
cover and totals pages with few numbers, a two-line date cell next to cells centred on the row, justified
description lines with wide letter spacing, two code columns. Every reader must get it right."""
import gzip
import json
import re

import pytest

from config import Settings
from make_banks import bidv_like
from make_statement import make_scanned
from parsers import pdf_parser
from pipeline import Pipeline


def _check(res, tx, opening, text=True):
    assert len(res.transactions) == len(tx)
    for w, g in zip(tx, res.transactions):
        assert (g.booking_date, g.value_date, g.booking_time) == (w['booking_date'], w['value_date'], w['time']), g.stt
        assert (g.debit, g.credit, g.balance) == (w['debit'], w['credit'], w['balance']), g.stt
        if text:
            assert g.description == w['description'], g.stt
            assert g.txn_id == w['txn_id'], g.stt
    rec = res.reconciliation
    assert rec.opening_balance == opening and rec.closing_printed == tx[-1]['balance']
    assert [c.name for c in rec.checks if not c.ok] == []


@pytest.mark.parametrize('kind,kw,reader', [
    ('bidv', {}, 'grid'),                                                  # the bank's own reader
    ('other', {'bank_line': 'NGÂN HÀNG TMCP MẪU'}, 'grid'),                 # unknown bank, ruled table
    ('nogrid', {'bank_line': 'NGÂN HÀNG TMCP MẪU', 'grid': False}, 'columns'),  # unknown bank, no ruling lines
])
def test_text_layer(kind, kw, reader, tmp_path):
    tx, opening = bidv_like(tmp_path / 's.pdf', **kw)
    kinds = [p['kind'] for p in pdf_parser.analyze(tmp_path / 's.pdf')]
    assert kinds == ['text'] * 4, 'pages with little on them are still text pages, not scans'
    pl = Pipeline(Settings(allow_scan=False))                               # must not need the OCR machine
    res = pl.run(tmp_path / 's.pdf', tmp_path / 'work')
    assert res.source_type == 'text' and pl.diag['reader'] == reader
    _check(res, tx, opening)


def test_scanned(tmp_path):
    pytest.importorskip('rapidocr_onnxruntime')
    tx, opening = bidv_like(tmp_path / 's.pdf', n=16)
    scan = make_scanned(tmp_path / 's.pdf', tmp_path / 'scan.pdf')
    res = Pipeline(Settings(allow_scan=True)).run(scan, tmp_path / 'work')
    assert res.source_type == 'scan'
    _check(res, tx, opening, text=False)


def test_slanted_dates_stay_watermark_goes(tmp_path):
    import pdfplumber
    bidv_like(tmp_path / 's.pdf', n=6)
    with pdfplumber.open(tmp_path / 's.pdf') as pdf:
        chars = pdf.pages[1].chars
    assert any(not c['upright'] and c['text'] == '/' for c in chars), 'the fixture draws dates that pdfminer calls not upright'
    words = [w['text'] for w in pdf_parser.analyze(tmp_path / 's.pdf')[1]['words']]
    assert any(re.fullmatch(r'\d{2}/\d{2}/\d{4}', w) for w in words), 'slanted dates are kept'
    assert not any('SAO KÊ ĐIỆN' in w or 'ĐIỆN TỬ' in w for w in words), 'the diagonal watermark is dropped'


def test_letter_spaced_words_are_put_back():
    w = lambda text, x0, x1: {'text': text, 'x0': x0, 'x1': x1, 'top': 10, 'bottom': 17}
    line = [w('T', 0, 4), w('H', 8, 12), w('U', 16, 20), w(' ', 24, 26), w('P', 30, 34), w('H', 38, 42), w('I', 46, 48),
            w('1,000', 200, 230)]
    assert [x['text'] for x in pdf_parser.join_spaced(line)] == ['THU', 'PHI', '1,000']


def test_masked_layout_keeps_no_content(tmp_path):
    import diagnostics
    tx, _ = bidv_like(tmp_path / 's.pdf', n=8)
    pl = Pipeline(Settings())
    pl.run(tmp_path / 's.pdf', tmp_path / 'work')
    diagnostics.write(tmp_path, pl.diag)
    raw = gzip.decompress((tmp_path / diagnostics.FILE).read_bytes()).decode()
    layout = json.loads(raw)
    assert layout['reader'] == 'grid' and len(layout['pages']) == 3 and layout['pages'][1]['rules']
    assert 'Diễn giải' in raw and 'Phát sinh' in raw                       # the form's own words stay
    for t in tx:                                                           # nothing of the customer's does
        assert t['txn_id'] not in raw and f"{t['balance']:,}" not in raw
        words = t['description'].split()
        assert not any(' '.join(words[i:i + 3]) in raw for i in range(len(words) - 2)), t['description']
    from make_banks import COMPANIES, NAMES
    for name in NAMES + COMPANIES:                                         # no person or company, not even a given name
        assert all(part not in raw for part in name.split() if len(part) > 2), name
    assert 'MẪU' not in raw and '6801000123' not in raw
