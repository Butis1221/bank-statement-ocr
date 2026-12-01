"""Masked layout of a statement that was read badly, to fix the reader without looking at the statement.

Every digit becomes 9 and every word becomes x's, except the words of column titles and of the opening /
totals / closing labels (those are the bank's form, not the customer's data). What is left is where each
piece of text sits on the page, the table's ruling lines and what the readers made of it: enough to
reproduce a layout problem, nothing of the account, the people or the amounts.
"""
import gzip
import json
import re

from parsers.banks.generic import COLUMN_PHRASES, plain

FILE = 'layout.json.gz'
MAX_PAGES = 8
# Only whole phrases of the form are kept, never single words out of context: without accents many of
# them are also given names ("Dung", "Tiến", "Ngân", "Trang"...). "Thu" / "Chi" / "Nợ" / "Có" alone are masked.
PHRASES = sorted({tuple(ph.split()) for _, phrases in COLUMN_PHRASES for ph in phrases
                  if ph not in ('THU', 'CHI', 'NO', 'CO', 'DR', 'CR')}
                 | {tuple(ph.split()) for ph in (
                     'SO DU DAU KY', 'SO DU CUOI KY', 'OPENING BALANCE', 'CLOSING BALANCE', 'ENDING BALANCE',
                     'CONG PHAT SINH', 'TONG PHAT SINH', 'TONG CONG', 'TOTAL AMOUNT', 'TOTAL', 'TU NGAY', 'DEN NGAY',
                     'FROM DATE', 'TO DATE', 'SO TAI KHOAN', 'ACCOUNT NO', 'LOAI TIEN', 'CURRENCY', 'SAO KE',
                     'ACCOUNT STATEMENT', 'PAGE')}, key=len, reverse=True)
WORD = re.compile(r'[^\W\d_]+')


def mask(text):
    """Digits -> 9, letters -> x, except the words of a title / label phrase found whole in the text."""
    text = text or ''
    runs = list(WORD.finditer(text))
    words = [plain(m.group(0)) for m in runs]
    keep = [False] * len(runs)
    for ph in PHRASES:
        n = len(ph)
        for i in range(len(words) - n + 1):
            if tuple(words[i:i + n]) == ph:
                keep[i:i + n] = [True] * n
    out, last = [], 0
    for m, k in zip(runs, keep):
        out.append(text[last:m.start()])
        out.append(m.group(0) if k else 'x' * len(m.group(0)))
        last = m.end()
    out.append(text[last:])
    return re.sub(r'\d', '9', ''.join(out))


def masked_layout(diag):
    """diag: what Pipeline keeps while it runs (pages, boxes, which reader was used, how well it did)."""
    pages = sorted(diag.get('page_boxes', {}))
    keep = pages if len(pages) <= MAX_PAGES else pages[:MAX_PAGES - 2] + pages[-2:]
    # version 2: column titles are kept as read (they are the bank's form: "Nợ", "Có", "Dr" were lost to the
    # mask and a layout could not be replayed), and each box carries the slope OCR measured on its line
    out = {'version': 2, 'n_pages': len(pages), 'dpi': diag.get('dpi'), 'adapter': diag.get('adapter'),
           'reader': diag.get('reader'), 'scores': diag.get('scores'), 'error': diag.get('error'), 'quality': diag.get('quality'),
           'columns': [{'key': c.get('key'), 'title': re.sub(r'\d', '9', c.get('title') or '') if c.get('key') else mask(c.get('title')),
                        'x0': round(c['x0']), 'x1': round(c['x1'])} for c in diag.get('cols') or []],
           'pages': []}
    for p in keep:
        info = (diag.get('info') or {}).get(p, {})
        out['pages'].append({
            'page': p, 'kind': info.get('kind'), 'width': info.get('width'), 'height': info.get('height'),
            'rules': info.get('rules', []),
            'boxes': [[round(b['x0']), round(b['y0']), round(b['x1']), round(b['y1']), mask(b['text'])]
                      + ([round(b['tilt'], 4)] if b.get('tilt') is not None else [])
                      for b in diag['page_boxes'][p]],
        })
    return out


def write(job_dir, diag):
    (job_dir / FILE).write_bytes(gzip.compress(json.dumps(masked_layout(diag), ensure_ascii=False).encode(), 6))
