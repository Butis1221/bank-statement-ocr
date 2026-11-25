"""Document analyzer: decide per page whether a text layer exists, and read it.

Text pages are read with pdfplumber (exact characters, no OCR needed); scanned
pages go through OCR. Both produce the same "box" format, so the table parser
does not care where the boxes came from.
"""
import re

import pdfplumber

from engines.base import make_box

MIN_WORDS_WITH_DIGITS = 30


def analyze(path, password=None):
    """Return a list of {'index', 'kind': 'text'|'scan', 'words'} per page."""
    pages = []
    with pdfplumber.open(str(path), password=password or '') as pdf:
        for i, page in enumerate(pdf.pages):
            # keep_blank_chars: a phrase ("Long ga phe thai ...") stays one box, like an OCR text line;
            # different columns are still separated by their larger gaps
            words = page.extract_words(keep_blank_chars=True, x_tolerance=3, y_tolerance=3)
            # keep only what is used: pdfplumber's word dicts and cached layout are large, and a long
            # statement would otherwise hold every page in memory (matters on small servers)
            words = [{'text': w['text'].strip(), 'x0': w['x0'], 'x1': w['x1'], 'top': w['top'], 'bottom': w['bottom']}
                     for w in words if w['text'].strip()]
            digit_words = sum(1 for w in words if re.search(r'\d', w['text']))
            kind = 'text' if digit_words >= MIN_WORDS_WITH_DIGITS else 'scan'
            pages.append({'index': i, 'kind': kind, 'words': words if kind == 'text' else [],
                          'width': float(page.width), 'height': float(page.height)})
            page.close()                                  # drop this page's cached objects
    return pages


def text_page_boxes(words, dpi=300):
    """pdfplumber words (PDF points) -> boxes in pixel coordinates at `dpi`."""
    k = dpi / 72.0
    return [make_box(w['x0'] * k, w['top'] * k, w['x1'] * k, w['bottom'] * k, w['text'], 1.0) for w in words]
