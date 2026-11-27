"""A big scan (pages stored as lossless colour pictures) is made smaller before it is read; nothing else changes."""
import numpy as np
import pypdfium2 as pdfium
import pytest
from PIL import Image

import optimize
from config import Settings
from make_banks import write
from make_statement import make_scanned
from pipeline import Pipeline


def _heavy(scan, out):
    """The scan again, each page a lossless colour picture with paper texture (how phone scanners save)."""
    src = pdfium.PdfDocument(str(scan))
    doc = pdfium.PdfDocument.new()
    rng = np.random.default_rng(1)
    for i in range(len(src)):
        w, h = src[i].get_size()
        img = np.array(src[i].render(scale=200 / 72).to_pil().convert('RGB')).astype(np.int16)
        img = np.clip(img - rng.integers(0, 18, img.shape), 0, 255).astype(np.uint8)   # grain: flate cannot shrink it
        page = doc.new_page(w, h)
        pic = pdfium.PdfImage.new(doc)
        pic.set_bitmap(pdfium.PdfBitmap.from_pil(Image.fromarray(img)))
        pic.set_matrix(pdfium.PdfMatrix().scale(w, h))
        page.insert_obj(pic)
        page.gen_content()
    doc.save(str(out))
    return out


def _rows(res):
    return [(t.booking_date, t.debit, t.credit, t.balance) for t in res.transactions]


def test_big_scan_is_shrunk_and_reads_the_same(tmp_path):
    pytest.importorskip('rapidocr_onnxruntime')
    tx, _ = write('vcb', tmp_path / 's.pdf', n=12)
    (tmp_path / 'a').mkdir()
    heavy = _heavy(make_scanned(tmp_path / 's.pdf', tmp_path / 'scan.pdf'), tmp_path / 'a' / 'input.pdf')
    before = heavy.stat().st_size
    assert before > optimize.MIN_BYTES
    (tmp_path / 'b').mkdir()
    small = tmp_path / 'b' / 'input.pdf'
    small.write_bytes(heavy.read_bytes())
    note = optimize.shrink(small)
    assert note and note['after'] < 0.5 * before and small.stat().st_size == note['after']
    assert len(pdfium.PdfDocument(str(small))) == len(pdfium.PdfDocument(str(heavy)))
    res = Pipeline(Settings(allow_scan=True)).run(small, tmp_path / 'b')
    assert len(res.transactions) == len(tx) and _rows(res) == _rows(Pipeline(Settings(allow_scan=True)).run(heavy, tmp_path / 'a'))
    shown = next(c for c in res.reconciliation.checks if c.name == 'Tối ưu tệp')
    assert 'MB' in shown.detail and shown.ok


def test_small_text_and_protected_files_are_left_alone(tmp_path):
    write('vcb', tmp_path / 's.pdf', n=8)
    raw = (tmp_path / 's.pdf').read_bytes()
    assert optimize.shrink(tmp_path / 's.pdf') is None                    # small
    assert optimize.shrink(tmp_path / 's.pdf', password='x') is None      # protected: never rewritten
    assert (tmp_path / 's.pdf').read_bytes() == raw and not (tmp_path / optimize.NOTE).exists()
    old = optimize.MIN_BYTES
    try:                                                                 # a text PDF, even a big one: no scan page
        optimize.MIN_BYTES = 0
        assert optimize.shrink(tmp_path / 's.pdf') is None
    finally:
        optimize.MIN_BYTES = old
    assert (tmp_path / 's.pdf').read_bytes() == raw
