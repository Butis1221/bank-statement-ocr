"""Financial Validation Engine: pure logic, no OCR needed."""
from models import Transaction
from validators.balance import chain_failures, resolve

OPEN = 1_000_000


def mk(rows):
    """rows: (debit, credit, balance) first-pass OCR readings."""
    out = []
    for i, (d, c, b) in enumerate(rows, 1):
        t = Transaction(stt=i, page=1)
        t.ocr_raw = {'debit': d, 'credit': c, 'balance': b}
        out.append(t)
    return out


TRUTH = [(100_000, None, 900_000), (None, 500_000, 1_400_000), (200_000, None, 1_200_000),
         (50_000, None, 1_150_000), (None, 10_000, 1_160_000), (60_000, None, 1_100_000)]


def changed_cells_are_marked(txs):
    for t in txs:
        for k in ('debit', 'credit', 'balance'):
            if getattr(t, k) != t.ocr_raw.get(k):
                assert k in t.fixed_cells or k in t.review_cells or \
                       (k in ('debit', 'credit') and (t.fixed_cells or t.review_cells)), (t.stt, k)


def test_clean_statement_passes():
    txs = resolve(mk(TRUTH), OPEN)
    assert all(t.status == 'OK' for t in txs)
    assert chain_failures(txs, OPEN) == []


def test_second_pass_fixes_misread_balance():
    rows = list(TRUTH)
    rows[2] = (200_000, None, 1_208_000)                   # 0 read as 8
    cands = {(2, 'balance'): {1_200_000: ['rapid:otsu', 'tess:up2']}}
    txs = resolve(mk(rows), OPEN, lambda i, col: cands.get((i, col), {}))
    assert txs[2].status == 'FIXED' and txs[2].fixed_cells == ['balance']
    assert txs[2].balance == 1_200_000
    assert chain_failures(txs, OPEN) == []
    changed_cells_are_marked(txs)


def test_second_pass_ignores_candidates_that_do_not_fit():
    rows = list(TRUTH)
    rows[2] = (200_000, None, None)
    cands = {(2, 'balance'): {1_300_000: ['rapid:up2']}}   # wrong reading: must not be accepted
    txs = resolve(mk(rows), OPEN, lambda i, col: cands.get((i, col), {}))
    assert txs[2].status == 'REVIEW'                        # bridged instead, as a suggestion
    assert txs[2].suggestions['balance'] == 1_200_000


def test_stamp_over_several_balances_is_bridged_as_review():
    rows = list(TRUTH)
    rows[1] = (None, 500_000, None)
    rows[2] = (200_000, None, 1_200)                        # partial read under a stamp
    rows[3] = (50_000, None, None)
    txs = resolve(mk(rows), OPEN)
    for i, want in ((1, 1_400_000), (2, 1_200_000), (3, 1_150_000)):
        assert txs[i].status == 'REVIEW'
        assert txs[i].balance == want and txs[i].suggestions['balance'] == want
    assert 'khớp phần đầu' in ' '.join(txs[2].notes)
    assert txs[4].status == 'OK'
    assert chain_failures(txs, OPEN) == []


def test_wrong_amount_with_confirmed_balance_is_suggested_not_fixed():
    rows = list(TRUTH)
    rows[3] = (5_000, None, 1_150_000)                      # amount lost a digit, balance fine
    txs = resolve(mk(rows), OPEN)
    assert txs[3].status == 'REVIEW' and txs[3].review_cells == ['debit']
    assert txs[3].suggestions['debit'] == 50_000


def test_unverifiable_row_is_left_for_a_human():
    rows = list(TRUTH)
    rows[2] = (None, None, None)
    rows[3] = (None, None, None)
    txs = resolve(mk(rows), OPEN)
    assert txs[2].status == 'REVIEW' and 'balance' in txs[2].review_cells
    assert not txs[2].suggestions


def test_no_opening_balance_does_not_crash():
    """A statement whose opening balance cannot be read (and row 1 has no amount) is checked from the
    first readable balance on, instead of failing the whole file."""
    from models import Transaction
    from validators.balance import resolve
    txs = [Transaction(stt=1, page=1, ocr_raw={'debit': None, 'credit': None, 'balance': 1_000_000}),
           Transaction(stt=2, page=1, ocr_raw={'debit': 200_000, 'credit': None, 'balance': 800_000}),
           Transaction(stt=3, page=1, ocr_raw={'debit': None, 'credit': None, 'balance': None}),
           Transaction(stt=4, page=1, ocr_raw={'debit': None, 'credit': 50_000, 'balance': 850_000})]
    resolve(txs, None)
    assert txs[0].status == 'REVIEW' and txs[0].balance == 1_000_000
    assert txs[1].status == 'OK' and txs[1].balance == 800_000
    assert txs[2].status == 'REVIEW'
    resolve([Transaction(stt=1, page=1, ocr_raw={'debit': None, 'credit': None, 'balance': None})], None)


def test_blank_zero_balance_is_filled_when_both_ends_prove_it():
    """Money in, the same money out: the bank leaves the zero balance blank (Vietcombank USD)."""
    rows = [(None, 500, 500), (500, None, None), (None, 300, 300), (300, None, None)]
    txs = resolve(mk(rows), 0, closing=0)
    assert [t.balance for t in txs] == [500, 0, 300, 0]
    assert all(t.status == 'OK' and not t.review_cells for t in txs)
    assert 'để trống' in txs[1].notes[0]
    assert chain_failures(txs, 0) == []


def test_unreadable_nonzero_balance_still_needs_a_human():
    rows = [(None, 500, 500), (200, None, None), (None, 300, 600)]
    txs = resolve(mk(rows), 0)
    assert txs[1].balance == 300 and txs[1].status == 'REVIEW' and 'balance' in txs[1].review_cells


def test_zero_with_ink_in_the_cell_still_needs_a_human():
    rows = [(None, 500, 500), (500, None, None), (None, 300, 300)]
    txs = mk(rows)
    txs[1].ocr_raw['balance_text'] = '8,0?'                    # something is printed there, just not readable
    resolve(txs, 0)
    assert txs[1].status == 'REVIEW'


def test_last_balance_closes_on_the_printed_closing_balance():
    rows = [(None, 500, 500), (None, 100, None)]
    txs = resolve(mk(rows), 0, closing=600)
    assert txs[1].balance == 600 and txs[1].status == 'REVIEW' and 'cuối kỳ' in txs[1].notes[0]
    assert resolve(mk(rows), 0, closing=700)[1].suggestions == {}
