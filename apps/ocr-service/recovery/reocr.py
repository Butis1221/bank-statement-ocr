"""Second OCR pass on single cells (plan section 5, steps 3-5).

Crop the cell, build enhanced variants, read every variant with both engines and
return every distinct well-formed reading with the list of sources that produced
it. Choosing among candidates is the validator's job (balance equation).
"""
import re

from engines.tesseract_engine import DATE_CHARS, DIGITS, TXN_CHARS
from parsers.table_parser import DATE_RE, fix_digits, norm_amount
from preprocessing.denoise import enhance_variants, upscale


class CellReader:
    def __init__(self, primary, tesseract, page_image):
        """page_image(page_no) -> grayscale ndarray of the rendered page."""
        self.primary = primary
        self.tess = tesseract
        self.page_image = page_image

    def crop(self, page, box, pad=0):
        img = self.page_image(page)
        x0, y0, x1, y1 = box
        h, w = img.shape[:2]
        return img[max(0, y0 - pad):min(h, y1 + pad), max(0, x0 - pad):min(w, x1 + pad)]

    def amount_candidates(self, page, box, min_value=100):
        cell = self.crop(page, box)
        if cell.size == 0:
            return {}
        cands = {}
        for vname, img in enhance_variants(cell):
            readings = [t for t, _ in self.primary.read_crop(img)]
            for src, texts in ((f'{self.primary.name}:{vname}', readings),
                               (f'tesseract:{vname}', [self.tess.read(img, psm=7, whitelist=DIGITS)])):
                for text in texts:
                    for part in re.split(r'\s+', text):
                        na = norm_amount(part)
                        if na and na[2] and na[0] >= min_value:
                            cands.setdefault(na[0], []).append(src)
        return cands

    def dates(self, page, box):
        cell = upscale(self.crop(page, box))
        texts = [' '.join(t for t, _ in self.primary.read_crop(cell)),
                 self.tess.read(cell, psm=7, whitelist=DATE_CHARS)]
        out = []
        for t in texts:
            out.append(['/'.join(x) for x in DATE_RE.findall(fix_digits(t).replace(' ', ''))])
        return out

    def description_tesseract(self, page, box):
        return self.tess.read(upscale(self.crop(page, box)), psm=6)

    def txn_id(self, page, box):
        cell = upscale(self.crop(page, box))
        return (' '.join(t for t, _ in self.primary.read_crop(cell)),
                self.tess.read(cell, psm=6, whitelist=TXN_CHARS))

    def stt(self, page, box):
        cell = upscale(self.crop(page, box))
        return re.sub(r'\D', '', self.tess.read(cell, psm=7, whitelist='0123456789'))

    def text(self, page, box):
        cell = upscale(self.crop(page, box))
        return ' '.join(t for t, _ in self.primary.read_crop(cell))
