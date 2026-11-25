"""End-to-end conversion: PDF -> StatementResult (+ review crops, + Excel).

Upload PDF -> Document Analyzer (text layer or scan, per page)
  text page -> pdfplumber words           scan page -> render -> deskew -> OCR
  -> Table Reconstruction (bank adapter) -> second pass on weak cells
  -> Financial Validation (balance chain, totals, integrity) -> review crops -> Excel
"""
import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import cv2

from config import Settings
from engines import get_primary_engine, get_tesseract
from models import CellBox, StatementResult, Transaction
from parsers import pdf_parser
from parsers.banks import detect_adapter
from parsers.header import parse_footer, parse_header
from parsers.table_parser import DATE_RE, cell_boxes, fix_digits, lines_text, norm_amount, parse_page
from preprocessing import deskew, estimate_skew, open_pdf, render_page
from recovery.description import build_lexicon, clean_tesseract, fuse, lexicon_fix
from recovery.reocr import CellReader
from validators.balance import chain_failures, resolve
from validators.reconciliation import derive_opening, reconcile
from validators.transaction import check_dates, check_txn_ids

log = logging.getLogger('pipeline')
DESKEW_MIN_DEG = 0.3


def _date(s):
    try:
        return datetime.strptime(s, '%d/%m/%Y').date()
    except (TypeError, ValueError):
        return None


def _clean_txn(x):
    x = re.sub(r'[^A-Za-z0-9-]', '', x or '')
    return re.sub(r'^[^A-Z0-9]+|[^A-Z0-9-]+$', '', x)


class Pipeline:
    def __init__(self, settings: Settings | None = None, progress=None):
        self.s = settings or Settings()
        self.progress = progress or (lambda stage, frac, msg='': None)

    # ------------------------------------------------------------------ helpers
    def _page_image_loader(self, pages_dir):
        @lru_cache(maxsize=4)
        def load(p):
            return cv2.imread(str(pages_dir / f'p{p:02d}.png'), cv2.IMREAD_GRAYSCALE)
        return load

    # ------------------------------------------------------------------ main
    def run(self, pdf_path, out_dir, password=None, bank=None) -> StatementResult:
        t_start = time.time()
        out = Path(out_dir)
        pages_dir, ocr_dir, crops_dir = out / 'pages', out / 'ocr', out / 'crops'
        for d in (pages_dir, ocr_dir, crops_dir):
            d.mkdir(parents=True, exist_ok=True)
        timings = {}
        dpi = self.s.render_dpi

        # 1. document analyzer
        self.progress('analyze', 0.0, 'Phân loại trang')
        info = pdf_parser.analyze(pdf_path, password)
        n_pages = len(info)
        kinds = {p['kind'] for p in info}
        source_type = 'mixed' if len(kinds) > 1 else kinds.pop()

        # 2. render + OCR / text layer
        doc = open_pdf(pdf_path, password)
        engine = None
        page_boxes = {}
        t0 = time.time()
        for p in info:
            pno = p['index'] + 1
            self.progress('ocr', p['index'] / n_pages, f'Trang {pno}/{n_pages}')
            img_path = pages_dir / f'p{pno:02d}.png'
            box_path = ocr_dir / f'p{pno:02d}.json'
            if box_path.exists() and img_path.exists():
                page_boxes[pno] = json.loads(box_path.read_text())
                continue
            img = render_page(doc, p['index'], dpi)
            if p['kind'] == 'text':
                boxes = pdf_parser.text_page_boxes(p['words'], dpi)
            else:
                angle = estimate_skew(img)
                if abs(angle) >= DESKEW_MIN_DEG:
                    img, _ = deskew(img, angle)
                engine = engine or get_primary_engine(self.s)
                boxes = engine.read_page(img)
            cv2.imwrite(str(img_path), img)
            cv2.imwrite(str(pages_dir / f'p{pno:02d}.jpg'),
                        cv2.resize(img, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA),
                        [cv2.IMWRITE_JPEG_QUALITY, 80])
            box_path.write_text(json.dumps(boxes, ensure_ascii=False))
            page_boxes[pno] = boxes
        doc.close()
        timings['ocr_pages'] = round(time.time() - t0, 1)
        page_kind = {p['index'] + 1: p['kind'] for p in info}
        if 'scan' in page_kind.values():
            engine = engine or get_primary_engine(self.s)
        tess = get_tesseract(self.s)
        # crops work for every page; re-reading cells needs an OCR engine (scanned pages only)
        reader = CellReader(engine, tess, self._page_image_loader(pages_dir))

        # 3. bank adapter + header/footer
        first_text = ' '.join(b['text'] for b in page_boxes[1])
        adapter = detect_adapter(first_text, bank)
        header = parse_header(page_boxes[1], adapter,
                              table_top=min((b['yc'] for b in page_boxes[1] if adapter.header_re.search(b['text'])),
                                            default=None))
        footer = parse_footer(page_boxes[n_pages], adapter)

        if getattr(adapter, 'strategy', 'anchors') == 'ruled':
            # text-layer PDF with a ruled grid: read the cells directly (no OCR, no guessing)
            if 'scan' in page_kind.values():
                if adapter.name == 'generic':
                    raise ValueError('Chưa nhận diện được ngân hàng của bản scan này. Hiện đọc được bản scan Sacombank, '
                                     'và PDF có lớp chữ (bảng có kẻ) của mọi ngân hàng. Gửi file mẫu để bổ sung.')
                raise ValueError(f'Sao kê {adapter.display_name} dạng scan chưa được hỗ trợ (mới hỗ trợ PDF có lớp văn bản).')
            self.progress('parse', 0.0, 'Đọc bảng')
            t0 = time.time()
            parsed = adapter.parse_ruled(pdf_path, password)
            header, footer = parsed['header'], parsed['footer']
            txs = self._from_records(parsed['records'], dpi)
            if not txs:
                raise ValueError('Không tìm thấy giao dịch nào trong file.')
            metas = {}
            timings['fields'] = round(time.time() - t0, 1)
        else:
            # 4. table reconstruction
            self.progress('parse', 0.0, 'Khôi phục bảng')
            rows, metas = [], {}
            for pno in range(1, n_pages + 1):
                r, m = parse_page(pno, page_boxes[pno], adapter, dpi, pno == 1)
                metas[pno] = m
                rows.extend(r)
            if not rows:
                raise ValueError('Không tìm thấy giao dịch nào trong file.')

            # 5. build first-pass transactions (+ second pass on text fields of scanned rows)
            self.progress('fields', 0.0, 'Đọc lại các trường yếu')
            t0 = time.time()

            def build(i):
                r = rows[i]
                m = metas[r['page']]
                scan = page_kind[r['page']] == 'scan'
                boxes = cell_boxes(r, m, adapter)
                t = Transaction(stt=i + 1, page=r['page'])
                t.cells = {k: CellBox(page=r['page'], x0=v[0], y0=v[1], x1=v[2], y1=v[3]) for k, v in boxes.items()
                           if k in ('booking_date', 'value_date', 'time', 'txn_id', 'description', 'debit', 'credit', 'balance')}
                # dates
                dates = [d for d in r['dates'] if _date(d)]
                if len(dates) < 2 and scan:
                    for reading in reader.dates(r['page'], boxes['dates']):
                        reading = [d for d in reading if _date(d)]
                        if len(reading) >= 2:
                            dates = reading[:2]
                            t.notes.append('Ngày GD/HL lấy từ lần đọc 2.')
                            break
                if len(dates) == 1:
                    # keep the readable one in its own column
                    first_valid = r['dates'] and _date(r['dates'][0])
                    dates = [dates[0], None] if first_valid else [None, dates[0]]
                t.booking_date = _date(dates[0]) if dates else None
                t.value_date = _date(dates[1]) if len(dates) > 1 else None
                t.booking_time = r['time']
                # txn id
                txn = _clean_txn(lines_text(r['txn']).replace(' ', ''))
                t.confidence['txn_id'] = min((b['score'] for b in r['txn']), default=0.0)
                if not txn and scan:
                    prim, tes = reader.txn_id(r['page'], boxes['txn_id'])
                    txn = _clean_txn(prim.replace(' ', '')) or _clean_txn(tes)
                    t.confidence['txn_id'] = 0.5
                    t.notes.append('Số GD lấy từ lần đọc 2.')
                t.txn_id = txn
                # description
                prim = lines_text(r['desc'])
                if not prim and scan:
                    prim = reader.text(r['page'], boxes['description'])
                desc = prim
                if scan and self.s.fuse_descriptions:
                    desc = fuse(prim, clean_tesseract(reader.description_tesseract(r['page'], boxes['description'])))
                t.description = desc
                t.confidence['description'] = min((b['score'] for b in r['desc']), default=0.0)
                # amounts (first pass only; resolution happens in the validator)
                deb = [a for a in r['amt'] if a['side'] == 'debit']
                cre = [a for a in r['amt'] if a['side'] == 'credit']
                pick = lambda L: max(L, key=lambda a: (a['fmt_ok'], a['score'])) if L else None
                d_, c_ = pick(deb), pick(cre)
                bal_ok = [b for b in r['bal'] if b['fmt_ok'] and b['val'] >= 1000]
                b_ = max(bal_ok, key=lambda b: (len(b['raw']), b['score'])) if bal_ok else None
                t.ocr_raw = {
                    'debit': d_['val'] if d_ and d_['fmt_ok'] else None,
                    'credit': c_['val'] if c_ and c_['fmt_ok'] else None,
                    'balance': b_['val'] if b_ else None,
                    'debit_text': d_['raw'] if d_ else None, 'credit_text': c_['raw'] if c_ else None,
                    'balance_text': ' | '.join(b['raw'] for b in r['bal']) or None,
                }
                # STT as printed
                stt = int(r['stt']) if r['stt'] and r['stt'].isdigit() else None
                if stt != i + 1 and scan:
                    alt = reader.stt(r['page'], boxes['stt'])
                    if alt.isdigit():
                        stt = int(alt) if int(alt) == i + 1 or stt is None else stt
                t.stt_printed = stt
                return t

            with ThreadPoolExecutor(max_workers=max(1, self.s.workers)) as ex:
                txs = list(ex.map(build, range(len(rows))))
            lex = build_lexicon(t.description for t in txs)
            for t in txs:
                t.description = lexicon_fix(t.description, lex)
            timings['fields'] = round(time.time() - t0, 1)

        # 6. financial validation
        self.progress('validate', 0.0, 'Kiểm tra số dư')
        t0 = time.time()
        printed_opening = header.get('opening_ocr_value') if header.get('opening_ocr_fmt_ok') else None
        opening, opening_src = derive_opening(txs, printed_opening)

        cache = {}

        def candidates(i, col):
            if engine is None or page_kind[txs[i].page] != 'scan':
                return {}
            key = (i, col)
            if key not in cache:
                cb = txs[i].cells[col]
                cache[key] = reader.amount_candidates(cb.page, (cb.x0, cb.y0, cb.x1, cb.y1))
            return cache[key]

        resolve(txs, opening, candidates)
        check_dates(txs, header.get('period_from'), header.get('period_to'))
        check_txn_ids(txs, adapter)

        # printed totals: if the first pass could not read them, re-read that line
        if reader and page_kind[n_pages] == 'scan' and ('total_debit' not in footer) and footer.get('totals_label_box'):
            lb = footer['totals_label_box']
            box = (int(lb['x1']), int(lb['yc'] - 90 * dpi / 300), int(metas[n_pages]['bal_right'] + 60), int(lb['yc'] + 10))
            vals = []
            for text, _ in engine.read_crop(cv2.resize(reader.crop(n_pages, box), None, fx=2, fy=2,
                                                       interpolation=cv2.INTER_CUBIC)):
                for part in re.split(r'[|\s]+', text):
                    na = norm_amount(part)
                    if na and na[2] and na[0] > 0:
                        vals.append(na[0])
            if len(vals) >= 2:
                footer['total_debit'], footer['total_credit'] = vals[0], vals[1]
        rec = reconcile(txs, opening, opening_src, footer, header.get('opening_ocr'))
        timings['validate'] = round(time.time() - t0, 1)

        # 7. review crops (every cell a human must check + footer/opening evidence)
        if reader:
            for t in txs:
                for cell in set(t.review_cells) | set(t.fixed_cells):
                    cb = t.cells.get(cell)
                    if cb:
                        self._save_crop(reader, cb, crops_dir / f'{t.stt}_{cell}.png')
            for key in ('totals_label_box', 'ending_label_box'):
                lb = footer.get(key)
                if lb and metas:
                    cb = CellBox(page=n_pages, x0=int(lb['x0']), y0=int(lb['yc'] - 90), x1=int(metas[n_pages]['bal_right'] + 60), y1=int(lb['yc'] + 40))
                    self._save_crop(reader, cb, crops_dir / f'footer_{key.split("_")[0]}.png')

        account = header.get('account_no_ocr')
        if not account or len(account) < 9:
            account = adapter.account_from_transactions(txs, account) or account
        res = StatementResult(
            bank=adapter.display_name,
            account_no=account,
            account_holder=header.get('holder'),
            currency=header.get('currency'),
            period_from=header.get('period_from'),
            period_to=header.get('period_to'),
            source_type=source_type,
            pages=n_pages,
            engine=(engine.name if engine else 'pdf-text') + (' + tesseract' if engine else ''),
            transactions=txs,
            reconciliation=rec,
            timings={**timings, 'total': round(time.time() - t_start, 1)},
            columns=list(adapter.export_columns),
        )
        self.progress('done', 1.0, 'Hoàn tất')
        return res

    @staticmethod
    def _from_records(records, dpi):
        """Records read directly from a ruled text-layer table -> Transactions."""
        k = dpi / 72.0
        txs = []
        for i, rec in enumerate(records):
            t = Transaction(stt=i + 1, page=rec['page'])
            t.booking_date = _date(rec['booking_date'])
            t.value_date = _date(rec['value_date'])
            t.booking_time = rec['time']
            t.txn_id = rec['txn_id']
            t.description = rec['description']
            t.extra = rec.get('extra', {})
            t.stt_printed = rec.get('stt_printed')
            ok = rec.get('amount_ok', {})
            t.ocr_raw = {c: (rec[c] if ok.get(c, True) else None) for c in ('debit', 'credit', 'balance')}
            t.ocr_raw.update({f'{c}_text': rec.get('raw', {}).get(c) for c in ('debit', 'credit', 'balance')})
            bad = [c for c in ('debit', 'credit', 'balance') if not ok.get(c, True)]
            if bad:
                t.notes.append('Số tiền có phần lẻ hoặc sai định dạng: ' + ', '.join(f'{c}="{rec["raw"][c]}"' for c in bad))
            t.confidence = {'txn_id': 1.0, 'description': 1.0}
            t.cells = {name: CellBox(page=rec['page'], x0=int(b[0] * k), y0=int(b[1] * k), x1=int(b[2] * k), y1=int(b[3] * k))
                       for name, b in rec.get('bboxes', {}).items()}
            txs.append(t)
        return txs

    @staticmethod
    def _save_crop(reader, cb, path, pad=10):
        img = reader.crop(cb.page, (cb.x0, cb.y0, cb.x1, cb.y1), pad=pad)
        if img.size:
            cv2.imwrite(str(path), img)


# ---------------------------------------------------------------------- corrections
def apply_corrections(res: StatementResult, corrections):
    """Apply human corrections [{stt, cell, value}] and re-run the checks.

    A confirmed cell is never overwritten by the pipeline again. Rows still
    failing the balance equation after the edits are re-flagged.
    """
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
