"""Generate a synthetic Sacombank-style statement (text PDF) with known ground truth.

All names and numbers are random: safe to commit, unlike real statements.
Can also render a noisy "scanned" copy for OCR benchmarks (see make_scanned).
"""
import random
from datetime import date, datetime, timedelta

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

PT = 72 / 300.0          # layout below is in 300-DPI pixels, like the real scan
ROW = 97
NAMES = ['Nguyen van An', 'Tran thi Binh', 'Le van Cuong', 'Pham thi Dung', 'Vo thanh Em', 'Dang van Phuc']
KINDS = ['Long ga phe thai ngay {d} . {n} CKN {k}-', 'Cui dot lo hoi ngay {d} . {n}-',
         'Thanh toan hoa don so {k} ngay {d} . Cong ty {n}']


def make_transactions(n=60, seed=7, opening=85_581_770, start=date(2026, 7, 1)):
    rnd = random.Random(seed)
    tx, bal, day = [], opening, start
    for i in range(n):
        if rnd.random() < 0.3:
            day += timedelta(days=1)
        t = datetime(day.year, day.month, day.day, 8, 0) + timedelta(seconds=rnd.randint(0, 9 * 3600))
        if rnd.random() < 0.15 or bal < 50_000_000:
            amt, debit = rnd.randint(50, 300) * 1_000_000, False
        else:
            amt, debit = rnd.randint(1_000, 30_000) * 1_000, True
        bal = bal - amt if debit else bal + amt
        doy = t.timetuple().tm_yday
        alnum = 'ABCDEFGHJKLMNPQRSTUVWXYZ0123456789'
        tx.append({
            'stt': i + 1, 'booking_date': t.date(), 'time': t.strftime('%H:%M:%S'), 'value_date': t.date(),
            'txn_id': f'FT{t:%y}{doy:03d}' + ''.join(rnd.choice(alnum) for _ in range(5)),
            'description': rnd.choice(KINDS).format(d=f'{rnd.randint(1, 28)}/6/2026', n=rnd.choice(NAMES),
                                                    k=rnd.randint(100000, 999999)),
            'debit': amt if debit else None, 'credit': None if debit else amt, 'balance': bal,
        })
    return tx, opening


def _text(c, x, y, s, size=7, right=False):
    c.setFont('Helvetica', size)
    X, Y = x * PT, A4[1] - y * PT
    (c.drawRightString if right else c.drawString)(X, Y, s)


def write_pdf(path, tx, opening, per_page=30):
    c = canvas.Canvas(str(path), pagesize=A4)
    period_from, period_to = tx[0]['booking_date'].replace(day=1), max(date(2026, 9, 30), tx[-1]['value_date'])
    pages = [tx[i:i + per_page] for i in range(0, len(tx), per_page)]
    for pi, chunk in enumerate(pages):
        y = 230
        if pi == 0:
            _text(c, 120, 260, 'SACOMBANK', 16)
            _text(c, 870, 160, 'SO PHU TK TIEN GUI KHONG KY HAN', 12)
            _text(c, 870, 265, f'Tu ngay: {period_from:%d/%m/%Y} Den ngay: {period_to:%d/%m/%Y}', 9)
            _text(c, 155, 430, 'So tai khoan/ Account no:', 9); _text(c, 690, 430, '060324600000', 9)
            _text(c, 155, 520, 'Ten khach hang/ Account holder:', 9); _text(c, 780, 520, 'CONG TY TNHH MAU', 9)
            _text(c, 155, 615, 'So du dau ky/ Opening balance:', 9); _text(c, 900, 615, f'{opening:,}', 9)
            _text(c, 155, 710, 'Ma tien te/ Currency:', 9); _text(c, 640, 710, 'VND', 9)
            for x, s in [(140, 'No'), (225, 'Booking'), (390, 'Value date'), (645, 'Txn ID'), (1160, 'Description'),
                         (1700, 'Debit'), (1915, 'Credit'), (2110, 'Balance')]:
                _text(c, x, 880, s, 8)
            y = 950
        for t in chunk:
            _text(c, 150, y + 10, str(t['stt']))
            _text(c, 205, y, f"{t['booking_date']:%d/%m/%Y}")
            _text(c, 222, y + 42, t['time'])
            _text(c, 400, y, f"{t['value_date']:%d/%m/%Y}")
            _text(c, 585, y, t['txn_id'])
            words, line, lines = t['description'].split(' '), '', []
            for w in words:
                if len(line) + len(w) > 46:
                    lines.append(line.strip()); line = ''
                line += w + ' '
            lines.append(line.strip())
            for k, ln in enumerate(lines):
                _text(c, 850, y + k * 38, ln)
            if t['debit']:
                _text(c, 1834, y - 20, f"{t['debit']:,}", right=True)
            if t['credit']:
                _text(c, 2058, y - 20, f"{t['credit']:,}", right=True)
            _text(c, 2320, y - 20, f"{t['balance']:,}", right=True)
            y += ROW
        if pi == len(pages) - 1:
            y += 60
            td = sum(t['debit'] or 0 for t in tx)
            tc = sum(t['credit'] or 0 for t in tx)
            _text(c, 1830, y, f'{td:,}', right=True)
            _text(c, 2058, y, f'{tc:,}', right=True)
            _text(c, 570, y + 40, 'Cong phat sinh trong ky/Total recorded amount:', 9)
            _text(c, 2058, y + 120, f"{tx[-1]['balance']:,}", right=True)
            _text(c, 630, y + 120, 'So du cuoi ky/Ending balance:', 9)
        c.showPage()
    c.save()
    return path


def make_scanned(text_pdf, out_pdf, dpi=300, seed=1, skew=0.6, noise=12, turn=0):
    """A noisy image-only copy of a text PDF, like a statement that was printed and scanned.

    Every page is rendered at `dpi`, turned slightly (up to `skew` degrees), given grain and a little
    blur, saved as JPEG and put in a PDF without a text layer, so the pipeline must OCR it.
    """
    import io as _io

    import numpy as np
    import pypdfium2 as pdfium
    from PIL import Image, ImageFilter

    rnd = random.Random(seed)
    pages = []
    doc = pdfium.PdfDocument(str(text_pdf))
    for i in range(len(doc)):
        img = doc[i].render(scale=dpi / 72).to_pil().convert('L')
        img = img.rotate(rnd.uniform(-skew, skew), resample=Image.BICUBIC, expand=False, fillcolor=255)
        if turn:                                     # fed into the scanner sideways / upside down (clockwise degrees)
            img = img.rotate(-turn, expand=True, fillcolor=255)
        a = np.asarray(img, dtype=np.int16)
        a = a + np.random.default_rng(seed + i).normal(0, noise, a.shape).astype(np.int16)
        img = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(0.6))
        buf = _io.BytesIO()
        img.save(buf, 'JPEG', quality=70)
        pages.append(Image.open(buf))
    pages[0].save(str(out_pdf), 'PDF', save_all=True, append_images=pages[1:], resolution=dpi)
    return out_pdf


if __name__ == '__main__':
    import sys
    t, o = make_transactions()
    write_pdf(sys.argv[1] if len(sys.argv) > 1 else 'synthetic.pdf', t, o)
