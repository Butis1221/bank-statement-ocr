"""Photos of the pages (JPG / PNG / HEIC, any orientation) become one PDF that reads like the statement."""
import io

import numpy as np
import pypdfium2 as pdfium
import pytest
from PIL import Image

import photos
from config import Settings
from make_banks import write
from pipeline import Pipeline


def _page_photo(pdf, i, turn_exif=False):
    """A page as a phone would save it: a little tilted, JPEG. With turn_exif the pixels lie sideways and
    the orientation tag says how to stand them up."""
    img = pdfium.PdfDocument(str(pdf))[i].render(scale=220 / 72).to_pil().convert('RGB')
    img = img.rotate(1.2, expand=True, fillcolor=(235, 235, 230))
    buf = io.BytesIO()
    if turn_exif:
        img = img.transpose(Image.Transpose.ROTATE_90)            # stored turned left...
        exif = Image.Exif()
        exif[0x0112] = 6                                          # ...shown turned right: upright
        img.save(buf, 'JPEG', quality=85, exif=exif)
    else:
        img.save(buf, 'JPEG', quality=85)
    return buf.getvalue()


def test_photos_become_pages_in_order(tmp_path):
    tx, _ = write('vcb', tmp_path / 's.pdf', n=30)
    n = len(pdfium.PdfDocument(str(tmp_path / 's.pdf')))
    job = tmp_path / 'job'
    job.mkdir()
    for i in range(n):
        (job / f'photo_{i + 1:03d}.jpg').write_bytes(_page_photo(tmp_path / 's.pdf', i, turn_exif=(i == 0)))
    assert photos.to_pdf(job) == n
    assert not photos.photos_in(job) and (job / 'input.pdf').exists()
    doc = pdfium.PdfDocument(str(job / 'input.pdf'))
    assert len(doc) == n
    w, h = doc[0].get_size()
    assert h > w                                                   # the orientation tag was applied
    pytest.importorskip('rapidocr_onnxruntime')
    res = Pipeline(Settings(allow_scan=True)).run(job / 'input.pdf', job)
    assert [(t.debit, t.credit, t.balance) for t in res.transactions] == [(t['debit'], t['credit'], t['balance']) for t in tx]
    assert all(t.status == 'OK' for t in res.transactions)
    assert any(c.name == 'Ảnh chụp' and f'{n} ảnh' in c.detail for c in res.reconciliation.checks)


def test_png_and_heic(tmp_path):
    job = tmp_path / 'job'
    job.mkdir()
    page = Image.fromarray(np.full((1400, 1000), 250, np.uint8))
    page.save(job / 'photo_001.png')
    heif = pytest.importorskip('pillow_heif')
    heif.from_pillow(page.convert('RGB')).save(str(job / 'photo_002.heic'))
    assert photos.to_pdf(job) == 2
    assert len(pdfium.PdfDocument(str(job / 'input.pdf'))) == 2


def test_not_an_image(tmp_path):
    (tmp_path / 'photo_001.jpg').write_bytes(b'\xff\xd8\xff not really a jpeg')
    with pytest.raises(ValueError, match='ảnh số 1'):
        photos.to_pdf(tmp_path)
