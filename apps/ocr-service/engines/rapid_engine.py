"""RapidOCR engine: the same PP-OCR detection/recognition models, run with ONNX Runtime.

Used when PaddlePaddle is not installed or its models cannot be downloaded.
The rapidocr_onnxruntime wheel ships its models, so it works fully offline.
"""
from .base import OCREngine, poly_to_box


class RapidEngine(OCREngine):
    name = 'rapidocr:PP-OCRv4'

    def __init__(self):
        from rapidocr_onnxruntime import RapidOCR
        self.ocr = RapidOCR()

    def read_page(self, gray):
        res, _ = self.ocr(gray)
        return [poly_to_box(b, t, s) for b, t, s in (res or []) if t]
