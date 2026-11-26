"""Text-layer PDFs whose table has ruling lines (e.g. BIDV): read cells directly.

pdfplumber finds the grid from the ruling lines; we rebuild each cell's text from
its characters. The hard part is line wrapping inside narrow cells: the PDF does
not keep the space at a line break, so we simulate how the renderer wrapped:
  - line ends with "-"                         -> wrapped at the hyphen, join without space
  - line is one unbroken token touching the
    right edge of the cell                      -> token too long, cut mid-word, join without space
  - otherwise                                   -> wrapped at a space, join with one space
"""
import pdfplumber

from parsers.pdf_parser import rotated, straighten

_straight = {}


def straight_chars(page):
    """page.chars without watermarks, tilted runs put back on their line (computed once per page)."""
    key = id(page)
    if key not in _straight:
        _straight.clear()
        _straight[key] = straighten([c for c in page.chars if not rotated(c)])
    return _straight[key]


def cell_text(page, bbox):
    x0, top, x1, bottom = bbox
    chars = [c for c in straight_chars(page)              # no watermark; tilted text back on its line
             if x0 <= (c['x0'] + c['x1']) / 2 <= x1 and top <= (c['top'] + c['bottom']) / 2 <= bottom]
    if not chars:
        return ''
    lines = []
    for c in sorted(chars, key=lambda c: (round(c['top']), c['x0'])):
        if lines and abs(lines[-1][0]['top'] - c['top']) < 2:
            lines[-1].append(c)
        else:
            lines.append([c])
    texts, rights = [], []
    for ln in lines:
        ln.sort(key=lambda c: c['x0'])
        # a justified line may be drawn with wide letter spacing: then only a blank character or a gap
        # clearly wider than the usual one is a space (otherwise every letter would get one)
        gaps = sorted(b['x0'] - a['x1'] for a, b in zip(ln, ln[1:]) if a['text'].strip() and b['text'].strip())
        usual = gaps[len(gaps) // 2] if gaps else 0
        s = ''
        for k, c in enumerate(ln):
            limit = max(0.25 * c['size'], 1.8 * usual + 0.5) if usual > 0.25 * c['size'] else 0.25 * c['size']
            if k and c['x0'] - ln[k - 1]['x1'] > limit and not s.endswith(' ') and c['text'] != ' ':
                s += ' '
            s += c['text']
        texts.append(s.strip())
        visible = [c['x1'] for c in ln if c['text'].strip()]
        rights.append(max(visible) if visible else x0)
    avg = sum(c['x1'] - c['x0'] for c in chars) / len(chars)
    out = texts[0]
    for i in range(1, len(texts)):
        prev = texts[i - 1]
        near_edge = (x1 - rights[i - 1]) < 1.6 * avg + 2
        if prev.endswith('-') or (' ' not in prev and near_edge):
            out += texts[i]
        else:
            out += ' ' + texts[i]
    return out.strip()


def read_tables(path, password=None):
    """Yield (page_no, row_cells_text, row_cell_bboxes) for every table row of every page."""
    with pdfplumber.open(str(path), password=password or '') as pdf:
        for pi, page in enumerate(pdf.pages, 1):
            for table in page.find_tables():
                for row in table.rows:
                    bboxes = list(row.cells)
                    texts = [cell_text(page, b) if b else '' for b in bboxes]
                    yield pi, texts, bboxes


def page_text(path, page_index=0, password=None):
    with pdfplumber.open(str(path), password=password or '') as pdf:
        return pdf.pages[page_index].extract_text() or ''


def value_right_of(path, label, stop_label=None, page_index=0, password=None, height=22):
    """Text to the right of a header label (stops at another label on the same line)."""
    with pdfplumber.open(str(path), password=password or '') as pdf:
        page = pdf.pages[page_index]
        hits = page.search(label)
        if not hits:
            return None
        h = hits[0]
        right = page.width - 10
        if stop_label:
            stops = [s for s in page.search(stop_label) if abs(s['top'] - h['top']) < 6 and s['x0'] > h['x1']]
            if stops:
                right = stops[0]['x0'] - 2
        box = (h['x1'] + 2, h['top'] - 2, right, h['top'] + height)
        txt = page.crop(box).extract_text() or ''
        return ' '.join(txt.split()) or None
