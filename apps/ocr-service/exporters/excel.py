"""Excel export (OpenPyXL).

Sheets:
  Giao dịch    the transactions; a formula column re-checks every balance, so the
               workbook stays self-verifying when a user edits a cell
  Đối chiếu    statement info + reconciliation (formulas against printed totals)
  Cần kiểm tra one row per cell a human must check, with the crop of the original scan
Colours: orange = needs review, yellow = corrected by the 2nd OCR pass, green = confirmed by a user.
"""
from pathlib import Path

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.drawing.image import Image as XLImage
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

FONT = 'Arial'
F_HEAD = PatternFill('solid', start_color='1F4E78')
F_REVIEW = PatternFill('solid', start_color='F8CBAD')
F_FIXED = PatternFill('solid', start_color='FFF2CC')
F_CONFIRMED = PatternFill('solid', start_color='E2EFDA')
F_SECTION = PatternFill('solid', start_color='D9E1F2')
THIN = Side(style='thin', color='BFBFBF')
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
NUM = '#,##0'
DATE = 'dd/mm/yyyy'
STATUS_VI = {'OK': 'OK', 'FIXED': 'Đã sửa (OCR lần 2)', 'REVIEW': 'Cần kiểm tra', 'CONFIRMED': 'Đã xác nhận'}
CELL_VI = {'booking_date': 'Ngày GD', 'value_date': 'Ngày HL', 'time': 'Giờ GD', 'txn_id': 'Số GD',
           'description': 'Diễn giải', 'debit': 'Số tiền rút', 'credit': 'Số tiền gửi', 'balance': 'Số dư'}
DEFAULT_COLUMNS = [('stt', 'STT'), ('booking_date', 'Ngày GD'), ('booking_time', 'Giờ GD'), ('value_date', 'Ngày HL'),
                   ('txn_id', 'Số GD'), ('description', 'Diễn giải'), ('debit', 'Số tiền rút'),
                   ('credit', 'Số tiền gửi'), ('balance', 'Số dư')]
WIDTH = {'stt': 6, 'booking_date': 12, 'booking_time': 10, 'value_date': 12, 'txn_id': 18, 'description': 70,
         'debit': 16, 'credit': 16, 'balance': 17, 'trans_code': 10, 'teller': 12, 'branch': 9}
TX_SHEET = 'Giao dịch'
REC_SHEET = 'Đối chiếu'
OPENING_REF = f"'{REC_SHEET}'!$C$12"


def _font(**kw):
    return Font(name=FONT, **kw)


def _header(ws, row, values, widths=None):
    for j, v in enumerate(values, 1):
        c = ws.cell(row=row, column=j, value=v)
        c.font = _font(bold=True, color='FFFFFF')
        c.fill = F_HEAD
        c.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        c.border = BORDER
    if widths:
        for j, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(j)].width = w


def export(res, path, crops_dir=None):
    wb = Workbook()
    ws = wb.active
    ws.title = TX_SHEET
    tx = res.transactions
    n = len(tx)
    last = n + 1

    # ------------------------------------------------------------- Giao dịch
    spec = [tuple(c) for c in (res.columns or DEFAULT_COLUMNS)]
    fields = [f for f, _ in spec]
    col_of = {f: j for j, f in enumerate(fields, 1)}
    n_data = len(spec)
    c_chk, c_status, c_note = n_data + 1, n_data + 2, n_data + 3
    L = {f: get_column_letter(j) for f, j in col_of.items()}
    LD, LC, LB = L['debit'], L['credit'], L['balance']
    L_CHK, L_STATUS = get_column_letter(c_chk), get_column_letter(c_status)
    widths = [WIDTH.get(f.split('.')[-1], 14) for f in fields] + [14, 18, 60]
    _header(ws, 1, [h for _, h in spec] + ['Kiểm tra số dư', 'Trạng thái', 'Ghi chú'], widths)
    ws.freeze_panes = 'B2'
    cell_col = {('time' if f == 'booking_time' else f): j for f, j in col_of.items()}

    def value(t, f):
        if f.startswith('extra.'):
            return t.extra.get(f[6:]) or None
        return getattr(t, f)

    for i, t in enumerate(tx):
        r = i + 2
        for f, j in col_of.items():
            c = ws.cell(row=r, column=j, value=value(t, f))
            c.font = _font()
            c.border = BORDER
            if f in ('booking_date', 'value_date'):
                c.number_format = DATE
            elif f in ('debit', 'credit', 'balance'):
                c.number_format = NUM
            elif f == 'description':
                c.alignment = Alignment(wrap_text=False)
        prev = OPENING_REF if r == 2 else f'{LB}{r - 1}'
        chk = ws.cell(row=r, column=c_chk, value=f'=IF({LB}{r}={prev}+{LC}{r}-{LD}{r},"✓","✗")')
        chk.font = _font()
        chk.alignment = Alignment(horizontal='center')
        chk.border = BORDER
        st = ws.cell(row=r, column=c_status, value=STATUS_VI[t.status])
        st.font = _font(bold=t.status == 'REVIEW')
        st.border = BORDER
        note = ws.cell(row=r, column=c_note, value=' '.join(t.notes) or None)
        note.font = _font(size=9)
        note.border = BORDER
        for cell in t.fixed_cells:
            if cell in cell_col:
                ws.cell(row=r, column=cell_col[cell]).fill = F_FIXED
        for cell in t.confirmed_cells:
            if cell in cell_col:
                ws.cell(row=r, column=cell_col[cell]).fill = F_CONFIRMED
        for cell in t.review_cells:
            if cell in cell_col:
                c = ws.cell(row=r, column=cell_col[cell])
                c.fill = F_REVIEW
                raw = t.ocr_raw.get(f'{cell}_text') or t.ocr_raw.get(cell)
                sug = t.suggestions.get(cell)
                txt = f'Lần đọc 1: {raw if raw is not None else "(không đọc được)"}'
                if sug is not None:
                    txt += f'\nGiá trị đang điền là ĐỀ XUẤT: {sug:,}'
                txt += '\nĐối chiếu ảnh gốc ở sheet "Cần kiểm tra".'
                c.comment = Comment(txt, 'pdf-to-excel', width=260, height=110)
        if t.status == 'REVIEW':
            ws.cell(row=r, column=c_status).fill = F_REVIEW
    ws.auto_filter.ref = f'A1:{get_column_letter(c_note)}{last}'
    ws.conditional_formatting.add(f'{L_CHK}2:{L_CHK}{last}', CellIsRule(operator='equal', formula=['"✗"'],
                                                            fill=F_REVIEW, font=_font(bold=True, color='C00000')))

    # ------------------------------------------------------------- Đối chiếu
    rs = wb.create_sheet(REC_SHEET)
    rs.column_dimensions['A'].width = 4
    rs.column_dimensions['B'].width = 46
    rs.column_dimensions['C'].width = 22
    rs.column_dimensions['D'].width = 22
    rs.column_dimensions['E'].width = 18
    rs.column_dimensions['F'].width = 14
    rs['B1'] = 'Sao kê chuyển đổi tự động — đối chiếu'
    rs['B1'].font = _font(bold=True, size=14)
    rec = res.reconciliation
    info = [
        ('Ngân hàng', res.bank),
        ('Số tài khoản (OCR)', res.account_no),
        ('Chủ tài khoản (OCR)', res.account_holder),
        ('Kỳ sao kê', f'{res.period_from:%d/%m/%Y} – {res.period_to:%d/%m/%Y}' if res.period_from and res.period_to else None),
        ('Loại tệp', {'scan': 'PDF scan (OCR)', 'text': 'PDF có lớp văn bản', 'mixed': 'PDF hỗn hợp'}[res.source_type]),
        ('Số trang', res.pages),
        ('Engine', res.engine),
        ('Tiền tệ', res.currency),
    ]
    for k, (a, b) in enumerate(info, 3):
        rs.cell(row=k, column=2, value=a).font = _font(bold=True)
        rs.cell(row=k, column=3, value=b).font = _font()

    # reconciliation block, row 11 header, 12.. rows
    _hdr = ['', 'Kiểm tra', 'Tính từ giao dịch', 'In trên sao kê', 'Chênh lệch', 'Kết quả']
    for j, v in enumerate(_hdr[1:], 2):
        c = rs.cell(row=11, column=j, value=v)
        c.font = _font(bold=True, color='FFFFFF')
        c.fill = F_HEAD
        c.border = BORDER
    rows = [
        # (label, calc formula/value, printed value, compare?)
        ('Số dư đầu kỳ', rec.opening_balance, None, False),
        ('Tổng tiền rút', f"=SUM('{TX_SHEET}'!{LD}2:{LD}{last})", rec.total_debit_printed, True),
        ('Tổng tiền gửi', f"=SUM('{TX_SHEET}'!{LC}2:{LC}{last})", rec.total_credit_printed, True),
        ('Số dư cuối kỳ = đầu kỳ + Σgửi − Σrút', '=C12+C14-C13', rec.closing_printed, True),
        ('Số dư ở giao dịch cuối', f"='{TX_SHEET}'!{LB}{last}", rec.closing_printed, True),
        ('Số dòng lệch công thức số dư', f"=COUNTIF('{TX_SHEET}'!{L_CHK}2:{L_CHK}{last},\"✗\")", 0, True),
        ('Số giao dịch trích xuất', f"=COUNT('{TX_SHEET}'!A2:A{last})", None, False),
        ('Số giao dịch cần kiểm tra', f"=COUNTIF('{TX_SHEET}'!{L_STATUS}2:{L_STATUS}{last},\"Cần kiểm tra\")", None, False),
    ]
    for k, (label, calc, printed, compare) in enumerate(rows, 12):
        rs.cell(row=k, column=2, value=label).font = _font()
        c = rs.cell(row=k, column=3, value=calc)
        c.font = _font(color='0000FF' if not isinstance(calc, str) else '000000')
        c.number_format = NUM
        if printed is not None:
            p = rs.cell(row=k, column=4, value=printed)
            p.font = _font(color='0000FF')
            p.number_format = NUM
        if compare:
            if printed is None:
                rs.cell(row=k, column=6, value='Không đọc được số in').font = _font(color='C00000')
            else:
                d = rs.cell(row=k, column=5, value=f'=C{k}-D{k}')
                d.number_format = NUM
                d.font = _font()
                rs.cell(row=k, column=6, value=f'=IF(E{k}=0,"Khớp","Lệch")').font = _font(bold=True)
        for j in range(2, 7):
            rs.cell(row=k, column=j).border = BORDER
    rs.conditional_formatting.add('F12:F19', CellIsRule(operator='equal', formula=['"Lệch"'], fill=F_REVIEW))
    rs.conditional_formatting.add('F12:F19', CellIsRule(operator='equal', formula=['"Khớp"'], fill=F_CONFIRMED))
    rs['C12'].comment = Comment(f'Nguồn: {rec.opening_source}. OCR ô số dư đầu kỳ: "{rec.opening_printed_ocr}".',
                                'pdf-to-excel', width=300, height=80)
    note_row = 21
    rs.cell(row=note_row, column=2, value='Số in trên sao kê (cột D, chữ xanh) là giá trị OCR đọc từ phần tổng cuối sao kê.').font = _font(italic=True, size=9)
    rs.cell(row=note_row + 1, column=2, value='Lưu ý: số dư khớp không đảm bảo Số GD/Diễn giải đúng 100% — các trường này không có tổng kiểm tra.').font = _font(italic=True, size=9)

    rs.cell(row=note_row + 3, column=2, value='Kết quả kiểm tra của hệ thống').font = _font(bold=True)
    for k, chk in enumerate(rec.checks, note_row + 4):
        rs.cell(row=k, column=2, value=chk.name).font = _font()
        c = rs.cell(row=k, column=3, value='Đạt' if chk.ok else 'Chưa đạt')
        c.font = _font(bold=True, color='006100' if chk.ok else 'C00000')
        rs.cell(row=k, column=4, value=chk.detail).font = _font(size=9)

    # ------------------------------------------------------------- Cần kiểm tra
    vs = wb.create_sheet('Cần kiểm tra')
    _header(vs, 1, ['STT', 'Trang', 'Ô', 'OCR lần 1', 'Giá trị đang điền', 'Lý do', 'Ảnh gốc'],
            [7, 7, 14, 22, 20, 70, 60])
    vs.freeze_panes = 'A2'
    r = 2
    for t in tx:
        for cell in t.review_cells:
            raw = t.ocr_raw.get(f'{cell}_text') or t.ocr_raw.get(cell)
            cur = getattr(t, 'booking_time' if cell == 'time' else cell, None)
            vals = [t.stt, t.page, CELL_VI.get(cell, cell), str(raw) if raw is not None else '(không đọc được)',
                    cur, ' '.join(t.notes)]
            for j, v in enumerate(vals, 1):
                c = vs.cell(row=r, column=j, value=v)
                c.font = _font()
                c.alignment = Alignment(wrap_text=True, vertical='top')
                c.border = BORDER
            if cell in ('debit', 'credit', 'balance'):
                vs.cell(row=r, column=5).number_format = NUM
            if cell in ('booking_date', 'value_date'):
                vs.cell(row=r, column=5).number_format = DATE
            vs.cell(row=r, column=5).fill = F_REVIEW
            img_path = Path(crops_dir) / f'{t.stt}_{cell}.png' if crops_dir else None
            vs.row_dimensions[r].height = 60
            if img_path and img_path.exists():
                img = XLImage(str(img_path))
                scale = min(1.0, 400 / img.width, 75 / img.height)
                img.width, img.height = int(img.width * scale), int(img.height * scale)
                vs.add_image(img, f'G{r}')
                vs.row_dimensions[r].height = max(60, img.height * 0.78)
            r += 1
    if r == 2:
        vs.cell(row=2, column=1, value='Không có ô nào cần kiểm tra.').font = _font(italic=True)

    wb.save(str(path))
    return path
