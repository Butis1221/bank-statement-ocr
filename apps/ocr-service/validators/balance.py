"""Rule 1: Balance_i = Balance_{i-1} + Credit_i - Debit_i, and how failures are resolved.

Resolution order for a failing row (never "make the numbers fit" silently):
  1. Second OCR pass on the row's amount and balance cells (several image
     variants, two engines). Accept only a reading that satisfies the equation;
     the row is marked FIXED with the cells that changed.
  2. Bridge: when balances are unreadable (stamp over the column) but the
     amounts of a run of rows are readable, carry the balance forward through
     the run; accept only if it closes exactly on a later, clearly read balance.
     Rows get REVIEW with the computed value as a *suggestion*.
  3. Single wrong amount: if the row's balance is confirmed by the next row,
     propose |balance - previous balance| as the amount; REVIEW.
  4. Otherwise REVIEW with no suggestion: a human enters the value.
"""
from typing import Callable

from models import money_text

MAX_BRIDGE = 6


def signed_amount(debit, credit):
    """credit - debit, or None when the row does not have exactly one amount."""
    if (debit is None) == (credit is None):
        return None
    return (credit or 0) - (debit or 0)


def chain_failures(txs, opening):
    """Indexes of rows where the balance equation does not hold."""
    bad = []
    prev = opening
    for i, t in enumerate(txs):
        s = signed_amount(t.debit, t.credit)
        if t.balance is None or s is None or prev is None or prev + s != t.balance:
            bad.append(i)
        prev = t.balance if t.balance is not None else (prev + s if prev is not None and s is not None else None)
    return bad


def _first_pass(t):
    r = t.ocr_raw
    return r.get('debit'), r.get('credit'), r.get('balance')


def _mark_review(t, cell, suggestion, note):
    t.status = 'REVIEW'
    if cell not in t.review_cells:
        t.review_cells.append(cell)
    if suggestion is not None:
        t.suggestions[cell] = suggestion
    t.notes.append(note)


def resolve(txs, opening, candidates: Callable[[int, str], dict] | None = None, closing=None):
    """Apply the resolution order above, in place. `candidates(i, col)` returns
    {value: [sources]} from the second OCR pass, or {} when not available. `closing`: the printed closing
    balance, which ends the chain like a clearly read balance after the last row."""
    candidates = candidates or (lambda i, col: {})
    n = len(txs)
    prev = opening
    i = 0
    while i < n:
        t = txs[i]
        d, c, b = _first_pass(t)
        s = signed_amount(d, c)
        if prev is None:
            # no balance to start from (opening not printed / not read, and row 1 cannot give it): this row
            # cannot be checked; keep what was read, ask a human, and start the chain from its balance
            t.debit, t.credit, t.balance = d, c, b
            _mark_review(t, 'balance', None, 'Chưa có số dư trước đó (số dư đầu kỳ không đọc được) để kiểm tra dòng này.')
            if s is None and 'debit' not in t.review_cells:
                t.review_cells.append('debit')
            prev = b
            i += 1
            continue
        if b is not None and s is not None and prev + s == b:
            t.debit, t.credit, t.balance = d, c, b
            prev = b
            i += 1
            continue

        # 1. second OCR pass
        B = {k: list(v) for k, v in candidates(i, 'balance').items()}
        AD = {k: list(v) for k, v in candidates(i, 'debit').items()}
        AC = {k: list(v) for k, v in candidates(i, 'credit').items()}
        if b is not None:
            B.setdefault(b, []).append('pass1')
        if d is not None:
            AD.setdefault(d, []).append('pass1')
        if c is not None:
            AC.setdefault(c, []).append('pass1')
        sols = []
        for bv, bs in B.items():
            for av, as_ in AD.items():
                if prev - av == bv:
                    sols.append((len(bs) + len(as_), 'debit', av, bv))
            for av, as_ in AC.items():
                if prev + av == bv:
                    sols.append((len(bs) + len(as_), 'credit', av, bv))
        if sols:
            sols.sort(reverse=True)
            _, side, av, bv = sols[0]
            t.debit = av if side == 'debit' else None
            t.credit = av if side == 'credit' else None
            t.balance = bv
            changed = [k for k, old in (('debit', d), ('credit', c), ('balance', b)) if getattr(t, k) != old]
            if changed:
                t.status = 'FIXED'
                t.fixed_cells = changed
                t.notes.append('Lần đọc 1 sai/thiếu ở ô ' + ', '.join(changed) +
                               '; lần đọc 2 (ảnh tăng cường, 2 engine) cho giá trị khớp công thức số dư.')
            prev = bv
            i += 1
            continue

        # 2. bridge a run of unreadable balances
        acc = prev
        closed_at = None
        for j in range(i, min(i + MAX_BRIDGE, n)):
            dj, cj, bj = _first_pass(txs[j])
            sj = signed_amount(dj, cj)
            if sj is None:
                break
            acc += sj
            if j > i and bj is not None and bj == acc:
                closed_at = j
                break
            if j == n - 1 and bj is None and closing is not None and acc == closing:
                closed_at = n                        # closes on the printed closing balance
                break
        if closed_at is not None:
            run_bal = prev
            for k in range(i, closed_at):
                tk = txs[k]
                dk, ck, bk = _first_pass(tk)
                run_bal += signed_amount(dk, ck)
                tk.debit, tk.credit, tk.balance = dk, ck, run_bal
                if run_bal == 0 and bk is None and not tk.ocr_raw.get('balance_text'):
                    # nothing printed in the cell and the balance comes to exactly zero: banks leave a zero
                    # balance blank. Both ends of the chain are read clearly, so the zero is certain.
                    tk.notes.append('Ô số dư để trống trên sao kê (số dư bằng 0); đã điền 0, khớp chính xác với '
                                    'số dư dòng trước và sau.')
                    continue
                if bk is not None and str(run_bal).startswith(str(bk)):
                    seen = f'OCR chỉ đọc được một phần "{money_text(bk)}" (khớp phần đầu).'
                elif bk is None:
                    seen = 'OCR không đọc được ô này (con dấu/nhiễu che).'
                else:
                    seen = f'OCR đọc được "{money_text(bk)}".'
                _mark_review(tk, 'balance', run_bal,
                             f'Số dư đề xuất {money_text(run_bal)}: lấy số dư dòng {i} cộng/trừ các số tiền đọc rõ, '
                             f'khép kín chính xác với ' + (f'số dư đọc rõ ở dòng {closed_at + 1}' if closed_at < n
                                                           else 'số dư cuối kỳ in trên sao kê') + f'. {seen} '
                             f'Cần đối chiếu ảnh gốc.')
            prev = txs[closed_at - 1].balance
            i = closed_at
            continue

        # 3. balance confirmed by next row -> amount is the wrong cell
        nxt = txs[i + 1] if i + 1 < n else None
        if b is not None and nxt is not None:
            nd, nc, nb = _first_pass(nxt)
            ns = signed_amount(nd, nc)
            if nb is not None and ns is not None and b + ns == nb and b != prev:
                val = abs(b - prev)
                side = 'debit' if b < prev else 'credit'
                t.debit = val if side == 'debit' else None
                t.credit = val if side == 'credit' else None
                t.balance = b
                raw = d if d is not None else c
                _mark_review(t, side, val,
                             f'Số tiền OCR đọc được "{raw}" không khớp; đề xuất {money_text(val)} = chênh lệch số dư '
                             f'(số dư dòng này được dòng sau xác nhận). Cần đối chiếu ảnh gốc.')
                prev = b
                i += 1
                continue

        # 4. unresolved
        t.debit, t.credit, t.balance = d, c, b
        cells = ['balance'] + (['debit'] if d is not None else []) + (['credit'] if c is not None else [])
        if d is None and c is None:
            cells.append('debit')
        t.status = 'REVIEW'
        for cell in cells:
            if cell not in t.review_cells:
                t.review_cells.append(cell)
        t.notes.append('Không xác minh được số tiền/số dư bằng OCR — cần nhập tay.')
        if b is not None:
            prev = b
        elif s is not None:
            prev = prev + s
        i += 1
    return txs
