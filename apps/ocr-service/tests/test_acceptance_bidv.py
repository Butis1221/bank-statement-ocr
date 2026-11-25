"""BIDV text-layer statement vs the bank's own Excel export (source of truth).

Real files contain personal data and are NOT in the repo. Run with:
    BIDV_PDF=/path/Q1.2026_VND.pdf BIDV_TRUTH_XLSX=/path/Q1.2026_VND.xlsx pytest tests/test_acceptance_bidv.py -s
"""
import os
import re
from pathlib import Path

import pytest
from openpyxl import load_workbook

from config import Settings
from pipeline import Pipeline

PDF = os.environ.get('BIDV_PDF')
TRUTH = os.environ.get('BIDV_TRUTH_XLSX')
pytestmark = pytest.mark.skipif(not (PDF and TRUTH and Path(PDF).exists() and Path(TRUTH).exists()),
                                reason='set BIDV_PDF and BIDV_TRUTH_XLSX to run')
norm = lambda s: re.sub(r'\s+', ' ', str(s or '')).strip()
num = lambda v: None if v in (None, '', 0, 0.0) else int(round(float(v)))


@pytest.fixture(scope='module')
def data(tmp_path_factory):
    res = Pipeline(Settings()).run(PDF, tmp_path_factory.mktemp('bidv'))
    ws = load_workbook(TRUTH).worksheets[0]
    truth, meta = {}, {}
    for r in ws.iter_rows(values_only=True):
        lab = str(r[1] or '')
        if lab.strip().isdigit():
            truth[int(lab)] = r
        elif lab.startswith('Cộng phát sinh'):
            meta['debit'], meta['credit'] = num(r[5]), num(r[6])
        elif lab.startswith('Số dư cuối kỳ'):
            meta['closing'] = num(r[7])
        elif lab.startswith('Số dư đầu kỳ'):
            meta['opening'] = num(r[7])
    return res, truth, meta


def test_every_transaction_matches(data):
    res, truth, _ = data
    assert [t.stt for t in res.transactions] == sorted(truth)
    bad = []
    for t in res.transactions:
        g = truth[t.stt]
        want = {
            'datetime': str(g[2]).strip(), 'value_date': str(g[3]).strip(), 'code': str(g[4]).strip(),
            'debit': num(g[5]), 'credit': num(g[6]), 'balance': num(g[7]), 'seq': str(g[8]).strip(),
            'teller': str(g[9] or '').strip(), 'branch': str(g[10] or '').strip(), 'desc': norm(g[11]),
        }
        got = {
            'datetime': f'{t.booking_date:%d/%m/%Y} {t.booking_time}', 'value_date': f'{t.value_date:%d/%m/%Y}',
            'code': t.extra['trans_code'], 'debit': t.debit, 'credit': t.credit, 'balance': t.balance,
            'seq': t.txn_id, 'teller': t.extra['teller'], 'branch': t.extra['branch'], 'desc': norm(t.description),
        }
        bad += [(t.stt, k, want[k], got[k]) for k in want if want[k] != got[k]]
    assert not bad, bad[:10]


def test_totals_and_checks(data):
    res, _, meta = data
    rec = res.reconciliation
    assert (rec.opening_balance, rec.total_debit, rec.total_credit, rec.closing_balance) == \
           (meta['opening'], meta['debit'], meta['credit'], meta['closing'])
    assert all(c.ok for c in rec.checks), [c for c in rec.checks if not c.ok]
