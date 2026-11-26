"""Output templates: "today PDF A -> output B; later PDF C -> same output B".

A template is an example output workbook (.xls or .xlsx) plus a mapping
{column letter -> source field}. We keep the header rows (and, for .xlsx, the
formatting), drop the example data, and fill one row per transaction.

Sources a column can take:
  date           Ngày hiệu lực if the statement has it, else ngày giao dịch
  booking_date   Ngày giao dịch          value_date   Ngày hiệu lực
  description    Diễn giải (nguyên văn)  amount       Số tiền (dương, nợ hoặc có)
  debit / credit Số tiền rút / gửi       signed_amount  Gửi − Rút
  direction      "Thu" / "Chi"            balance       Số dư
  txn_id         Số GD / số chứng từ      time          Giờ GD
  stt            Số thứ tự
  const          a fixed text (template.constants[letter])
"""
import datetime as dt
import io
import re
import unicodedata
from pathlib import Path

from models import money_out

SOURCES = {
    'date': 'Ngày (ưu tiên ngày hiệu lực)', 'booking_date': 'Ngày giao dịch', 'value_date': 'Ngày hiệu lực',
    'description': 'Diễn giải', 'amount': 'Số tiền (dương)', 'debit': 'Số tiền rút (nợ)',
    'credit': 'Số tiền gửi (có)', 'signed_amount': 'Số tiền ± (gửi − rút)', 'direction': 'Thu / Chi',
    'balance': 'Số dư', 'txn_id': 'Số GD / chứng từ', 'time': 'Giờ GD', 'stt': 'STT', 'const': 'Giá trị cố định',
}
DATE_SOURCES = {'date', 'booking_date', 'value_date'}
MONEY_SOURCES = {'amount', 'debit', 'credit', 'signed_amount', 'balance'}
# which transaction cells a source depends on (to highlight cells a human must check)
SOURCE_CELLS = {'date': {'value_date', 'booking_date'}, 'booking_date': {'booking_date'}, 'value_date': {'value_date'},
                'description': {'description'}, 'amount': {'debit', 'credit'}, 'debit': {'debit'}, 'credit': {'credit'},
                'signed_amount': {'debit', 'credit'}, 'direction': {'debit', 'credit'}, 'balance': {'balance'},
                'txn_id': {'txn_id'}, 'time': {'time'}}


def col_letter(i):
    """0-based index -> Excel letters."""
    s = ''
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def col_index(letter):
    n = 0
    for ch in letter.upper():
        n = n * 26 + ord(ch) - 64
    return n - 1


def _plain(s):
    s = unicodedata.normalize('NFD', str(s or '')).encode('ascii', 'ignore').decode().upper()
    return re.sub(r'[^A-Z0-9]+', '_', s).strip('_')


# ------------------------------------------------------------------ reading an example workbook
def _read_rows(data: bytes, filename: str, max_rows=60):
    """Return (fmt, {sheet: [[values]]}) for .xls / .xlsx."""
    name = filename.lower()
    if name.endswith('.xls'):
        import xlrd
        wb = xlrd.open_workbook(file_contents=data)
        out = {}
        for sh in wb.sheets():
            rows = []
            for r in range(min(sh.nrows, max_rows)):
                row = []
                for c in range(sh.ncols):
                    cell = sh.cell(r, c)
                    v = cell.value
                    if cell.ctype == xlrd.XL_CELL_DATE:
                        try:
                            v = xlrd.xldate.xldate_as_datetime(v, wb.datemode)
                        except Exception:
                            pass
                    row.append(v if v != '' else None)
                rows.append(row)
            out[sh.name] = rows
        return 'xls', out
    if name.endswith(('.xlsx', '.xlsm')):
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        out = {}
        for ws in wb.worksheets:
            rows = []
            for r in ws.iter_rows(max_row=max_rows, values_only=True):
                rows.append(list(r))
            out[ws.title] = rows
        return 'xlsx', out
    raise ValueError('Template phải là file .xls hoặc .xlsx')


def _is_text(v):
    return isinstance(v, str) and v.strip() != '' and not re.fullmatch(r'[\d.,\s/-]+', v)


def inspect(data: bytes, filename: str):
    """Analyse an example output file: sheet, header row, columns, suggested mapping."""
    fmt, sheets = _read_rows(data, filename)
    sheet = max(sheets, key=lambda k: sum(1 for r in sheets[k] for v in r if v not in (None, '')))
    rows = sheets[sheet]
    if not rows:
        raise ValueError('File mẫu không có dữ liệu.')
    # header row: first row where most non-empty cells are text and that is followed by data
    header_idx = 0
    for i, r in enumerate(rows[:20]):
        vals = [v for v in r if v not in (None, '')]
        if len(vals) >= 2 and sum(_is_text(v) for v in vals) >= 0.8 * len(vals):
            header_idx = i
            break
    header = rows[header_idx]
    n_cols = max(len(r) for r in rows)
    samples = rows[header_idx + 1: header_idx + 6]
    columns = []
    for c in range(n_cols):
        h = header[c] if c < len(header) else None
        sv = [r[c] for r in samples if c < len(r) and r[c] not in (None, '')]
        columns.append({
            'letter': col_letter(c), 'header': '' if h is None else str(h),
            'samples': [v.strftime('%d/%m/%Y') if isinstance(v, (dt.date, dt.datetime)) else v for v in sv[:3]],
        })
    return {
        'format': fmt, 'sheet': sheet, 'sheets': list(sheets), 'header_row': header_idx + 1,
        'data_start_row': header_idx + 2, 'n_cols': n_cols, 'columns': columns,
        'header_rows': [[_cell_out(v) for v in r] for r in rows[:header_idx + 1]],
        'suggested_mapping': suggest_mapping(columns),
        'example_rows': len([r for r in rows[header_idx + 1:] if any(v not in (None, '') for v in r)]),
    }


def _cell_out(v):
    if isinstance(v, (dt.date, dt.datetime)):
        return v.strftime('%d/%m/%Y')
    return v


def suggest_mapping(columns):
    """Guess date / description / amount columns from header names and sample values."""
    def find(keys, exact=()):
        hits = []
        for col in columns:
            h = _plain(col['header'])
            if h in exact:
                return [col]
            if any(k in h for k in keys):
                hits.append(col)
        return hits

    mapping = {}
    d = find(('NGAY', 'DATE'), exact=('NGAY_HD', 'NGAY', 'NGAY_HIEU_LUC', 'DATE'))
    if d:
        mapping[d[0]['letter']] = 'date'
    desc = find(('MATHANG', 'MAT_HANG', 'DIENGIAI', 'DIEN_GIAI', 'NOI_DUNG', 'NOIDUNG', 'DESCRIPTION'))
    if desc:
        best = max(desc, key=lambda c: sum(len(str(v)) for v in c['samples']) / max(len(c['samples']), 1))
        mapping[best['letter']] = 'description'
    amt = find(('TTVND', 'SO_TIEN', 'SOTIEN', 'AMOUNT', 'THANH_TIEN'), exact=('TTVND', 'SO_TIEN', 'AMOUNT'))
    if amt:
        mapping[amt[0]['letter']] = 'amount'
    return mapping


def money_format(res):
    return '#,##0.00' if getattr(res, 'decimals', 0) else '#,##0'


# ------------------------------------------------------------------ filling a template
def source_value(t, src):
    if src == 'date':
        return t.value_date or t.booking_date
    if src == 'time':
        return t.booking_time
    if src == 'amount':
        return t.debit if t.debit is not None else t.credit
    if src == 'signed_amount':
        return (t.credit or 0) - (t.debit or 0)
    if src == 'direction':
        return 'Chi' if t.debit else ('Thu' if t.credit else None)
    if src in ('booking_date', 'value_date', 'description', 'debit', 'credit', 'balance', 'txn_id', 'stt'):
        return getattr(t, src)
    return None


def build_rows(res, template):
    mapping = template['mapping']
    consts = template.get('constants', {})
    n_cols = max([template.get('n_cols', 0)] + [col_index(k) + 1 for k in mapping])
    dec = getattr(res, 'decimals', 0)
    rows, flags = [], []
    for t in res.transactions:
        row = [None] * n_cols
        flagged = set()
        for letter, src in mapping.items():
            j = col_index(letter)
            if src == 'const':
                row[j] = consts.get(letter)
                continue
            row[j] = source_value(t, src)
            if src in MONEY_SOURCES:
                row[j] = money_out(row[j], dec)
            if SOURCE_CELLS.get(src, set()) & set(t.review_cells):
                flagged.add(j)
        rows.append(row)
        flags.append(flagged)
    return rows, flags


def review_items(res, template):
    """One entry per transaction a human must check, with its output row number."""
    start = template.get('data_start_row', 2)
    inv = {}
    for letter, src in template['mapping'].items():
        for cell in SOURCE_CELLS.get(src, ()):
            inv.setdefault(cell, []).append(letter)
    items = []
    for i, t in enumerate(res.transactions):
        if t.status != 'REVIEW':
            continue
        for cell in t.review_cells:
            raw = t.ocr_raw.get(f'{cell}_text') or t.ocr_raw.get(cell)
            cur = getattr(t, 'booking_time' if cell == 'time' else cell, None)
            if cell in ('debit', 'credit', 'balance'):
                cur = money_out(cur, getattr(res, 'decimals', 0))
            items.append({'row': start + i, 'stt': t.stt, 'page': t.page, 'cell': cell,
                          'columns': ', '.join(inv.get(cell, [])) or '(không xuất ra output)',
                          'raw': raw, 'value': cur, 'note': ' '.join(t.notes)})
    return items


def summary_lines(res):
    rec = res.reconciliation
    out = [f'{res.bank} · {len(res.transactions)} giao dịch · {res.pages} trang']
    for c in rec.checks:
        if c.name.startswith('Ô cần'):
            continue
        out.append(f'{"✓" if c.ok else "✗"} {c.name}: {c.detail}')
    return out


CELL_VI = {'booking_date': 'Ngày GD', 'value_date': 'Ngày HL', 'time': 'Giờ GD', 'txn_id': 'Số GD',
           'description': 'Diễn giải', 'debit': 'Số tiền rút', 'credit': 'Số tiền gửi', 'balance': 'Số dư'}
REVIEW_HEADER = ['Dòng output', 'STT sao kê', 'Trang', 'Ô', 'Cột output', 'Đọc lần 1', 'Giá trị đang điền', 'Lý do', 'Ảnh gốc']


def write_output(res, template, path, crops_dir=None, template_bytes=None):
    """Write the filled template (same format as the example) + a 'Cần kiểm tra' sheet."""
    path = Path(path)
    if template['format'] == 'xls':
        return _write_xls(res, template, path, crops_dir)
    return _write_xlsx(res, template, path, crops_dir, template_bytes)


# ---------------- .xlsx (keeps the example's formatting)
def _write_xlsx(res, template, path, crops_dir, template_bytes):
    from openpyxl import Workbook, load_workbook
    from openpyxl.comments import Comment
    from openpyxl.drawing.image import Image as XLImage
    from openpyxl.styles import Alignment, Font, PatternFill

    review_fill = PatternFill('solid', start_color='F8CBAD')
    start = template.get('data_start_row', 2)
    if template_bytes:
        wb = load_workbook(io.BytesIO(template_bytes))
        for ws_ in list(wb.worksheets):
            if ws_.title != template['sheet']:
                wb.remove(ws_)
        ws = wb[template['sheet']]
        if ws.max_row >= start:
            ws.delete_rows(start, ws.max_row - start + 1)
    else:
        wb = Workbook()
        ws = wb.active
        ws.title = template.get('sheet') or 'Output'
        for r, hr in enumerate(template.get('header_rows', []), 1):
            for c, v in enumerate(hr, 1):
                if v is not None:
                    ws.cell(row=r, column=c, value=v).font = Font(bold=True)
        widths = {'date': 12, 'description': 80, 'amount': 16}
        for letter, src in template['mapping'].items():
            ws.column_dimensions[letter].width = widths.get(src, 14)

    rows, flags = build_rows(res, template)
    mapping = template['mapping']
    for i, (row, fl) in enumerate(zip(rows, flags)):
        r = start + i
        for j, v in enumerate(row):
            if v is None:
                continue
            c = ws.cell(row=r, column=j + 1, value=v)
            src = mapping.get(col_letter(j))
            if src in DATE_SOURCES:
                c.number_format = 'dd/mm/yyyy'
            elif src in MONEY_SOURCES:
                c.number_format = money_format(res)
            if j in fl:
                c.fill = review_fill
                c.comment = Comment('Cần kiểm tra — xem sheet "Cần kiểm tra"', 'pdf-to-excel')

    rs = wb.create_sheet('Cần kiểm tra')
    _fill_review_xlsx(rs, res, template, crops_dir, XLImage, Font, Alignment, review_fill)
    wb.save(str(path))
    return path


def _fill_review_xlsx(rs, res, template, crops_dir, XLImage, Font, Alignment, fill):
    r = 1
    for line in summary_lines(res):
        rs.cell(row=r, column=1, value=line).font = Font(bold=r == 1)
        r += 1
    r += 1
    items = review_items(res, template)
    if not items:
        rs.cell(row=r, column=1, value='Không có ô nào cần kiểm tra.').font = Font(italic=True)
        return
    for j, h in enumerate(REVIEW_HEADER, 1):
        rs.cell(row=r, column=j, value=h).font = Font(bold=True)
    for j, w in enumerate([11, 10, 7, 12, 12, 22, 20, 70, 60], 1):
        rs.column_dimensions[col_letter(j - 1)].width = w
    r += 1
    for it in items:
        vals = [it['row'], it['stt'], it['page'], CELL_VI.get(it['cell'], it['cell']), it['columns'],
                str(it['raw']) if it['raw'] is not None else '(không đọc được)', it['value'], it['note']]
        for j, v in enumerate(vals, 1):
            c = rs.cell(row=r, column=j, value=v)
            c.alignment = Alignment(wrap_text=True, vertical='top')
        rs.cell(row=r, column=7).fill = fill
        if it['cell'] in ('debit', 'credit', 'balance'):
            rs.cell(row=r, column=7).number_format = money_format(res)
        if isinstance(it['value'], dt.date):
            rs.cell(row=r, column=7).number_format = 'dd/mm/yyyy'
        rs.row_dimensions[r].height = 60
        img_path = Path(crops_dir) / f'{it["stt"]}_{it["cell"]}.png' if crops_dir else None
        if img_path and img_path.exists():
            img = XLImage(str(img_path))
            k = min(1.0, 400 / img.width, 75 / img.height)
            img.width, img.height = int(img.width * k), int(img.height * k)
            rs.add_image(img, f'I{r}')
            rs.row_dimensions[r].height = max(60, img.height * 0.78)
        r += 1


# ---------------- .xls (Excel 97-2003, for accounting software imports)
def _write_xls(res, template, path, crops_dir):
    import xlwt
    from PIL import Image

    wb = xlwt.Workbook(encoding='utf-8')
    ws = wb.add_sheet((template.get('sheet') or 'Sheet1')[:31])
    head = xlwt.easyxf('font: bold on')
    st_date = xlwt.easyxf(num_format_str='DD/MM/YYYY')
    st_money = xlwt.easyxf(num_format_str=money_format(res))
    st_text = xlwt.easyxf('')
    rev = 'pattern: pattern solid, fore_colour light_orange;'
    st_date_r = xlwt.easyxf(rev, num_format_str='DD/MM/YYYY')
    st_money_r = xlwt.easyxf(rev, num_format_str=money_format(res))
    st_text_r = xlwt.easyxf(rev)
    for r, hr in enumerate(template.get('header_rows', [])):
        for c, v in enumerate(hr):
            if v is not None:
                ws.write(r, c, v, head)
    start = template.get('data_start_row', 2) - 1
    mapping = template['mapping']
    width = {'date': 12, 'description': 80, 'amount': 16}
    for letter, src in mapping.items():
        ws.col(col_index(letter)).width = 256 * width.get(src, 14)
    rows, flags = build_rows(res, template)
    for i, (row, fl) in enumerate(zip(rows, flags)):
        for j, v in enumerate(row):
            if v is None:
                continue
            src = mapping.get(col_letter(j))
            flagged = j in fl
            if src in DATE_SOURCES:
                st = st_date_r if flagged else st_date
            elif src in MONEY_SOURCES:
                st = st_money_r if flagged else st_money
            else:
                st = st_text_r if flagged else st_text
            if isinstance(v, str) and len(v) > 32000:
                v = v[:32000]
            ws.write(start + i, j, v, st)

    rs = wb.add_sheet('Can kiem tra')
    r = 0
    for k, line in enumerate(summary_lines(res)):
        rs.write(r, 0, line, head if k == 0 else st_text)
        r += 1
    r += 1
    items = review_items(res, template)
    if not items:
        rs.write(r, 0, 'Không có ô nào cần kiểm tra.')
    else:
        for j, h in enumerate(REVIEW_HEADER):
            rs.write(r, j, h, head)
        for j, w in enumerate([11, 10, 7, 12, 12, 22, 20, 70, 60]):
            rs.col(j).width = 256 * w
        r += 1
        tmp_dir = Path(path).parent
        for it in items:
            v = it['value']
            vals = [it['row'], it['stt'], it['page'], CELL_VI.get(it['cell'], it['cell']), it['columns'],
                    str(it['raw']) if it['raw'] is not None else '(không đọc được)']
            for j, x in enumerate(vals):
                rs.write(r, j, x)
            if isinstance(v, dt.date):
                rs.write(r, 6, v, st_date_r)
            elif isinstance(v, (int, float)):
                rs.write(r, 6, v, st_money_r)
            else:
                rs.write(r, 6, '' if v is None else str(v), st_text_r)
            rs.write(r, 7, it['note'][:32000])
            img_path = Path(crops_dir) / f'{it["stt"]}_{it["cell"]}.png' if crops_dir else None
            rs.row(r).height_mismatch = True
            rs.row(r).height = 20 * 60
            if img_path and img_path.exists():
                im = Image.open(img_path).convert('RGB')
                k = min(1.0, 400 / im.width, 75 / im.height)
                im = im.resize((max(1, int(im.width * k)), max(1, int(im.height * k))))
                bmp = tmp_dir / f'_crop_{it["stt"]}_{it["cell"]}.bmp'
                im.save(bmp, 'BMP')
                try:
                    rs.insert_bitmap(str(bmp), r, 8)
                except Exception:
                    pass
            r += 1
    wb.save(str(path))
    for f in Path(path).parent.glob('_crop_*.bmp'):
        f.unlink(missing_ok=True)
    return path


DEFAULT_TEMPLATE = {
    'id': 'default', 'name': 'Mặc định (Ngày · Diễn giải · Số tiền · Thu/Chi)', 'format': 'xlsx', 'sheet': 'Output',
    'header_rows': [['Ngày', 'Diễn giải', 'Số tiền', 'Thu/Chi']], 'data_start_row': 2, 'n_cols': 4,
    'mapping': {'A': 'date', 'B': 'description', 'C': 'amount', 'D': 'direction'}, 'constants': {},
}


def prepare_template(data: bytes, filename: str, mapping: dict, constants: dict | None = None,
                     sheet=None, header_row=None):
    """Build what gets stored: layout + mapping, WITHOUT the example's data rows.

    The example output usually contains real transactions; only the header rows are
    kept (for .xlsx a copy with the data rows deleted, to keep its formatting).
    """
    info = inspect(data, filename)
    if sheet and sheet != info['sheet']:
        raise ValueError('Chỉ hỗ trợ sheet được nhận diện tự động: ' + info['sheet'])
    if header_row and int(header_row) != info['header_row']:
        info['header_row'] = int(header_row)
        info['data_start_row'] = int(header_row) + 1
    bad = {k: v for k, v in mapping.items() if v not in SOURCES or not re.fullmatch(r'[A-Z]{1,3}', k)}
    if bad:
        raise ValueError(f'Mapping không hợp lệ: {bad}')
    if not mapping:
        raise ValueError('Chưa chọn cột nào để điền.')
    stored = {
        'format': info['format'], 'sheet': info['sheet'], 'header_row': info['header_row'],
        'data_start_row': info['data_start_row'], 'n_cols': info['n_cols'],
        'header_rows': info['header_rows'][:info['header_row']],
        'columns': [{'letter': c['letter'], 'header': c['header']} for c in info['columns']],
        'mapping': {k.upper(): v for k, v in mapping.items()}, 'constants': constants or {},
    }
    file_bytes = None
    if info['format'] == 'xlsx':
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(data))
        for ws_ in list(wb.worksheets):
            if ws_.title != info['sheet']:
                wb.remove(ws_)
        ws = wb[info['sheet']]
        if ws.max_row >= info['data_start_row']:
            ws.delete_rows(info['data_start_row'], ws.max_row - info['data_start_row'] + 1)
        buf = io.BytesIO()
        wb.save(buf)
        file_bytes = buf.getvalue()
    return stored, file_bytes
