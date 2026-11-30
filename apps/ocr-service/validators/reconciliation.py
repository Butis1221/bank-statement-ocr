"""Rules 2-4: statement-level totals and opening/closing balance."""
from models import Check, Reconciliation, money_text

from .balance import chain_failures, signed_amount
from .transaction import check_sequence


def derive_opening(txs, printed=None):
    """Opening balance: the printed value if it agrees with row 1, else derived from row 1."""
    if not txs:
        return printed, 'printed'
    t = txs[0]
    d, c, b = t.ocr_raw.get('debit'), t.ocr_raw.get('credit'), t.ocr_raw.get('balance')
    s = signed_amount(d, c)
    derived = b - s if (b is not None and s is not None) else None
    if printed is not None and derived is not None and printed == derived:
        return printed, 'Đọc trên sao kê, khớp với giao dịch 1'
    if derived is not None:
        return derived, 'Suy ra từ giao dịch 1 (số dư − số tiền), vì ô số dư đầu kỳ đọc không rõ'
    return printed, 'Đọc trên sao kê (chưa xác nhận)'


def reconcile(txs, opening, opening_source, footer, opening_ocr_text=None):
    rec = Reconciliation(opening_balance=opening, opening_source=opening_source,
                         opening_printed_ocr=opening_ocr_text)
    rec.total_debit = sum(t.debit or 0 for t in txs)
    rec.total_credit = sum(t.credit or 0 for t in txs)
    rec.closing_balance = txs[-1].balance if txs else opening
    rec.total_debit_printed = footer.get('total_debit')
    rec.total_credit_printed = footer.get('total_credit')
    rec.closing_printed = footer.get('ending_balance')

    fails = chain_failures(txs, opening)
    rec.checks.append(Check(name='Số dư từng giao dịch (Rule 1)', ok=not fails,
                            detail=f'{len(txs) - len(fails)}/{len(txs)} dòng khớp công thức'
                                   + (f'; lệch ở dòng {", ".join(str(i + 1) for i in fails[:20])}' if fails else '')))

    calc_close = (opening or 0) + rec.total_credit - rec.total_debit
    # many statements print no totals: then every amount is still proven by the balance of its own row and
    # by the printed closing balance, so a missing total is not a failure
    proven = bool(txs) and not fails and rec.closing_printed is not None and calc_close == rec.closing_printed

    def cmp(name, calc, printed, total=False):
        if printed is None and total and proven:
            rec.checks.append(Check(name=name, ok=True, detail=f'Tính được {money_text(calc)}; sao kê không in (hoặc không đọc được) '
                                                               'số tổng này, nhưng từng số tiền đã khớp số dư từng dòng và số dư cuối kỳ'))
        elif printed is None:
            rec.checks.append(Check(name=name, ok=False, detail=f'Tính được {money_text(calc)}; không đọc được số in trên sao kê'))
        else:
            rec.checks.append(Check(name=name, ok=calc == printed,
                                    detail=f'Tính được {money_text(calc)} — sao kê in {money_text(printed)}'
                                           + ('' if calc == printed else f' — lệch {money_text(calc - printed)}')))

    cmp('Tổng tiền rút (Rule 2)', rec.total_debit, rec.total_debit_printed, total=True)
    cmp('Tổng tiền gửi (Rule 3)', rec.total_credit, rec.total_credit_printed, total=True)
    cmp('Số dư cuối kỳ = đầu kỳ + Σgửi − Σrút (Rule 4)', calc_close, rec.closing_printed)

    n_read, n_match, last = check_sequence(txs)
    seq_ok = last is None or last == len(txs)
    rec.checks.append(Check(name='Số giao dịch / STT (Rule 5)', ok=seq_ok,
                            detail=f'Trích xuất {len(txs)} giao dịch; STT cuối in trên sao kê: {last if last is not None else "không đọc được"}; '
                                   f'{n_match}/{n_read} STT đọc được khớp vị trí'))
    ids = [t.txn_id for t in txs if t.txn_id and any(ch.isdigit() for ch in t.txn_id)]   # "BANKNETIBFT": a channel
    dup = len(ids) - len(set(ids))
    rec.checks.append(Check(name='Giao dịch trùng Số GD (Rule 5)', ok=dup == 0, detail=f'{dup} mã trùng'))
    review = [t for t in txs if t.status == 'REVIEW']
    rec.checks.append(Check(name='Ô cần người kiểm tra', ok=not review,
                            detail=f'{sum(len(t.review_cells) for t in review)} ô ở {len(review)} giao dịch'))
    return rec
