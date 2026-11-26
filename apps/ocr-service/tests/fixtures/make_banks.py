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


def make_transactions(n=40, seed=3, opening=85_581_770, start=date(2026, 7, 1), cents=False):
    """cents=True: a foreign-currency account, every amount in cents (1234567 = 12,345.67)."""
    rnd = random.Random(seed)
    tx, bal, day = [], opening, start
    for i in range(n):
        if rnd.random() < 0.4:
            day += timedelta(days=rnd.randint(1, 2))
        t = datetime(day.year, day.month, day.day, 8, 0) + timedelta(seconds=rnd.randint(0, 9 * 3600))
        credit = rnd.random() < 0.35 or bal < (400_000 if cents else 60_000_000)
        amt = rnd.randint(20, 400) * 1_000_000 if credit else rnd.randint(1, 30_000) * 1_000
        if cents:
            amt = rnd.randint(50_000, 900_000) if credit else rnd.randint(101, 150_000)
        bal = bal + amt if credit else bal - amt
        desc = rnd.choice(KINDS).format(n=rnd.choice(NAMES), c=rnd.choice(COMPANIES), k=rnd.randint(1000, 99999),
                                        m=f'{rnd.randint(1, 12):02d}', d=f'{rnd.randint(1, 28):02d}/06/2026',
                                        q=rnd.randint(1, 4))
        tx.append({'seq': i, 'booking_date': t.date(), 'time': t.strftime('%H:%M:%S'),
                   'value_date': t.date() + timedelta(days=1 if rnd.random() < 0.1 else 0),
                   'txn_id': f'{rnd.randint(1000, 9999)}.{rnd.randint(10000, 99999)}',
                   'partner': rnd.choice(NAMES + COMPANIES), 'description': txt(desc),
                   'debit': None if credit else amt, 'credit': amt if credit else None, 'balance': bal})
    return tx, opening


def _first(tx):
    return min(tx, key=lambda t: t['seq'])


def _last(tx):
    return max(tx, key=lambda t: t['seq'])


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
            p.text(300, 92, f"Từ ngày {_first(tx)['booking_date'].replace(day=1):%d/%m/%Y} đến ngày 30/09/2026", 8)
            p.text(300, 104, f'Số dư đầu kỳ / Opening balance: {money(opening)}', 8)
            return 140
        return 40

    def bottom(p, y):
        td = sum(t['debit'] or 0 for t in tx)
        tc = sum(t['credit'] or 0 for t in tx)
        p.text(50, y + 6, 'Tổng phát sinh / Total')
        p.text(226, y + 6, money(td), align='right')
        p.text(300, y + 6, money(tc), align='right')
        p.text(28, y + 26, f"Số dư cuối kỳ / Closing balance: {money(_last(tx)['balance'])}", 8)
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
        p.text(300, 96, f"Kỳ sao kê: {_first(tx)['booking_date'].replace(day=1):%d/%m/%Y} - 30/09/2026", 8)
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
        p.text(568, y + 22, money(_last(tx)['balance'], '.'), align='right')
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
        p.text(300, 96, f"Từ ngày: {_first(tx)['booking_date'].replace(day=1):%d/%m/%Y}  Đến ngày: 30/09/2026", 8)
        p.text(300, 108, f'Số dư đầu kỳ: {money(opening)} VND', 8)
        return 132

    def bottom(p, y):
        p.text(300, y + 14, f"Số dư cuối kỳ: {money(_last(tx)['balance'])} VND", 8)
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
            p.text(300, 96, f"Từ ngày {_first(tx)['booking_date'].replace(day=1):%d/%m/%Y} đến ngày 30/09/2026", 8)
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
        p.text(565, y + 22, money(_last(tx)['balance'], dec=True), align='right')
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


@layout('usd')
def usd(tx, opening, path, per_page=24):
    """A foreign-currency account in English: every amount has cents."""
    c2 = lambda v: '' if v is None else f'{v / 100:,.2f}'
    cols = [
        (['Date'], 28, 84, 'left', lambda t: f"{t['booking_date']:%d/%m/%Y}"),
        (['Value Date'], 88, 144, 'left', lambda t: f"{t['value_date']:%d/%m/%Y}"),
        (['Reference'], 148, 208, 'left', lambda t: t['txn_id']),
        (['Description'], 212, 372, 'wrap', lambda t: t['description']),
        (['Withdrawal'], 376, 436, 'right', lambda t: c2(t['debit'])),
        (['Deposit'], 440, 500, 'right', lambda t: c2(t['credit'])),
        (['Balance'], 504, 568, 'right', lambda t: c2(t['balance'])),
    ]

    def top(p, first):
        if not first:
            return 40
        p.text(28, 40, 'SAMPLE INTERNATIONAL BANK', 12)
        p.text(297, 70, 'ACCOUNT STATEMENT', 12, 'center')
        p.text(28, 96, 'Account No: 100200300400', 8)
        p.text(28, 108, 'Account name: SAMPLE TRADING CO LTD', 8)
        p.text(300, 96, f"From {_first(tx)['booking_date'].replace(day=1):%d/%m/%Y} to 31/12/2026", 8)
        p.text(300, 108, 'Currency: USD', 8)
        p.text(300, 120, f'Opening balance: {c2(opening)}', 8)
        return 142

    def bottom(p, y):
        p.text(212, y + 8, 'Total')
        p.text(433, y + 8, c2(sum(t['debit'] or 0 for t in tx)), align='right')
        p.text(497, y + 8, c2(sum(t['credit'] or 0 for t in tx)), align='right')
        p.text(300, y + 26, f"Closing balance: {c2(_last(tx)['balance'])}", 8)
    _draw(tx, path, cols, top, bottom, per_page, header_every_page=True, rules='rows')


def write(name, path, n=40, seed=3, newest_first=False):
    """Returns the transactions in time order; newest_first prints them the other way round."""
    tx, opening = make_transactions(n=n, seed=seed, **({'cents': True, 'opening': 1_234_567} if name == 'usd' else {}))
    LAYOUTS[name](tx[::-1] if newest_first else tx, opening, path)
    return tx, opening


if __name__ == '__main__':
    import sys
    out = Path(sys.argv[1] if len(sys.argv) > 1 else '.')
    out.mkdir(parents=True, exist_ok=True)
    for name in LAYOUTS:
        write(name, out / f'{name}.pdf')
        print(out / f'{name}.pdf')


# ---------------------------------------------------------------------- a real-world shape that broke the reader
def bidv_like(path, n=34, seed=5, bank_line='NGÂN HÀNG TMCP ĐẦU TƯ VÀ PHÁT TRIỂN VIỆT NAM (BIDV)', grid=True, italic_dates=True,
              watermark=True):
    """Landscape statement with the traits of a monthly e-statement that was read badly:
      - page 1 is a cover with little on it, the last page holds only the totals (few numbers on both);
      - full grid; the "Ngày giao dịch" cell has two lines (date over time) while the other cells are centred
        on the row, so the value date and the amounts sit half a line below the booking date;
      - long descriptions wrap, and every line but the last is justified with wide letter spacing.
    Returns (transactions, opening)."""
    from reportlab.lib.pagesizes import landscape
    W, H = landscape(A4)
    tx, opening = make_transactions(n=n, seed=seed)
    name = font()[0]
    c = canvas.Canvas(str(path), pagesize=(W, H))

    def text(x, y, s, size=7, align='left', space=0):
        c.setFont(name, size)
        s = txt(s)
        if align == 'right':
            c.drawRightString(x, H - y, s)
        elif align == 'center':
            c.drawCentredString(x, H - y, s)
        else:
            c.drawString(x, H - y, s, charSpace=space)

    def hline(x0, x1, y):
        c.setLineWidth(0.4)
        c.line(x0, H - y, x1, H - y)

    def slanted(x, y, s, size=7):
        """Centred text drawn slanted (italic): matrix with c != 0, b == 0."""
        if not italic_dates:
            return text(x, y, s, size, 'center')
        c.saveState()
        c.transform(1, 0.15, 0.15, 1, x, H - y)       # sheared both ways: pdfminer reports these chars as not upright
        c.setFont(name, size)
        c.drawCentredString(0, 0, txt(s))
        c.restoreState()

    def mark():
        if not watermark:
            return
        c.saveState()
        c.setFillGray(0.85)
        c.translate(W / 2, H / 2)
        c.rotate(35)
        c.setFont(name, 60)
        c.drawCentredString(0, 0, 'BẢN SAO KÊ ĐIỆN TỬ')
        c.restoreState()

    def vline(x, y0, y1):
        c.setLineWidth(0.4)
        c.line(x, H - y0, x, H - y1)

    # page 1: cover
    text(30, 50, bank_line, 11)
    text(W / 2, 90, 'SAO KÊ TÀI KHOẢN TIỀN GỬI KHÁCH HÀNG / ACCOUNT STATEMENT', 12, 'center')
    text(30, 130, 'Số tài khoản/Account No: 6801000123', 9)
    text(30, 146, 'Tên tài khoản/Account name: CÔNG TY TNHH MẪU', 9)
    text(30, 162, 'Loại tiền/Currency: VND', 9)
    text(30, 178, f"Từ ngày/From Date: {_first(tx)['booking_date'].replace(day=1):%d/%m/%Y} Đến ngày/To Date: 31/12/2026", 9)
    c.showPage()

    cols = [('STT', 20, 45), ('Ngày giao dịch\n(Trans. Date)', 45, 105), ('Ngày hiệu lực\n(Value Date)', 105, 160),
            ('Mã giao dịch\n(Trans.Code)', 160, 200), ('Phát sinh nợ\n(Debit)', 200, 275), ('Phát sinh có\n(Credit)', 275, 350),
            ('Số dư\n(Balance)', 350, 430), ('Số chứng từ\n(SEQ No.)', 430, 480), ('Mã GDV\n(Teller ID)', 480, 525),
            ('Mã CN\n(Branch)', 525, 565), ('Diễn giải\n(Remark)', 565, 822)]
    x0, x1 = cols[0][1], cols[-1][2]
    lh = 9.0

    def grid_row(y_top, y_bot, merged_to=None):
        hline(x0, x1, y_bot)
        if not grid:
            return
        for _, a, _b in cols:
            if merged_to is None or a <= x0 or a >= merged_to:
                vline(a, y_top, y_bot)
        vline(x1, y_top, y_bot)

    def money2(v):
        return '' if v is None else f'{v:,}.00'

    def header(y):
        mark()
        hline(x0, x1, y)
        for title, a, b in cols:
            for k, ln in enumerate(title.split('\n')):
                text((a + b) / 2, y + 10 + k * lh, ln, 6.5, 'center')
        grid_row(y, y + 26)
        return y + 26

    def label_row(y, label, deb=None, cre=None, bal=None):
        text(x0 + 3, y + 11, label)
        text(275 - 3, y + 11, money2(deb), align='right')
        text(350 - 3, y + 11, money2(cre), align='right')
        text(430 - 3, y + 11, money2(bal), align='right')
        grid_row(y, y + 16, merged_to=200)
        return y + 16

    y = header(40)
    y = label_row(y, 'Số dư đầu kỳ/Opening balance', bal=opening)
    for i, t in enumerate(tx):
        t['stt'] = i + 1
        t['code'] = ['TF', 'CASH', 'INT', 'FEE'][i % 4]
        lines, cur = [], ''
        for word in t['description'].split(' '):
            if cur and len(cur) + 1 + len(word) > 28:
                lines.append(cur)
                cur = word
            else:
                cur = (cur + ' ' + word).strip()
        lines.append(cur)
        h_row = max(2, len(lines)) * lh + 8
        if y + h_row > H - 30:                        # next page, header again
            c.showPage()
            y = header(40)
        mid = y + h_row / 2 + 2.5                     # baseline of a single centred line
        text((20 + 45) / 2, mid, str(t['stt']), align='center')
        slanted(75, mid - lh / 2, f"{t['booking_date']:%d/%m/%Y}")
        slanted(75, mid + lh / 2, t['time'])
        text(132.5, mid, f"{t['value_date']:%d/%m/%Y}", align='center')
        text(180, mid, t['code'], align='center')
        text(275 - 3, mid, money2(t['debit']), align='right')
        text(350 - 3, mid, money2(t['credit']), align='right')
        text(430 - 3, mid, money2(t['balance']), align='right')
        text(455, mid, t['txn_id'].replace('.', ''), align='center')
        text(502.5, mid, '990123', align='center')
        text(545, mid, '680', align='center')
        top = mid - (len(lines) - 1) * lh / 2
        for k, ln in enumerate(lines):
            last = k == len(lines) - 1
            text(568, top + k * lh, ln, space=0 if last else 3.6)     # justified lines: wide letter spacing
        grid_row(y, y + h_row)
        y += h_row
    # last page: only the totals
    c.showPage()
    y = header(40)
    y = label_row(y, 'Cộng phát sinh/Total Amount', deb=sum(t['debit'] or 0 for t in tx), cre=sum(t['credit'] or 0 for t in tx))
    y = label_row(y, 'Số dư cuối kỳ/Closing balance', bal=_last(tx)['balance'])
    text(600, y + 60, 'Kiểm soát viên', 9)
    c.showPage()
    c.save()
    for t in tx:
        t['txn_id'] = t['txn_id'].replace('.', '')
    return tx, opening
