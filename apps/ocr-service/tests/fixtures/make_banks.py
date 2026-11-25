"""Synthetic statements in the layouts of several kinds of bank, with known ground truth.

They exercise the generic column reader (parsers/column_table.py), not any real bank's exact form:
  vcb : bilingual titles on two lines, no ruling lines, row number + document number, description last
  tcb : one-line bilingual titles, rules between rows only, a partner column, dots as thousand separator,
        header on page 1 only, opening / totals / closing as rows of the table
  tpb : one signed amount column (+/-), date and time in one cell, opening and closing outside the table
  acb : full grid, a group title ("Số tiền" over "Rút ra | Gửi vào"), value + booking date, time under
        the date, amounts with ".00"
All names and numbers are made up. Text is in Vietnamese when a font with Vietnamese letters is found.
"""
import random
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

FONTS = ['/System/Library/Fonts/Supplemental/Arial.ttf', '/Library/Fonts/Arial Unicode.ttf',
         '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf', '/usr/share/fonts/dejavu/DejaVuSans.ttf',
         'C:/Windows/Fonts/arial.ttf']
_font = None


def font():
    """(font name, unicode ok)"""
    global _font
    if _font is None:
        for f in FONTS:
            if Path(f).exists():
                pdfmetrics.registerFont(TTFont('StmtFont', f))
                _font = ('StmtFont', True)
                break
        else:
            _font = ('Helvetica', False)
    return _font


def txt(s):
    return s if font()[1] else unicodedata.normalize('NFD', s).replace('đ', 'd').replace('Đ', 'D').encode('ascii', 'ignore').decode()


NAMES = ['Nguyễn Văn An', 'Trần Thị Bình', 'Lê Văn Cường', 'Phạm Thị Dung', 'Võ Thành Em', 'Đặng Văn Phúc']
COMPANIES = ['CÔNG TY TNHH AN PHÁT', 'CÔNG TY CP MINH LONG', 'HỘ KINH DOANH HOA SEN', 'CÔNG TY TNHH BẾN THÀNH']
KINDS = ['Chuyển tiền cho {n} thanh toán tiền hàng đợt {k}', 'Thanh toán hóa đơn điện tháng {m}',
         'Phí quản lý tài khoản', '{c} thanh toán hợp đồng số {k} ngày {d}', 'Nộp thuế GTGT quý {q}',
         'Rút tiền mặt tại quầy', 'Lãi tiền gửi tháng {m}', 'Hoàn tiền đơn hàng {k} của {n}']


def make_transactions(n=40, seed=3, opening=85_581_770, start=date(2026, 7, 1)):
    rnd = random.Random(seed)
    tx, bal, day = [], opening, start
    for i in range(n):
        if rnd.random() < 0.4:
            day += timedelta(days=rnd.randint(1, 2))
        t = datetime(day.year, day.month, day.day, 8, 0) + timedelta(seconds=rnd.randint(0, 9 * 3600))
        credit = rnd.random() < 0.35 or bal < 60_000_000
        amt = rnd.randint(20, 400) * 1_000_000 if credit else rnd.randint(1, 30_000) * 1_000
        bal = bal + amt if credit else bal - amt
        desc = rnd.choice(KINDS).format(n=rnd.choice(NAMES), c=rnd.choice(COMPANIES), k=rnd.randint(1000, 99999),
                                        m=f'{rnd.randint(1, 12):02d}', d=f'{rnd.randint(1, 28):02d}/06/2026',
                                        q=rnd.randint(1, 4))
        tx.append({'booking_date': t.date(), 'time': t.strftime('%H:%M:%S'),
                   'value_date': t.date() + timedelta(days=1 if rnd.random() < 0.1 else 0),
                   'txn_id': f'{rnd.randint(1000, 9999)}.{rnd.randint(10000, 99999)}',
                   'partner': rnd.choice(NAMES + COMPANIES), 'description': txt(desc),
                   'debit': None if credit else amt, 'credit': amt if credit else None, 'balance': bal})
    return tx, opening


# ---------------------------------------------------------------------- drawing
class Page:
    def __init__(self, c, size=7.0):
        self.c, self.size = c, size

    def text(self, x, y, s, size=None, align='left', bold=False):
        name = font()[0]
        size = size or self.size
        self.c.setFont(name, size)
        s = txt(s)
        X, Y = x, A4[1] - y
        if align == 'right':
            self.c.drawRightString(X, Y, s)
        elif align == 'center':
            self.c.drawCentredString(X, Y, s)
        else:
            self.c.drawString(X, Y, s)

    def width(self, s, size=None):
        return pdfmetrics.stringWidth(txt(s), font()[0], size or self.size)

    def wrap(self, s, w):
        lines, cur = [], ''
        for word in s.split(' '):
            cand = (cur + ' ' + word).strip()
            if cur and self.width(cand) > w:
                lines.append(cur)
                cur = word
            else:
                cur = cand
        return lines + [cur]

    def hline(self, x0, x1, y, w=0.4):
        self.c.setLineWidth(w)
        self.c.line(x0, A4[1] - y, x1, A4[1] - y)

    def vline(self, x, y0, y1, w=0.4):
        self.c.setLineWidth(w)
        self.c.line(x, A4[1] - y0, x, A4[1] - y1)


def money(v, sep=',', dec=False):
    if v is None:
        return ''
    s = f'{v:,}'.replace(',', sep)
    return s + ('.00' if dec else '')


# column: (title lines, x0, x1, align, value(tx) -> str or list of lines)
LAYOUTS = {}


def layout(name):
    def deco(f):
        LAYOUTS[name] = f
        return f
    return deco


@layout('vcb')
def vcb(tx, opening, path, per_page=26):
    cols = [
        (['STT', 'No.'], 28, 48, 'center', lambda t: str(t['stt'])),
        (['Ngày GD', 'Trans. Date'], 50, 100, 'center', lambda t: f"{t['booking_date']:%d/%m/%Y}"),
        (['Số CT', 'Doc No'], 104, 152, 'left', lambda t: t['txn_id']),
        (['Ghi nợ', 'Debit'], 156, 226, 'right', lambda t: money(t['debit'])),
        (['Ghi có', 'Credit'], 230, 300, 'right', lambda t: money(t['credit'])),
        (['Số dư', 'Balance'], 304, 378, 'right', lambda t: money(t['balance'])),
        (['Nội dung chi tiết', 'Transactions in detail'], 386, 568, 'wrap', lambda t: t['description']),
    ]

    def top(p, first):
        if first:
            p.text(28, 40, 'NGÂN HÀNG TMCP NGOẠI THƯƠNG VIỆT NAM', 10)
            p.text(297, 66, 'SAO KÊ TÀI KHOẢN / ACCOUNT STATEMENT', 12, 'center')
            p.text(28, 92, 'Số tài khoản / Account No: 0071000123456', 8)
            p.text(28, 104, 'Tên tài khoản / Account name: CÔNG TY TNHH MẪU', 8)
            p.text(28, 116, 'Loại tiền / Currency: VND', 8)
            p.text(300, 92, f"Từ ngày {tx[0]['booking_date'].replace(day=1):%d/%m/%Y} đến ngày 30/09/2026", 8)
            p.text(300, 104, f'Số dư đầu kỳ / Opening balance: {money(opening)}', 8)
            return 140
        return 40

    def bottom(p, y):
        td = sum(t['debit'] or 0 for t in tx)
        tc = sum(t['credit'] or 0 for t in tx)
        p.text(50, y + 6, 'Tổng phát sinh / Total')
        p.text(226, y + 6, money(td), align='right')
        p.text(300, y + 6, money(tc), align='right')
        p.text(28, y + 26, f"Số dư cuối kỳ / Closing balance: {money(tx[-1]['balance'])}", 8)
    _draw(tx, path, cols, top, bottom, per_page, header_every_page=True, rules='none')


@layout('tcb')
def tcb(tx, opening, path, per_page=22):
    cols = [
        (['Ngày giao dịch/Transaction Date'], 28, 92, 'left', lambda t: f"{t['booking_date']:%d/%m/%Y}"),
        (['Đối tác/Remitter'], 96, 190, 'wrap', lambda t: t['partner']),
        (['Diễn giải/Details'], 194, 352, 'wrap', lambda t: t['description']),
        (['Nợ/Debit'], 356, 422, 'right', lambda t: money(t['debit'], '.')),
        (['Có/Credit'], 426, 492, 'right', lambda t: money(t['credit'], '.')),
        (['Số dư/Balance'], 496, 568, 'right', lambda t: money(t['balance'], '.')),
    ]

    def top(p, first):
        if not first:
            return 40
        p.text(28, 40, 'TECHCOMBANK', 14)
        p.text(297, 70, 'SAO KÊ TÀI KHOẢN', 12, 'center')
        p.text(28, 96, 'Chủ tài khoản: CÔNG TY TNHH MẪU', 8)
        p.text(28, 108, 'Số tài khoản: 19036612345017', 8)
        p.text(300, 96, f"Kỳ sao kê: {tx[0]['booking_date'].replace(day=1):%d/%m/%Y} - 30/09/2026", 8)
        p.text(300, 108, 'Đơn vị tiền: VND', 8)
        return 130

    def first_row(p, y):
        p.text(194, y, 'Số dư đầu kỳ')
        p.text(568, y, money(opening, '.'), align='right')
        return y + 14

    def bottom(p, y):
        td = sum(t['debit'] or 0 for t in tx)
        tc = sum(t['credit'] or 0 for t in tx)
        p.text(194, y + 8, 'Tổng cộng')
        p.text(422, y + 8, money(td, '.'), align='right')
        p.text(492, y + 8, money(tc, '.'), align='right')
        p.hline(28, 568, y + 12)
        p.text(194, y + 22, 'Số dư cuối kỳ')
        p.text(568, y + 22, money(tx[-1]['balance'], '.'), align='right')
    _draw(tx, path, cols, top, bottom, per_page, header_every_page=False, rules='rows', first_row=first_row)


@layout('tpb')
def tpb(tx, opening, path, per_page=28):
    def signed(t):
        return f"-{money(t['debit'])}" if t['debit'] else f"+{money(t['credit'])}"
    cols = [
        (['Ngày giao dịch'], 28, 108, 'left', lambda t: f"{t['booking_date']:%d-%m-%Y} {t['time']}"),
        (['Mã giao dịch'], 112, 170, 'left', lambda t: t['txn_id']),
        (['Mô tả'], 176, 398, 'wrap', lambda t: t['description']),
        (['Số tiền (VND)'], 404, 482, 'right', signed),
        (['Số dư (VND)'], 488, 568, 'right', lambda t: money(t['balance'])),
    ]

    def top(p, first):
        if not first:
            return 40
        p.text(28, 40, 'TPBank', 14)
        p.text(297, 70, 'SAO KÊ GIAO DỊCH TÀI KHOẢN', 12, 'center')
        p.text(28, 96, 'Tên khách hàng: NGUYỄN VĂN MẪU', 8)
        p.text(28, 108, 'Số tài khoản: 02345678901', 8)
        p.text(300, 96, f"Từ ngày: {tx[0]['booking_date'].replace(day=1):%d/%m/%Y}  Đến ngày: 30/09/2026", 8)
        p.text(300, 108, f'Số dư đầu kỳ: {money(opening)} VND', 8)
        return 132

    def bottom(p, y):
        p.text(300, y + 14, f"Số dư cuối kỳ: {money(tx[-1]['balance'])} VND", 8)
    _draw(tx, path, cols, top, bottom, per_page, header_every_page=True, rules='head')


@layout('acb')
def acb(tx, opening, path, per_page=20):
    cols = [
        (['Ngày hiệu lực'], 28, 82, 'center', lambda t: f"{t['value_date']:%d/%m/%Y}"),
        (['Ngày GD'], 82, 136, 'center', lambda t: [f"{t['booking_date']:%d/%m/%Y}", t['time']]),
        (['Số GD'], 136, 190, 'center', lambda t: t['txn_id']),
        (['Nội dung'], 190, 352, 'wrap', lambda t: t['description']),
        (['Rút ra'], 352, 422, 'right', lambda t: money(t['debit'], dec=True)),
        (['Gửi vào'], 422, 492, 'right', lambda t: money(t['credit'], dec=True)),
        (['Số dư'], 492, 568, 'right', lambda t: money(t['balance'], dec=True)),
    ]

    def top(p, first):
        if first:
            p.text(28, 40, 'NGÂN HÀNG TMCP Á CHÂU', 12)
            p.text(297, 70, 'SAO KÊ TÀI KHOẢN', 12, 'center')
            p.text(28, 96, 'Số tài khoản: 24681357', 8)
            p.text(28, 108, 'Tên tài khoản: CÔNG TY TNHH MẪU', 8)
            p.text(300, 96, f"Từ ngày {tx[0]['booking_date'].replace(day=1):%d/%m/%Y} đến ngày 30/09/2026", 8)
            p.text(300, 108, 'Loại tiền: VND', 8)
            return 132
        return 40

    def first_row(p, y):
        p.text(194, y, 'Số dư đầu kỳ')
        p.text(565, y, money(opening, dec=True), align='right')
        return y + 14

    def bottom(p, y):
        td = sum(t['debit'] or 0 for t in tx)
        tc = sum(t['credit'] or 0 for t in tx)
        p.text(194, y + 8, 'Cộng phát sinh')
        p.text(419, y + 8, money(td, dec=True), align='right')
        p.text(489, y + 8, money(tc, dec=True), align='right')
        p.text(194, y + 22, 'Số dư cuối kỳ')
        p.text(565, y + 22, money(tx[-1]['balance'], dec=True), align='right')
    _draw(tx, path, cols, top, bottom, per_page, header_every_page=True, rules='grid', first_row=first_row,
          group=('Số tiền', 352, 492))


def _draw(tx, path, cols, top, bottom, per_page, header_every_page, rules, first_row=None, group=None):
    for i, t in enumerate(tx):
        t['stt'] = i + 1
    c = canvas.Canvas(str(path), pagesize=A4)
    p = Page(c)
    chunks = [tx[i:i + per_page] for i in range(0, len(tx), per_page)]
    lh = 8.6
    x_min, x_max = cols[0][1], cols[-1][2]
    for pi, chunk in enumerate(chunks):
        y = top(p, pi == 0)
        table_top = y
        if pi == 0 or header_every_page:
            n_lines = max(len(col[0]) for col in cols) + (1 if group else 0)
            hh = n_lines * lh + 6
            for title, x0, x1, align, _ in cols:
                under = group and group[1] <= x0 and x1 <= group[2]
                if under:
                    lines, y_start = title, y + lh + 8
                else:
                    lines, y_start = title, y + (hh - len(title) * lh) / 2 + 6
                for k, ln in enumerate(lines):
                    p.text((x0 + x1) / 2, y_start + k * lh, ln, align='center')
            if group:
                p.text((group[1] + group[2]) / 2, y + 6.5, group[0], align='center')
                if rules == 'grid':
                    p.hline(group[1], group[2], y + lh + 0.5)
            y += hh
            if rules in ('head', 'rows', 'grid'):
                p.hline(x_min, x_max, table_top)
                p.hline(x_min, x_max, y)
            if pi == 0 and first_row:
                y = first_row(p, y + 9)
                if rules in ('rows', 'grid'):
                    p.hline(x_min, x_max, y - 4)
        y += 9
        for t in chunk:
            height = 1
            for title, x0, x1, align, value in cols:
                v = value(t)
                if align == 'wrap':
                    v = p.wrap(v, x1 - x0 - 6)
                lines = v if isinstance(v, list) else [v]
                for k, ln in enumerate(lines):
                    if not ln:
                        continue
                    yy = y + k * lh
                    if align in ('left', 'wrap'):
                        p.text(x0 + 3, yy, ln)
                    elif align == 'right':
                        p.text(x1 - 3, yy, ln, align='right')
                    else:
                        p.text((x0 + x1) / 2, yy, ln, align='center')
                height = max(height, len(lines))
            y += height * lh + 3.5
            if rules in ('rows', 'grid'):
                p.hline(x_min, x_max, y - 6.5)
        if pi == len(chunks) - 1:
            bottom(p, y)
        if rules == 'grid':
            for _, x0, _, _, _ in cols:
                p.vline(x0, table_top, y - 6.5)
            p.vline(x_max, table_top, y - 6.5)
        c.showPage()
    c.save()
    return path


def write(name, path, n=40, seed=3):
    tx, opening = make_transactions(n=n, seed=seed)
    LAYOUTS[name](tx, opening, path)
    return tx, opening


if __name__ == '__main__':
    import sys
    out = Path(sys.argv[1] if len(sys.argv) > 1 else '.')
    out.mkdir(parents=True, exist_ok=True)
    for name in LAYOUTS:
        write(name, out / f'{name}.pdf')
        print(out / f'{name}.pdf')
