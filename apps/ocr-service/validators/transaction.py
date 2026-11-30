"""Rule 5: data integrity checks that the balance equation cannot catch."""
from collections import Counter
from datetime import timedelta


def _flag(t, cell, note):
    if t.status != 'REVIEW':
        t.status = 'REVIEW'
    if cell not in t.review_cells:
        t.review_cells.append(cell)
    t.notes.append(note)


def check_dates(txs, period_from=None, period_to=None, fields=None):
    """Valid dates, inside the statement period, booking dates never decreasing.
    `fields`: the columns this statement has (None: all); a missing column is not an error."""
    has = (lambda f: True) if fields is None else (lambda f: f in fields)
    last = None
    for t in txs:
        if t.booking_date is None and 'booking_date' not in t.confirmed_cells:
            _flag(t, 'booking_date', 'Không đọc được Ngày GD hợp lệ.')
        if has('value_date') and t.value_date is None and 'value_date' not in t.confirmed_cells:
            _flag(t, 'value_date', 'Không đọc được Ngày HL hợp lệ.')
        if t.booking_date:
            if last and t.booking_date < last and 'booking_date' not in t.confirmed_cells:
                _flag(t, 'booking_date', f'Ngày GD {t.booking_date:%d/%m/%Y} nhỏ hơn dòng trước.')
            last = t.booking_date
        if period_from and period_to and t.value_date and 'value_date' not in t.confirmed_cells:
            if not (period_from <= t.value_date <= period_to):
                _flag(t, 'value_date', f'Ngày HL {t.value_date:%d/%m/%Y} nằm ngoài kỳ sao kê.')
        if period_from and period_to and t.booking_date and 'booking_date' not in t.confirmed_cells:
            if not (period_from <= t.booking_date <= period_to + timedelta(days=7)):
                _flag(t, 'booking_date', f'Ngày GD {t.booking_date:%d/%m/%Y} nằm ngoài kỳ sao kê.')
        if has('time') and t.booking_time is None and 'time' not in t.confirmed_cells:
            _flag(t, 'time', 'Không đọc được giờ giao dịch.')


def check_txn_ids(txs, adapter, min_score=0.80, fields=None):
    """Format + date code embedded in the id (bank specific) + duplicates."""
    if fields is not None and 'txn_id' not in fields:
        return
    # a reference column the bank fills only for some transactions (Agribank "Số tham chiếu"): an empty cell
    # is printed empty, not unread
    often_blank = sum(1 for t in txs if not t.txn_id) >= max(2, 0.3 * len(txs))
    for t in txs:
        if 'txn_id' in t.confirmed_cells:
            continue
        if not t.txn_id:
            if not often_blank:
                _flag(t, 'txn_id', 'Không đọc được Số GD.')
            continue
        ok = adapter.txn_id_date_ok(t.txn_id, t.booking_date, t.value_date)
        if ok is False:
            _flag(t, 'txn_id', f'Số GD "{t.txn_id}" sai định dạng hoặc mã ngày không khớp Ngày GD/HL.')
        elif t.confidence.get('txn_id', 1.0) < min_score:
            _flag(t, 'txn_id', f'Số GD đọc với độ tin cậy thấp ({t.confidence["txn_id"]:.2f}).')
    counts = Counter(t.txn_id for t in txs if t.txn_id)
    for t in txs:
        # a value without digits ("BANKNETIBFT") names a channel, it is not a transaction number
        if t.txn_id and counts[t.txn_id] > 1 and any(ch.isdigit() for ch in t.txn_id) and 'txn_id' not in t.confirmed_cells:
            _flag(t, 'txn_id', f'Số GD "{t.txn_id}" xuất hiện {counts[t.txn_id]} lần (giao dịch trùng?).')


def check_sequence(txs):
    """STT as printed vs position. Returns (n_read, n_matching, last_printed)."""
    read = [t for t in txs if t.stt_printed is not None]
    match = [t for t in read if t.stt_printed == t.stt]
    last = txs[-1].stt_printed if txs else None
    return len(read), len(match), last
