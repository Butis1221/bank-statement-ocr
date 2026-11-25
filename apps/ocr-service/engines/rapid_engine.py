"""RapidOCR engine: the same PP-OCR detection/recognition models, run with ONNX Runtime.

Used when PaddlePaddle is not installed or its models cannot be downloaded.
The rapidocr_onnxruntime wheel ships its models, so it works fully offline.
"""
from .base import OCREngine, poly_to_box


class RapidEngine(OCREngine):
    name = 'rapidocr:PP-OCRv4'

    def __init__(self, max_side_len=2000, threads=0):
        from rapidocr_onnxruntime import RapidOCR
        # max_side_len: the page is shrunk to this before text detection. Detection memory grows with
        # its square: 2000 px needs ~1 GB per A4 page at 300 DPI, 1280 px ~0.6 GB (OCR_MAX_SIDE)
        kw = {'intra_op_num_threads': threads} if threads and threads > 0 else {}
        self.ocr = RapidOCR(max_side_len=max_side_len, **kw)

    def read_page(self, gray):
        res, _ = self.ocr(gray)
        return [poly_to_box(b, t, s) for b, t, s in (res or []) if t]
