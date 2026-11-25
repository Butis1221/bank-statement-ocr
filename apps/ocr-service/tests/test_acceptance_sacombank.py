"""Acceptance criteria from the plan (section 10), on a real scanned Sacombank statement.

Real statements contain personal data, so the file is NOT in the repo. Run with:
    SACOMBANK_PDF=/path/Sacombank_Q3.26.pdf SACOMBANK_EXPECTED_TX=844 \
    SACOMBANK_WORK=/tmp/sacom-work pytest tests/test_acceptance_sacombank.py -s
SACOMBANK_WORK keeps page images + OCR cache, so a re-run skips OCR.

Optional ground truth (manually checked): tests/fixtures/sacombank_groundtruth.csv with columns
stt,booking_date,value_date,txn_id,description,debit,credit,balance -> enables the
"100% amounts vs original" and ">= 99% characters" criteria.
"""
import csv
import os
from pathlib import Path

import pytest

from config import Settings
from pipeline import Pipeline
from validators.balance import chain_failures

PDF = os.environ.get('SACOMBANK_PDF')
EXPECTED = int(os.environ.get('SACOMBANK_EXPECTED_TX', '844'))
GT = Path(__file__).parent / 'fixtures' / 'sacombank_groundtruth.csv'

pytestmark = pytest.mark.skipif(not PDF or not Path(PDF).exists(), reason='set SACOMBANK_PDF to run')


@pytest.fixture(scope='module')
def res(tmp_path_factory):
    work = Path(os.environ.get('SACOMBANK_WORK') or tmp_path_factory.mktemp('sacom'))
    r = Pipeline(Settings()).run(PDF, work)
    (work / 'result.json').write_text(r.model_dump_json(indent=1))
    return r


def test_transactions_extracted(res):
    assert len(res.transactions) == EXPECTED                       # 844/844


def test_no_missing_or_duplicate(res):
    ids = [t.txn_id for t in res.transactions]
    assert len(ids) == len(set(ids))                               # 0 duplicates
    assert res.transactions[-1].stt_printed in (None, EXPECTED)    # 0 missing (last STT)


def test_running_balance_100pct(res):
    assert chain_failures(res.transactions, res.reconciliation.opening_balance) == []


def test_totals_match_printed(res):
    rec = res.reconciliation
    assert rec.total_debit == rec.total_debit_printed
    assert rec.total_credit == rec.total_credit_printed
    assert rec.closing_balance == rec.closing_printed


def test_every_inferred_value_is_flagged(res):
    """Values the engine could not read directly must be visible to the user."""
    for t in res.transactions:
        for cell, v in t.suggestions.items():
            assert cell in t.review_cells or cell in t.confirmed_cells
            assert t.status in ('REVIEW', 'CONFIRMED')


def _lev(a, b):
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


@pytest.mark.skipif(not GT.exists(), reason='no manually checked ground truth file')
def test_against_ground_truth(res):
    rows = list(csv.DictReader(GT.open(encoding='utf-8')))
    assert len(rows) == len(res.transactions)
    errs, chars, amount_errors = 0, 0, []
    for g, t in zip(rows, res.transactions):
        for k in ('debit', 'credit', 'balance'):
            want = int(g[k].replace(',', '')) if g[k] else None
            if getattr(t, k) != want:
                amount_errors.append((t.stt, k, getattr(t, k), want))
        for k in ('txn_id', 'description'):
            errs += _lev(getattr(t, k), g[k])
            chars += len(g[k])
    assert not amount_errors, amount_errors[:10]                   # 100% amounts
    assert 1 - errs / chars >= 0.99, f'char accuracy {1 - errs / chars:.4f}'
