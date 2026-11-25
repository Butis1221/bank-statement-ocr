"""PDF with a text layer: read without OCR, must match the ground truth exactly."""
import pytest

from config import Settings
from make_statement import make_transactions, write_pdf
from pipeline import Pipeline


@pytest.fixture(scope='module')
def synthetic(tmp_path_factory):
    d = tmp_path_factory.mktemp('syn')
    tx, opening = make_transactions(n=75, seed=11)
    pdf = write_pdf(d / 'statement.pdf', tx, opening)
    res = Pipeline(Settings()).run(pdf, d / 'work')
    return tx, opening, res


def test_all_rows_extracted_exactly(synthetic):
    truth, opening, res = synthetic
    assert res.source_type == 'text'
    assert res.bank == 'Sacombank'
    assert len(res.transactions) == len(truth)
    for want, got in zip(truth, res.transactions):
        assert got.booking_date == want['booking_date'], got.stt
        assert got.value_date == want['value_date'], got.stt
        assert got.booking_time == want['time'], got.stt
        assert got.txn_id == want['txn_id'], got.stt
        assert got.description == want['description'], got.stt
        assert (got.debit, got.credit, got.balance) == (want['debit'], want['credit'], want['balance']), got.stt


def test_reconciliation_passes(synthetic):
    truth, opening, res = synthetic
    rec = res.reconciliation
    assert rec.opening_balance == opening
    assert rec.total_debit == rec.total_debit_printed
    assert rec.total_credit == rec.total_credit_printed
    assert rec.closing_balance == rec.closing_printed == truth[-1]['balance']
    failed = [c for c in rec.checks if not c.ok]
    assert not failed, failed
    assert all(t.status == 'OK' for t in res.transactions)
