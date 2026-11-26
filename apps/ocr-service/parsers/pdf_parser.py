"""Document analyzer: decide per page whether a text layer exists, and read it.

Text pages are read with pdfplumber (exact characters, no OCR needed); scanned
pages go through OCR. Both produce the same "box" format, so the table parser
does not care where the boxes came from.
"""
import re
import statistics

import pdfplumber

from engines.base import make_box

MIN_WORDS_WITH_DIGITS = 30
IMAGE_PAGE_SHARE = 0.4      # images covering this much of the page: the page is a picture (a scan)


def join_spaced(words):
    """Justified lines are often drawn with wide letter spacing: pdfplumber then returns every letter as a
    "word" ("T H A N H   T O A N"). Put the letters back together. The blank "words" (the real spaces) and
    gaps clearly wider than the usual letter gap end a word; different cells stay apart."""
    lines = []
    for w in sorted(words, key=lambda w: (w['top'], w['x0'])):
        if lines and abs(lines[-1][0]['top'] - w['top']) <= 3:
            lines[-1].append(w)
        else:
            lines.append([w])
    out = []
    for line in lines:
        line.sort(key=lambda w: w['x0'])
        i = 0
        while i < len(line):
            w = line[i]
            h = w['bottom'] - w['top']
            j = i
            # a run of single letters / blanks, each close to the previous one (inside one cell)
            while j + 1 < len(line) and len(line[j]['text'].strip()) <= 1 and len(line[j + 1]['text'].strip()) <= 1 \
                    and line[j + 1]['x0'] - line[j]['x1'] <= 1.5 * h:
                j += 1
            run = line[i:j + 1]
            letters = [x for x in run if x['text'].strip()]
            if len(letters) < 3:
                out.append(w)
                i += 1
                continue
            gaps = [b['x0'] - a['x1'] for a, b in zip(run, run[1:]) if a['text'].strip() and b['text'].strip()]
            wide = 1.8 * statistics.median(gaps) + 0.5 if gaps else 1e9
            cur = None
            for k, x in enumerate(run):
                if not x['text'].strip():
                    cur = None                                   # a real space
                    continue
                if cur is not None and x['x0'] - run[k - 1]['x1'] <= wide:
                    cur['text'] += x['text'].strip()
                    cur['x1'], cur['bottom'] = x['x1'], max(cur['bottom'], x['bottom'])
                else:
                    cur = dict(x, text=x['text'].strip())
                    out.append(cur)
            i = j + 1
    return out


def analyze(path, password=None):
    """Return a list of {'index', 'kind': 'text'|'scan', 'words'} per page."""
    pages = []
    with pdfplumber.open(str(path), password=password or '') as pdf:
        for i, page in enumerate(pdf.pages):
            # keep_blank_chars: a phrase ("Long ga phe thai ...") stays one box, like an OCR text line;
            # different columns are still separated by their larger gaps
            words = page.extract_words(keep_blank_chars=True, x_tolerance=3, y_tolerance=3)
            # watermarks and other rotated text are not part of the table
            words = [w for w in words if w.get('upright', True)]
            # keep only what is used: pdfplumber's word dicts and cached layout are large, and a long
            # statement would otherwise hold every page in memory (matters on small servers)
            words = [{'text': w['text'], 'x0': w['x0'], 'x1': w['x1'], 'top': w['top'], 'bottom': w['bottom']} for w in words]
            words = [{**w, 'text': w['text'].strip()} for w in join_spaced(words) if w['text'].strip()]
            digit_words = sum(1 for w in words if re.search(r'\d', w['text']))
            area = float(page.width) * float(page.height) or 1.0
            pictures = sum(max(0.0, im['x1'] - im['x0']) * max(0.0, im['bottom'] - im['top']) for im in page.images)
            # A scan is a picture of the page. A page with a text layer and no such picture is a text page
            # even when it holds little (a cover page, the last page with only totals and signatures):
            # counting numbers alone sent those pages, and the whole statement with them, to OCR.
            if digit_words >= MIN_WORDS_WITH_DIGITS:
                kind = 'text'
            elif pictures >= IMAGE_PAGE_SHARE * area:
                kind = 'scan'
            else:
                kind = 'text'
            rules = []
            if kind == 'text':                            # the table grid, for diagnostics (no content)
                for o in (page.lines + page.rects)[:3000]:
                    rules.append([round(o['x0'], 1), round(o['top'], 1), round(o['x1'], 1), round(o['bottom'], 1)])
            pages.append({'index': i, 'kind': kind, 'words': words if kind == 'text' else [],
                          'width': float(page.width), 'height': float(page.height), 'rules': rules})
            page.close()                                  # drop this page's cached objects
    return pages


def text_page_boxes(words, dpi=300):
    """pdfplumber words (PDF points) -> boxes in pixel coordinates at `dpi`."""
    k = dpi / 72.0
    return [make_box(w['x0'] * k, w['top'] * k, w['x1'] * k, w['bottom'] * k, w['text'], 1.0) for w in words]
