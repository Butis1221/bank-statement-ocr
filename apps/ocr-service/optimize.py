"""Shrink a big scanned PDF before it is read.

Phone and office scanners often store every page as a lossless colour picture: five pages can weigh
25 MB. VERA reads in shades of grey at about 300 dpi, so each scanned page is rebuilt as one greyscale
JPEG at the resolution it already has (never more than 300 dpi). Pages with a text layer are copied as
they are. The smaller file is what gets read, handed to the OCR machine and shown in the review.

Nothing changes when the file is small already, password protected, has no scanned page, or would not
get much smaller.
"""
import io
import json
import logging
import os
from pathlib import Path

log = logging.getLogger('optimize')

MIN_BYTES = 3 << 20          # smaller files are left alone
MAX_DPI = 300                # what the OCR needs; more is only weight
MAX_SIDE = 4200              # pixels on the long side of a page, whatever its size
QUALITY = 85                 # JPEG quality: text edges stay clean, the file gets 5-15x smaller
KEEP_RATIO = 0.7             # use the new file only when it is at least 30% smaller
NOTE = 'optimized.json'      # what was done, for the result page (travels with the job to the OCR machine)


def _scan_page(page):
    """(is a scan page, dpi of its biggest picture). A scan page has no text and at least one picture."""
    import pypdfium2.raw as raw
    if page.get_textpage().count_chars() > 20:
        return False, None
    best = None
    for o in page.get_objects(max_depth=2):
        if o.type != raw.FPDF_PAGEOBJ_IMAGE:
            continue
        try:
            m = o.get_metadata()
        except Exception:
            continue
        if m.width * m.height and (best is None or m.width * m.height > best[0]):
            best = (m.width * m.height, m.horizontal_dpi or None)       # as placed on the page
    return best is not None, (best[1] if best else None)


def shrink(pdf_path, password=None, progress=None):
    """Rewrite `pdf_path` in place when that pays off. Returns the note (dict) or None when left alone."""
    import pypdfium2 as pdfium
    from PIL import Image

    pdf_path = Path(pdf_path)
    before = pdf_path.stat().st_size
    if before < MIN_BYTES or password:
        return None
    try:
        src = pdfium.PdfDocument(str(pdf_path))
    except pdfium.PdfiumError:                       # needs a password, or damaged: the reader will say so
        return None
    try:
        kinds = [_scan_page(src[i]) for i in range(len(src))]
        if not any(scan for scan, _ in kinds):
            return None
        out = pdfium.PdfDocument.new()
        for i, (scan, dpi) in enumerate(kinds):
            if progress:
                progress('optimize', i / len(src), f'Tối ưu tệp: trang {i + 1}/{len(src)}')
            page = src[i]
            if not scan:
                out.import_pages(src, [i])
                continue
            w, h = page.get_size()
            dpi = min(MAX_DPI, max(100.0, dpi or MAX_DPI), MAX_SIDE * 72.0 / max(w, h))
            bmp = page.render(scale=dpi / 72.0, grayscale=True, fill_color=(255, 255, 255, 255))
            img = bmp.to_pil().convert('L')
            buf = io.BytesIO()
            img.save(buf, 'JPEG', quality=QUALITY, optimize=True, dpi=(round(dpi), round(dpi)))
            buf.seek(0)
            new = out.new_page(w, h)
            pic = pdfium.PdfImage.new(out)
            pic.load_jpeg(buf, inline=True)
            pic.set_matrix(pdfium.PdfMatrix().scale(w, h))
            new.insert_obj(pic)
            new.gen_content()
            img.close()
        tmp = pdf_path.with_suffix('.small.pdf')
        out.save(str(tmp))
        out.close()
    finally:
        src.close()
    after = tmp.stat().st_size
    if after > KEEP_RATIO * before:
        tmp.unlink(missing_ok=True)
        return None
    os.replace(tmp, pdf_path)
    note = {'before': before, 'after': after, 'scan_pages': sum(1 for s, _ in kinds if s), 'pages': len(kinds)}
    (pdf_path.parent / NOTE).write_text(json.dumps(note))
    log.info('optimized %s: %.1f MB -> %.1f MB', pdf_path.parent.name, before / 1e6, after / 1e6)
    return note


def note_text(d):
    """The line shown with the checks, or None."""
    try:
        n = json.loads((Path(d) / NOTE).read_text())
    except (OSError, ValueError):
        return None
    mb = lambda b: f'{b / 1048576:.1f}'.replace('.', ',')
    return (f'Tệp gốc {mb(n["before"])} MB đã được nén còn {mb(n["after"])} MB trước khi đọc '
            f'({n["scan_pages"]}/{n["pages"]} trang scan chuyển sang ảnh xám, giữ nguyên độ phân giải)')
