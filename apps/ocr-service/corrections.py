"""Human corrections to a finished result: light imports only.

The worker's main process applies corrections; it must not load the OCR libraries (OpenCV, ONNX),
which only the per-job process (jobrunner.py) needs.
"""
import re
from datetime import datetime

from models import Money, StatementResult
from validators.balance import chain_failures
from validators.reconciliation import reconcile


def _date(s):
    try:
        return datetime.strptime(s, '%d/%m/%Y').date()
    except (TypeError, ValueError):
        return None


def apply_corrections(res: StatementResult, corrections):
    """Apply human corrections [{stt, cell, value}] and re-run the checks.

    A confirmed cell is never overwritten by the pipeline again. Rows still
    failing the balance equation after the edits are re-flagged.
    """
    Money.decimals = res.decimals            # notes and checks print amounts of this statement
    by_stt = {t.stt: t for t in res.transactions}
    for c in corrections:
        t = by_stt[int(c['stt'])]
        cell, val = c['cell'], c.get('value')
        if cell in ('debit', 'credit', 'balance'):
            val = None if val in (None, '') else int(re.sub(r'[^\d]', '', str(val)))
            if cell in ('debit', 'credit') and val is not None:
                setattr(t, 'credit' if cell == 'debit' else 'debit', None)
        elif cell in ('booking_date', 'value_date'):
            val = _date(val) if isinstance(val, str) else val
        setattr(t, 'booking_time' if cell == 'time' else cell, val)
        if cell not in t.confirmed_cells:
            t.confirmed_cells.append(cell)
        t.review_cells = [x for x in t.review_cells if x != cell]
        t.notes.append(f'Người dùng xác nhận ô {cell}.')
        if not t.review_cells:
            t.status = 'CONFIRMED'
    # re-check the chain with the edited values
    fails = set(chain_failures(res.transactions, res.reconciliation.opening_balance))
    for i in fails:
        t = res.transactions[i]
        if t.status != 'REVIEW':
            t.status = 'REVIEW'
            t.notes.append('Sau khi chỉnh sửa, số dư vẫn không khớp công thức.')
        if 'balance' not in t.review_cells:
            t.review_cells.append('balance')
    rec = res.reconciliation
    footer = {'total_debit': rec.total_debit_printed, 'total_credit': rec.total_credit_printed,
              'ending_balance': rec.closing_printed}
    res.reconciliation = reconcile(res.transactions, rec.opening_balance, rec.opening_source, footer,
                                   rec.opening_printed_ocr)
    return res
