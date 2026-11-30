"""End-to-end conversion: PDF -> StatementResult (+ review crops, + Excel).

Upload PDF -> Document Analyzer (text layer or scan, per page)
  text page -> pdfplumber words           scan page -> render -> deskew -> OCR
  -> Table Reconstruction (bank adapter) -> second pass on weak cells
  -> Financial Validation (balance chain, totals, integrity) -> review crops -> Excel
"""
import difflib
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import cv2

from config import Settings
from corrections import _date, apply_corrections  # noqa: F401  (re-exported for cli / tests)
from engines import get_primary_engine, get_tesseract, page_engine
from models import CellBox, Check, Money, StatementResult, Transaction
from parsers import pdf_parser
from parsers.banks import detect_adapter
from parsers.banks.generic import bank_name, has_cents
from parsers.column_table import NoTable, read_statement
from parsers.header import parse_footer, parse_header
from parsers.table_parser import DATE_RE, cell_boxes, fix_digits, lines_text, norm_amount, parse_page
from preprocessing import deskew, estimate_skew, open_pdf, render_page
from recovery.description import build_lexicon, clean_tesseract, fuse, lexicon_fix
from recovery.reocr import CellReader
from validators.balance import chain_failures, resolve
from validators.reconciliation import derive_opening, reconcile
from validators.transaction import check_dates, check_txn_ids

log = logging.getLogger('pipeline')


class NeedsScanWorker(ValueError):
    """The statement has scanned pages and this worker is not allowed to OCR (OCR_ALLOW_SCAN=0)."""
DESKEW_MIN_DEG = 0.3


def _clean_txn(x):
    x = re.sub(r'[^A-Za-z0-9-]', '', x or '')
    return re.sub(r'^[^A-Z0-9]+|[^A-Z0-9-]+$', '', x)


def _chain(rows):
    """How many (debit, credit, balance) rows have a balance that follows from the row before."""
    ok, prev = 0, None
    for deb, cre, bal in rows:
        if prev is not None and bal is not None and bool(deb) != bool(cre) and prev + (cre or 0) - (deb or 0) == bal:
            ok += 1
        if bal is not None:
            prev = bal
    return ok


def _links(records):
    """Rows of a reader's result whose balance is proven by the row before, in whichever order the statement
    is printed (oldest first, or newest first as some banks and apps do)."""
    rows = [(r.get('debit'), r.get('credit'), r.get('balance')) for r in records]
    return max(_chain(rows), _chain(rows[::-1]))


def _oldest_first(txs):
    """Statements printed newest first are turned around: every check and the output assume time order.
    True if the rows were reversed."""
    rows = [(t.ocr_raw.get('debit'), t.ocr_raw.get('credit'), t.ocr_raw.get('balance')) for t in txs]
    fwd, rev = _chain(rows), _chain(rows[::-1])
    if not (rev > fwd and rev >= max(3, 0.5 * (len(txs) - 1))):
        return False
    txs.reverse()
    for i, t in enumerate(txs):
        t.stt, t.stt_printed = i + 1, None           # printed numbers count the other way: not comparable
    return True


def _dated(records):
    """How many rows have a readable date."""
    return sum(1 for r in records if r.get("booking_date"))


def _top_text(boxes, frac=0.3):
    """Text of the top of a page (where the bank prints its name), in reading order."""
    if not boxes:
        return ''
    bottom = max(b['y1'] for b in boxes)
    return ' '.join(b['text'] for b in sorted(boxes, key=lambda b: (round(b['yc'] / 20), b['x0'])) if b['yc'] < bottom * frac)


class Pipeline:
    def __init__(self, settings: Settings | None = None, progress=None):
        self.s = settings or Settings()
        self.progress = progress or (lambda stage, frac, msg='': None)
        self.diag = {}                      # what was seen while reading: for a masked layout of a bad result

    # ------------------------------------------------------------------ helpers
    def _page_image_loader(self, pages_dir):
        @lru_cache(maxsize=4)
        def load(p):
            return cv2.imread(str(pages_dir / f'p{p:02d}.png'), cv2.IMREAD_GRAYSCALE)
        return load

    # ------------------------------------------------------------------ main
    def run(self, pdf_path, out_dir, password=None, bank=None) -> StatementResult:
        t_start = time.time()
        Money.decimals = 0                  # found out from the statement itself (see the reader loop)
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
        if 'scan' in kinds and not self.s.allow_scan:
            n_scan = sum(1 for p in info if p['kind'] == 'scan')
            raise NeedsScanWorker(f'Tệp có {n_scan}/{n_pages} trang là bản scan (ảnh, không có lớp chữ). Máy chủ này chỉ đọc '
                             'PDF có lớp chữ: hãy tải sao kê dạng PDF xuất trực tiếp từ ngân hàng (bôi đen được chữ).')
        source_type = 'mixed' if len(kinds) > 1 else kinds.pop()

        # 2. render + OCR / text layer
        doc = open_pdf(pdf_path, password)
        engine = None
        page_boxes = {}
        t0 = time.time()
        # pages are OCR'd OCR_PAGE_WORKERS at a time (ONNX Runtime and OpenCV release the GIL); the PDF
        # renderer is not thread-safe, so rendering is serialised; each thread has its own OCR engine
        n_threads = max(1, min(self.s.page_workers, sum(1 for p in info if p['kind'] == 'scan') or 1))
        doc_lock, prog_lock, local, done = threading.Lock(), threading.Lock(), threading.local(), [0]
        self.progress('ocr', 0.0, f'Trang 0/{n_pages}')

        def ocr_engine():
            if n_threads == 1:
                return get_primary_engine(self.s)
            if not hasattr(local, 'engine'):
                local.engine = page_engine(self.s)
            return local.engine

        osd, turned = get_tesseract(self.s), []

        def one_page(p):
            pno = p['index'] + 1
            img_path = pages_dir / f'p{pno:02d}.png'
            box_path = ocr_dir / f'p{pno:02d}.json'
            if box_path.exists() and img_path.exists():
                boxes = json.loads(box_path.read_text())
            else:
                with doc_lock:
                    img = render_page(doc, p['index'], dpi)
                if p['kind'] == 'text':
                    boxes = pdf_parser.text_page_boxes(p['words'], dpi)
                else:
                    turn = osd.rotation(img)             # scanned sideways or upside down: turn it upright first
                    if turn:
                        img = cv2.rotate(img, {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180,
                                               270: cv2.ROTATE_90_COUNTERCLOCKWISE}[turn])
                        with prog_lock:
                            turned.append(pno)
                    angle = estimate_skew(img)
                    if abs(angle) >= DESKEW_MIN_DEG:
                        img, _ = deskew(img, angle)
                    boxes = ocr_engine().read_page(img)
                cv2.imwrite(str(img_path), img)
                cv2.imwrite(str(pages_dir / f'p{pno:02d}.jpg'),
                            cv2.resize(img, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA),
                            [cv2.IMWRITE_JPEG_QUALITY, 80])
                box_path.write_text(json.dumps(boxes, ensure_ascii=False))
                del img
            with prog_lock:
                done[0] += 1
                self.progress('ocr', done[0] / n_pages, f'Trang {done[0]}/{n_pages}')
            return pno, boxes

        if n_threads == 1:
            results = map(one_page, info)
        else:
            pool = ThreadPoolExecutor(n_threads)
            results = pool.map(one_page, info)
        for pno, boxes in results:
            page_boxes[pno] = boxes
        if n_threads > 1:
            pool.shutdown()
        doc.close()
        timings['ocr_pages'] = round(time.time() - t0, 1)
        self.diag['turned_pages'] = sorted(turned)
        page_kind = {p['index'] + 1: p['kind'] for p in info}
        self.diag.update(dpi=dpi, page_boxes=page_boxes, info={
            p['index'] + 1: {'kind': p['kind'], 'width': p['width'], 'height': p['height'],
                             'rules': [[round(v * dpi / 72.0) for v in r] for r in p.get('rules', [])]} for p in info})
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

        strategy = getattr(adapter, 'strategy', 'anchors')
        present = None                      # fields this statement has (None: all of them)
        self.diag.update(adapter=adapter.name, reader=strategy)
        if strategy != 'anchors':
            self.progress('parse', 0.0, 'Đọc bảng')
            t0 = time.time()
            # Two ways to read a table: by its grid (text pages with ruling lines: the cells are exact) and by
            # its column titles (any page, scans included). The statement itself says which one read it
            # right: the balance of each row must follow from the row before.
            for attempt in (0, 1):
                cands = []
                if strategy == 'ruled' and 'text' in page_kind.values():
                    try:
                        grid = adapter.parse_ruled(pdf_path, password)
                        if grid['records']:
                            cands.append(('grid', grid, dpi / 72.0))
                    except Exception as e:              # no grid, another form of this bank, ...
                        log.info('grid reader gave nothing: %s', str(e)[:200])
                if not cands or 'scan' in page_kind.values() or _links(cands[0][1]['records']) < len(cands[0][1]['records']) - 1 \
                        or _dated(cands[0][1]['records']) < 0.9 * len(cands[0][1]['records']):
                    try:
                        cands.append(('columns', read_statement(page_boxes, page_kind), 1.0))
                    except NoTable:
                        if not cands:
                            raise
                self.diag['scores'] = {c[0]: [_links(c[1]['records']), _dated(c[1]['records']), len(c[1]['records'])] for c in cands}
                # balances first, then dates: the reader that proves more rows and reads more dates
                chosen, parsed, scale = max(cands, key=lambda c: (_links(c[1]['records']), _dated(c[1]['records']), c[0] == 'grid'))
                cents = sum(1 for r in parsed['records'] if any(has_cents(v) for v in (r.get('raw') or {}).values()))
                if attempt == 0 and cents >= max(2, 0.05 * len(parsed['records'])):
                    # a currency with cents (USD, EUR...): read everything again in cents, so the balance
                    # checks stay exact whole-number arithmetic
                    Money.decimals = 2
                    continue
                break
            self.diag.update(reader=chosen, cols=next((c[1].get('cols') for c in cands if c[0] == 'columns'), None))
            if chosen == 'columns':
                adapter.export_columns = parsed['columns']
                present = parsed['present']
            elif parsed.get('columns'):                  # the generic grid reader knows the statement's columns too
                adapter.export_columns = parsed['columns']
            if adapter.name == 'generic':
                adapter.display_name = parsed.get('bank') or bank_name(_top_text(page_boxes[1])) or 'Ngân hàng khác'
            header, footer = parsed['header'], parsed['footer']
            txs = self._from_records(parsed['records'], dpi, scale)
            if not txs:
                raise ValueError('Không tìm thấy giao dịch nào trong file.')
            metas = {}
            scanned = [t for t in txs if page_kind[t.page] == 'scan' and t.description and 'description' in t.cells]
            if scanned and self.s.fuse_descriptions:
                # PP-OCR drops spaces ("Thanhtoanhoadon"): take word spacing from Tesseract
                self.progress('fields', 0.0, 'Đọc lại diễn giải')

                def spaced(t):
                    cb = t.cells['description']
                    try:
                        tess_text = reader.description_tesseract(t.page, (cb.x0, cb.y0, cb.x1, cb.y1))
                    except Exception:            # Tesseract missing or failing: keep the first reading
                        return t.description
                    spaced_text = fuse(t.description, clean_tesseract(tess_text))
                    # keep PP-OCR's letters: only accept Tesseract's spacing, never a different reading
                    same = difflib.SequenceMatcher(None, t.description.replace(' ', ''), spaced_text.replace(' ', ''),
                                                   autojunk=False).ratio()
                    return spaced_text if same >= 0.9 else t.description
                with ThreadPoolExecutor(max_workers=max(1, self.s.workers)) as ex:
                    for t, d in zip(scanned, ex.map(spaced, scanned)):
                        t.description = d
                lex = build_lexicon(t.description for t in txs)
                for t in scanned:
                    t.description = lexicon_fix(t.description, lex)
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
        newest_first = _oldest_first(txs)
        self.diag['newest_first'] = newest_first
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

        resolve(txs, opening, candidates, closing=footer.get('ending_balance'))
        check_dates(txs, header.get('period_from'), header.get('period_to'), present)
        check_txn_ids(txs, adapter, fields=present)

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
        import optimize
        import photos
        shrunk = optimize.note_text(out)
        if shrunk:
            rec.checks.insert(0, Check(name='Tối ưu tệp', ok=True, detail=shrunk))
        from_photos = photos.note_text(out)
        if from_photos:
            rec.checks.insert(0, Check(name='Ảnh chụp', ok=True, detail=from_photos))
        if newest_first:
            rec.checks.insert(0, Check(name='Thứ tự giao dịch', ok=True,
                                       detail='Sao kê in giao dịch mới nhất trước; đã xếp lại theo thời gian (cũ trước, mới sau)'))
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
            decimals=Money.decimals,
        )
        bad = sum(1 for t in txs if t.status == 'REVIEW' and set(t.review_cells) & {'debit', 'credit', 'balance'})
        fields = sum(1 for t in txs if set(t.review_cells) & {'booking_date', 'value_date', 'time', 'txn_id'})
        self.diag['quality'] = {'rows': len(txs), 'amount_review_rows': bad, 'field_review_rows': fields}
        self.progress('done', 1.0, 'Hoàn tất')
        return res

    @staticmethod
    def _from_records(records, dpi, scale=None):
        """Records read from a table (ruled text layer: PDF points, scale dpi/72; column reader: pixels,
        scale 1) -> Transactions."""
        k = dpi / 72.0 if scale is None else scale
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
            t.confidence = {'txn_id': 1.0, 'description': 1.0, **rec.get('confidence', {})}
            t.notes += rec.get('notes', [])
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
