"""Photos of a statement (one per page) -> one PDF, read like a scan.

The API saves the photos of an upload as photo_001.<ext>, photo_002.<ext>... in the job folder, in the
order the person chose them. Before anything else the job turns them into input.pdf: every photo upright
(the camera's orientation tag), in shades of grey, one JPEG page each. The photos are then deleted.
"""
import io
import json
import logging
import re
from pathlib import Path

log = logging.getLogger('photos')

PATTERN = re.compile(r'^photo_\d{3}\.[a-z0-9]{2,5}$')
MAX_SIDE = 4200              # pixels on the long side: more is only weight for the OCR
MIN_SIDE = 2400              # a small photo (a chat app shrinks them) is enlarged a little: OCR likes ~300 dpi
QUALITY = 88
A4 = (595.0, 842.0)          # points; pages get the photo's shape, scaled to about this size
NOTE = 'photos.json'


def photos_in(d):
    return sorted(p for p in Path(d).iterdir() if PATTERN.match(p.name))


def _open(path):
    from PIL import Image, ImageOps
    try:                                             # iPhone photos (HEIC), when the library is there
        from pillow_heif import register_heif_opener
        register_heif_opener()
    except ImportError:
        pass
    img = Image.open(path)
    img.load()
    return ImageOps.exif_transpose(img)


def to_pdf(d, progress=None):
    """Build d/input.pdf from the photos in d. Returns the number of pages (0: no photos)."""
    import pypdfium2 as pdfium
    from PIL import Image

    d = Path(d)
    paths = photos_in(d)
    if not paths:
        return 0
    doc = pdfium.PdfDocument.new()
    for i, path in enumerate(paths):
        if progress:
            progress('analyze', i / len(paths), f'Ghép ảnh thành PDF: ảnh {i + 1}/{len(paths)}')
        try:
            img = _open(path)
        except Exception as e:
            raise ValueError(f'Không mở được ảnh số {i + 1}. Hãy gửi ảnh JPG hoặc PNG.') from e
        img = img.convert('L')
        w, h = img.size
        long = max(w, h)
        k = MAX_SIDE / long if long > MAX_SIDE else (min(MIN_SIDE / long, 2.0) if long < MIN_SIDE else 1.0)
        if k != 1.0:
            img = img.resize((round(w * k), round(h * k)), Image.LANCZOS)
            w, h = img.size
        buf = io.BytesIO()
        img.save(buf, 'JPEG', quality=QUALITY, optimize=True)
        img.close()
        buf.seek(0)
        s = min(A4[0] / w, A4[1] / h) if w < h else min(A4[1] / w, A4[0] / h)
        pw, ph = w * s, h * s
        page = doc.new_page(pw, ph)
        pic = pdfium.PdfImage.new(doc)
        pic.load_jpeg(buf, inline=True)
        pic.set_matrix(pdfium.PdfMatrix().scale(pw, ph))
        page.insert_obj(pic)
        page.gen_content()
    tmp = d / 'input.pdf.part'
    doc.save(str(tmp))
    doc.close()
    tmp.replace(d / 'input.pdf')
    for p in paths:
        p.unlink(missing_ok=True)
    (d / NOTE).write_text(json.dumps({'photos': len(paths)}))
    log.info('job %s: %d photos -> input.pdf', d.name, len(paths))
    return len(paths)


def note_text(d):
    try:
        n = json.loads((Path(d) / NOTE).read_text())['photos']
    except (OSError, ValueError, KeyError):
        return None
    return f'Đọc từ {n} ảnh chụp (mỗi ảnh một trang, theo thứ tự đã chọn)'
