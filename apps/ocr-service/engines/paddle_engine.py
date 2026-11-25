"""PaddleOCR 3.x engine (primary engine in the plan; PP-OCRv6 by default).

Models are downloaded by PaddleOCR on first use (HuggingFace / BOS). In an
offline deployment, pre-download them and point PADDLE_PDX_CACHE_HOME at the cache.
"""
import cv2

from .base import OCREngine, poly_to_box


class PaddleEngine(OCREngine):
    name = 'paddleocr'

    def __init__(self, det_model='PP-OCRv6_medium_det', rec_model='PP-OCRv6_medium_rec'):
        from paddleocr import PaddleOCR  # imported lazily: optional dependency
        self.ocr = PaddleOCR(
            text_detection_model_name=det_model,
            text_recognition_model_name=rec_model,
            use_doc_orientation_classify=False,
            use_doc_unwarping=False,
            use_textline_orientation=False,
        )
        self.name = f'paddleocr:{rec_model}'

    def read_page(self, gray):
        img = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR) if gray.ndim == 2 else gray
        out = []
        for res in self.ocr.predict(img):
            polys = res.get('rec_polys')
            if polys is None:
                polys = res.get('dt_polys', [])
            for poly, text, score in zip(polys, res['rec_texts'], res['rec_scores']):
                if text:
                    out.append(poly_to_box([tuple(p) for p in poly], text, score))
        return out
