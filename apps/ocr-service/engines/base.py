"""Common interface for OCR engines.

A "box" is a dict: x0, y0, x1, y1, xc, yc, text, score (pixel coords on the page image).
"""


def make_box(x0, y0, x1, y1, text, score):
    return {'x0': float(x0), 'y0': float(y0), 'x1': float(x1), 'y1': float(y1),
            'xc': (x0 + x1) / 2.0, 'yc': (y0 + y1) / 2.0, 'text': text, 'score': float(score)}


def poly_to_box(poly, text, score):
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return make_box(min(xs), min(ys), max(xs), max(ys), text, score)


class OCREngine:
    name = 'base'

    def read_page(self, gray):
        """Detect + recognise every text line on a page. Returns list of boxes."""
        raise NotImplementedError

    def read_crop(self, gray):
        """Detect + recognise inside a small crop. Returns [(text, score)] left to right."""
        boxes = self.read_page(gray)
        boxes.sort(key=lambda b: b['x0'])
        return [(b['text'], b['score']) for b in boxes]
