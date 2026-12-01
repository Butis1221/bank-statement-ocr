"""Any bank: read the transactions table by its column titles, on scans and on text-layer PDFs.

Nothing here is specific to one bank:
  1. words -> lines (a line is followed word by word, so a slightly tilted scan still reads line by line)
  2. the header: lines of column titles ("Ngày giao dịch", "Ghi nợ / Debit", "Số dư", "Diễn giải", ...) in
     Vietnamese or English, on one or several lines, in any order. A title over two columns ("Phát sinh"
     over "Nợ | Có") is a group title and only adds context to the columns under it.
  3. column edges: inside the gap between two titles, the place where the data rows leave the widest
     empty vertical strip (works with and without ruling lines, for left-, right- or centre-aligned cells)
  4. a transaction starts at a line with a date in a date column; the lines right under it (until the
     next date) continue its description. Lines labelled "Số dư đầu kỳ", "Cộng phát sinh", "Số dư cuối kỳ"
     (or the English words) give the printed opening balance, totals and closing balance.
Pages without a header of their own reuse the previous page's columns, with the edges measured again.
The input is the common "box" format, so scans, text pages and mixed files go through the same code.
"""
import bisect
import math
import re
import statistics
import unicodedata

import numpy as np

from models import money_text

from parsers.banks.generic import (CLOSING_RE, COLUMN_PHRASES, OPENING_RE, SHORT, TOTAL_CREDIT_RE, TOTAL_DEBIT_RE,
                                   TOTALS_RE, bank_name, column_key, column_match, flat, header_info, near, parse_amount,
                                   parse_date, resolve_keys, table_ok, title_plain)

AMOUNT_KEYS = ('debit', 'credit', 'balance', 'amount')
TIME_RE = re.compile(r'(?<![\d:])([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?(?![\d:])')
GROUPED = re.compile(r'\d[.,]\d{3}(?!\d)')
DIGIT_FIX = str.maketrans({'O': '0', 'o': '0', 'Q': '0', 'D': '0', 'I': '1', 'l': '1', '|': '1', 'i': '1',
                           'S': '5', 's': '5', 'B': '8', 'Z': '2', 'z': '2'})
SIGN_SUFFIX = re.compile(r'(?<![A-Za-z])\(?(DR|CR|D|C)\)?\.?$', re.I)
PAIRS = {'debit': {'CO', 'THU', 'CR'}, 'credit': {'NO', 'CHI', 'DR'}}
SPLIT_PHRASES = sorted(((key, ph) for key, phs in COLUMN_PHRASES for ph in phs if ph not in SHORT
                        and len(ph.replace(' ', '')) >= 4), key=lambda kp: -len(kp[1].replace(' ', '')))


class NoTable(ValueError):
    pass


# ---------------------------------------------------------------------- words and lines
def _level(boxes):
    """A photographed page: the rows slope a little (the page was rotated by its rules, or not at all), and a
    word at the right edge sits at the height of the next row's left edge. The slope is the one OCR measured
    on the long lines of text themselves (`tilt`: no stamp, shadow or ruling disturbs it), taken from the
    lines nearest in height, because a page seen at an angle or a curled sheet does not slope evenly.
    Every box is shifted to where it would be on a level page; `skew` is kept to find the place on the
    page image again."""
    wide = sorted((b['yc'], b['tilt']) for b in boxes
                  if b.get('tilt') is not None and b['x1'] - b['x0'] > 8 * (b['y1'] - b['y0']) and len(b['text'].strip()) >= 8)
    if len(wide) < 5:
        return boxes
    ys = np.array([y for y, _ in wide])
    tilts = np.array([t for _, t in wide])
    lo, hi = math.tan(math.radians(0.15)), math.tan(math.radians(4))
    if not lo <= abs(float(np.median(tilts))) <= hi:
        return boxes
    cx = sum((b['x0'] + b['x1']) / 2 for b in boxes) / len(boxes)
    k = min(7, len(wide))
    out = []
    for b in boxes:
        a = float(np.median(tilts[np.argsort(np.abs(ys - b['yc']))[:k]]))     # the long lines nearest in height
        lift = a * ((b['x0'] + b['x1']) / 2 - cx)
        # the box around a sloping line is taller than the line by its width times the slope
        grow = min(abs(a) * (b['x1'] - b['x0']) / 2, 0.4 * (b['y1'] - b['y0']))
        out.append({**b, 'y0': b['y0'] - lift + grow, 'y1': b['y1'] - lift - grow, 'yc': b['yc'] - lift, 'skew': (a, cx)})
    return out


def _tokens(boxes):
    """Boxes (OCR lines or text-layer phrases) -> words, placed in proportion to their characters."""
    out = []
    for b in boxes:
        text = b['text']
        if not text.strip():
            continue
        w = (b['x1'] - b['x0']) / max(len(text), 1)
        for m in re.finditer(r'\S+', text):
            t = m.group(0).strip('|[]{}!')
            if not t:
                continue
            x0 = b['x0'] + w * m.start()
            out.append({'text': t, 'x0': x0, 'x1': b['x0'] + w * m.end(), 'y0': b['y0'], 'y1': b['y1'],
                        'yc': b['yc'], 'score': b.get('score', 1.0), 'box': id(b), 'skew': b.get('skew')})
    return out


def _lines(tokens):
    """Words -> lines, left to right: each word joins the line whose last word is nearest in height."""
    h = statistics.median(t['y1'] - t['y0'] for t in tokens)
    tol = 0.45 * h
    lines = []
    for t in sorted(tokens, key=lambda t: t['x0']):
        best, bd = None, tol
        for ln in lines:
            d = abs(t['yc'] - ln[-1]['yc'])
            if d < bd:
                best, bd = ln, d
        if best is None:
            lines.append([t])
        else:
            best.append(t)
    out = [{'toks': ln, 'yc': statistics.median(t['yc'] for t in ln), 'y0': min(t['y0'] for t in ln),
            'y1': max(t['y1'] for t in ln)} for ln in lines]
    out.sort(key=lambda ln: ln['yc'])
    return out, h


def _text(toks):
    out = ''
    for t in sorted(toks, key=lambda t: t['x0']):
        out += ('' if not out or t.get('glued') else ' ') + t['text']   # a word cut at a column edge stays one word
    return out


def _has_values(ln):
    return any(GROUPED.search(t['text']) or parse_date(t['text']) for t in ln['toks'])


# ---------------------------------------------------------------------- the header
def _chars(tok):
    """[(letter, index in tok['text'])]: the title's letters as title_plain() sees them, glued."""
    out = []
    for i, ch in enumerate(tok['text']):
        for c in unicodedata.normalize('NFD', ch.replace('đ', 'd').replace('Đ', 'D')).encode('ascii', 'ignore').decode().upper():
            if c.isalnum():
                out.append((c, i))
    word = ''.join(c for c, _ in out)
    fixed = title_plain(word).replace(' ', '')
    return [(f, i) for f, (_, i) in zip(fixed, out)] if len(fixed) == len(out) else out


def _split_titles(cell):
    """One box may hold the titles of two columns, even glued by OCR ("Ngaygiaodich/TransactionDateD6itac"):
    cut it where a title of another column starts. Titles of one column ("Ghi nợ / Debit") stay together."""
    toks = cell['toks']
    chars = [(c, k, i) for k, t in enumerate(toks) for c, i in _chars(t)]
    q = ''.join(c for c, _, _ in chars)
    taken = [False] * len(q)
    hits = []
    for key, ph in SPLIT_PHRASES:                 # longest titles first, no overlaps
        pq = ph.replace(' ', '')
        start = q.find(pq)
        while start >= 0:
            if not any(taken[start:start + len(pq)]):
                hits.append((start, key, None))
                for j in range(start, start + len(pq)):
                    taken[j] = True
            start = q.find(pq, start + 1)
    for k, t in enumerate(toks):                  # short titles ("Nợ", "Có") only as whole words
        w = title_plain(t['text'])
        for key, phs in COLUMN_PHRASES:
            if w in phs and w in SHORT:
                pos = next((j for j, (_, kk, _) in enumerate(chars) if kk == k), None)
                if pos is not None and not taken[pos]:
                    hits.append((pos, key, w))
                break
    hits.sort()
    cuts, prev = [], None
    for pos, key, short in hits:
        if short and pos > 0 and short not in PAIRS.get(prev, ()):
            continue                              # "chi" in "Nội dung chi tiết", "No." after "STT"
        key = 'booking' if key == 'date' else key
        if prev and key != prev and 'amount' not in (key, prev) and pos > 0:
            cuts.append((chars[pos][1], chars[pos][2]))
        prev = key
    if not cuts:
        return [cell]
    pieces, cur = [], []
    cuts = sorted(set(cuts))
    for k, t in enumerate(toks):
        text, x0 = t['text'], t['x0']
        w = (t['x1'] - t['x0']) / max(len(text), 1)
        done = 0
        for ck, ci in cuts:
            if ck != k:
                continue
            if ci > done:
                cur.append({**t, 'text': text[done:ci], 'x0': x0 + w * done, 'x1': x0 + w * ci})
            if cur:
                pieces.append(cur)
            cur, done = [], ci
        cur.append({**t, 'text': text[done:], 'x0': x0 + w * done, 'x1': t['x1']})
    if cur:
        pieces.append(cur)
    return [{'toks': ts, 'x0': ts[0]['x0'], 'x1': ts[-1]['x1']} for ts in pieces if ''.join(x['text'] for x in ts).strip('/|-: ')]


def _title_cells(ln, h):
    cells = []
    for t in ln['toks']:
        if cells and (t['box'] == cells[-1]['box'] or t['x0'] - cells[-1]['x1'] < 0.3 * h):
            cells[-1]['toks'].append(t)
            cells[-1]['x1'] = t['x1']
            cells[-1]['box'] = t['box']
        else:
            cells.append({'toks': [t], 'x0': t['x0'], 'x1': t['x1'], 'box': t['box']})
    return [c for cell in cells for c in _split_titles(cell)]


def _overlap(a, b):
    o = min(a['x1'], b['x1']) - max(a['x0'], b['x0'])
    return o > 0.3 * max(1.0, min(a['x1'] - a['x0'], b['x1'] - b['x0']))


def _header_columns(lines, h):
    rows = [_title_cells(ln, h) for ln in lines]
    cells = []
    for r, row in enumerate(rows):
        for c in row:
            c['row'] = r
            cells.append(c)
    for c in cells:                                  # a title over 2+ titles of another line groups them
        c['children'] = []
        for r, row in enumerate(rows):
            under = [d for d in row if _overlap(c, d)]
            if r != c['row'] and len(under) >= 2:
                c['children'] += under
    for c in cells:
        # a short centred title above the gap between two titles that have nothing else above them
        # ("Số tiền" over "Rút ra | Gửi vào") groups them too
        if c['children'] or any(_overlap(c, d) for r, row in enumerate(rows) if r != c['row'] for d in row):
            continue
        best = None
        for r, row in enumerate(rows):
            if r <= c['row']:
                continue
            xc = (c['x0'] + c['x1']) / 2
            left = [d for d in row if (d['x0'] + d['x1']) / 2 < xc]
            right = [d for d in row if (d['x0'] + d['x1']) / 2 > xc]
            if not left or not right:
                continue
            L, R = max(left, key=lambda d: d['x1']), min(right, key=lambda d: d['x0'])
            gap = max(c['x0'] - L['x1'], R['x0'] - c['x1'])
            alone = not any(_overlap(e, d) for d in (L, R) for e in rows[c['row']])
            if alone and gap < 1.5 * (c['x1'] - c['x0']) + 2 * h and (best is None or gap < best[0]):
                best = (gap, [L, R])
        if best:
            c['children'] = best[1]
    for c in cells:
        c['group'] = bool(c['children'])
    parent = list(range(len(cells)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i, a in enumerate(cells):
        for j in range(i + 1, len(cells)):
            b = cells[j]
            if not a['group'] and not b['group'] and a['row'] != b['row'] and _overlap(a, b):
                parent[find(i)] = find(j)
    groups = {}
    for i, c in enumerate(cells):
        if not c['group']:
            groups.setdefault(find(i), []).append(c)
    cols = []
    for members in groups.values():
        members.sort(key=lambda c: (c['row'], c['x0']))
        col = {'x0': min(c['x0'] for c in members), 'x1': max(c['x1'] for c in members),
               'title': ' '.join(_text(c['toks']) for c in members)}
        ctx = [c for c in cells if c['group'] and any(m is d for m in members for d in c['children'])]
        col['context'] = ' '.join(_text(c['toks']) for c in ctx)
        cols.append(col)
    cols.sort(key=lambda c: c['x0'])
    titles = [c['title'] if column_key(c['title'])[0] or not c['context'] else f"{c['context']} {c['title']}"
              for c in cols]
    for c, k in zip(cols, resolve_keys(titles)):
        c['key'] = k
    return cols


def _find_header(lines, h):
    """(columns, y of the header's bottom) of the first block of title lines that makes a table."""
    cand = [i for i, ln in enumerate(lines)
            if not _has_values(ln) and any(column_key(_text(c['toks']))[0] for c in _title_cells(ln, h))]
    bands, cur = [], []
    for i in cand:
        if cur and (i != cur[-1] + 1 or lines[i]['y0'] - lines[cur[-1]]['y1'] > 1.2 * h):
            bands.append(cur)
            cur = []
        cur.append(i)
    if cur:
        bands.append(cur)
    for band in bands:
        best = None
        for k in range(1, min(4, len(band)) + 1):
            cols = _header_columns([lines[i] for i in band[-k:]], h)
            if table_ok([c['key'] for c in cols]):
                best = cols
        if best:
            return best, lines[band[-1]]['y1']
    return None


# ---------------------------------------------------------------------- column edges
def _bounds(cols, lines, h):
    """x of the edge between each pair of neighbouring columns."""
    rows = [ln for ln in lines if _has_values(ln)]
    lo = min(c['x0'] for c in cols) - 20 * h
    hi = max(c['x1'] for c in cols) + 20 * h
    step = max(1.0, h / 12)
    n = int((hi - lo) / step) + 2
    cov = np.zeros(n)
    for ln in rows:
        for t in ln['toks']:
            a, b = int((t['x0'] - lo) / step), int((t['x1'] - lo) / step) + 1
            cov[max(a, 0):max(min(b, n), 0)] += 1
    bounds = []
    for a, b in zip(cols, cols[1:]):
        # between the titles' centres: a title can be wider than its column (long bilingual titles)
        left, right = (a['x0'] + a['x1']) / 2, (b['x0'] + b['x1']) / 2
        i0, i1 = int((left - lo) / step), int((right - lo) / step)
        if i1 - i0 < 2:
            bounds.append((left + right) / 2)
            continue
        seg = cov[i0:i1]
        m = seg.min()
        best, k = None, 0
        while k < len(seg):                           # widest run of the emptiest strip
            if seg[k] != m:
                k += 1
                continue
            j = k
            while j < len(seg) and seg[j] == m:
                j += 1
            x = lo + (i0 + (k + j) / 2) * step
            key = (j - k, -abs(x - (left + right) / 2))
            if best is None or key > best[0]:
                best = (key, x)
            k = j
        bounds.append(best[1])
    return _money_edges(bounds, cols, rows, h)


UNGLUE_DATE = re.compile(r'(\d{1,2}[/.-]\d{1,2}[/.-]\d{4})(?=\d)')
UNGLUE_AMOUNT = re.compile(r'(\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{1,2})?)(?=[^\W\d_])')
LEAD_DATE = re.compile(r'^\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}(?:\s*\d{1,2}:\d{2}(?::\d{2})?)?')


def _text_after_dates(rows, cols, key_col, h):
    """A date column whose text runs straight into the next column ("10/01/2026 Phi DV SMS Banking", no gap
    to cut at): on every line, words after the date belong to the next column. Lines without a date (the
    description going on) use the date's end of the lines around them: on a photo it drifts down the page."""
    date_js = [key_col[k] for k in ('booking', 'value') if k in key_col and key_col[k] + 1 < len(cols)
               and cols[key_col[k] + 1]['key'] not in ('booking', 'value')]
    letter = re.compile(r'[^\W\d_]')
    for j in date_js:
        clean, rough = [], []                          # (y, x where the date ends): a date alone / glued to text
        for r in rows:
            for t in r['cells'].get(j, []):
                m = LEAD_DATE.match(t['text'])
                if not m:
                    continue
                if m.end() == len(t['text']):
                    clean.append((r['ln']['yc'], t['x1']))
                else:
                    w = (t['x1'] - t['x0']) / max(len(t['text']), 1)
                    rough.append((r['ln']['yc'], t['x0'] + w * m.end()))
        pts = clean if len(clean) >= 3 else clean + rough    # a glued date's end is only an estimate
        if len(pts) < 3:
            continue
        ys, xs = zip(*sorted(pts))
        for r in rows:
            toks = r['cells'].get(j)
            if not toks:
                continue
            end = float(np.interp(r['ln']['yc'], ys, xs))
            new = []
            for t in toks:                                 # "27/05/2026TO": the date, then the text
                m = LEAD_DATE.match(t['text'])
                rest = t['text'][m.end():].strip() if m else ''
                if m and letter.search(rest):
                    cut = min(max(end, t['x0'] + 1), t['x1'] - 1)
                    new += [{**t, 'text': t['text'][:m.end()], 'x1': cut, 'xc': (t['x0'] + cut) / 2},
                            {**t, 'text': rest, 'x0': cut, 'xc': (cut + t['x1']) / 2}]
                else:
                    new.append(t)
            # everything after the date except a time; also digits alone ("7604671": the description going on)
            move = [t for t in new if t['x0'] >= end - 0.5 * h
                    and not LEAD_DATE.match(t['text']) and not TIME_RE.search(t['text'])]
            for t in move:                                 # an OCR box that overlaps the date read its last digit again
                w = (t['x1'] - t['x0']) / max(len(t['text']), 1)
                n = round((end - t['x0']) / w)
                if t['x0'] < end - 0.6 * w and 1 <= n < len(t['text']) and t['text'][:n].isdigit() and t['text'][n].isalpha():
                    t['text'], t['x0'] = t['text'][n:], t['x0'] + n * w
            keep = [t for t in new if not any(t is x for x in move)]
            if keep:
                r['cells'][j] = keep
            else:
                del r['cells'][j]
            if move:
                r['cells'][j + 1] = sorted(move + r['cells'].get(j + 1, []), key=lambda t: t['x0'])


def _amounts_before_text(rows, cols, key_col):
    """OCR glues a right-aligned amount to the value of the next column: "9,051,990API000785578", or with a
    number after it "9,029,990000785578". When the glued word lies in the amount's own column it would be a
    malformed amount: cut it after the amount and give the rest to the next column. A number is only cut
    when the word reaches past where the column's clean amounts end (a comma OCR dropped, "9,029990", stays
    whole and is caught by the balance check instead)."""
    money = ('debit', 'credit', 'balance', 'amount')
    for k in money:
        j = key_col.get(k)
        if j is None or j + 1 >= len(cols) or cols[j + 1]['key'] in money:
            continue
        clean = sorted(t['x1'] for r in rows for t in r['cells'].get(j, [])
                       if (m := LEAD_AMOUNT.match(t['text'])) and m.end() == len(t['text']))
        edge = clean[len(clean) // 2] if len(clean) >= 2 else None       # where amounts end in this column
        for r in rows:
            toks = r['cells'].get(j)
            if not toks:
                continue
            keep, moved = [], []
            for t in toks:
                m = LEAD_AMOUNT.match(t['text'])
                rest = t['text'][m.end():] if m else ''
                if not m or len(rest) < 3 or not re.fullmatch(r'[\w./\-;:]+', rest):
                    keep.append(t)
                    continue
                w = (t['x1'] - t['x0']) / len(t['text'])
                cut = t['x0'] + w * m.end()
                if rest.isdigit() and not (len(rest) >= 5 and (edge is None or t['x1'] > edge + 2.5 * w)):
                    keep.append(t)                         # may be an amount with a comma lost
                    continue
                keep.append({**t, 'text': t['text'][:m.end()], 'x1': cut, 'xc': (t['x0'] + cut) / 2})
                moved.append({**t, 'text': rest, 'x0': cut, 'xc': (cut + t['x1']) / 2})
            if moved:
                r['cells'][j] = keep
                r['cells'][j + 1] = sorted(moved + r['cells'].get(j + 1, []), key=lambda t: t['x0'])


LEAD_AMOUNT = re.compile(r'^[-(]?\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{1,2})?')


def _money_edges(bounds, cols, rows, h):
    """An amount column printed right-aligned, far right of its title ("Số dư" over "    9,051,990"), can get
    its edge cut left of its values: the column then holds nothing and its amounts start the next column's
    cells (OCR even glues them to the next value: "9,051,990API000785578"). Move that edge right, past them."""
    bounds = list(bounds)
    money = ('debit', 'credit', 'balance', 'amount')
    for j, a in enumerate(cols[:-1]):
        if a['key'] not in money or cols[j + 1]['key'] in money:   # amounts in a money column are its own
            continue
        lo = bounds[j - 1] if j > 0 else -1e9
        hi = bounds[j + 1] if j + 1 < len(bounds) else 1e9
        own, spill = 0, []
        for ln in rows:
            for t in ln['toks']:
                xc = (t['x0'] + t['x1']) / 2
                m = LEAD_AMOUNT.match(t['text'].replace(' ', ''))
                if lo <= xc < bounds[j] and m:
                    own += 1
                elif bounds[j] - 0.5 * h <= t['x0'] < hi and m:
                    w = (t['x1'] - t['x0']) / max(len(t['text']), 1)
                    spill.append(t['x0'] + w * len(m.group(0)))
        if len(spill) >= 3 and own < 0.3 * len(spill):
            edge = statistics.median(sorted(spill)[len(spill) // 2:]) + 0.6 * h
            edge = max(edge, max(x for x in spill if x < hi) + 0.2 * h)
            if edge < hi:
                bounds[j] = edge
    return bounds


# ---------------------------------------------------------------------- values
def _unglue(text):
    """"02-07-202613:49:00" (OCR lost the space) -> "02-07-2026 13:49:00"."""
    return re.sub(r'(\d{4})(\d{1,2}:\d{2})', r'\1 \2', text)


def _date(text, ocr):
    text = _unglue(text)
    if ocr and re.search(r'\d', text):
        text = re.sub(r'[\dOoIlQ|]+(?:[/.\-][\dOoIlQ|]+){2}', lambda m: m.group(0).translate(DIGIT_FIX), text)
    d = parse_date(text)
    if d is None and re.fullmatch(r'[\d\s/.\-]+', text):
        d = parse_date(text.replace(' ', ''))       # OCR put a space inside the date ("0 1/07/2026")
    return d


def _amount(text, ocr):
    """'1,234,567' / '-1.234.567' / '(500,000)' / '+1,000' / '1,000,000 CR' -> (value, sign, format ok)."""
    t = re.sub(r'(VND|VNĐ|vnd|đ|₫)', '', text).strip()
    sign = 0
    m = SIGN_SUFFIX.search(t)
    if m and re.search(r'\d', t[:m.start()]):
        sign = -1 if m.group(1).upper().startswith('D') else 1
        t = t[:m.start()]
    t = t.replace(' ', '')
    if t[:1] == '+':
        sign, t = 1, t[1:]
    elif t[:1] in ('-', '−'):
        sign, t = -1, t[1:]
    elif t[:1] == '(' and t[-1:] == ')':
        sign, t = -1, t[1:-1]
    if ocr and sum(ch.isdigit() for ch in t) >= max(1, len(t) // 2):
        t = t.translate(DIGIT_FIX)
    t = t.strip('.,')
    if not re.search(r'\d', t):
        return None, 0, True
    v, ok = parse_amount(t)
    return v, sign, ok


FUZZY_LABELS = [('opening', ['SODUDAUKY', 'OPENINGBALANCE']), ('closing', ['SODUCUOIKY', 'CLOSINGBALANCE', 'ENDINGBALANCE']),
                ('totals', ['CONGPHATSINH', 'TONGPHATSINH'])]


def _label(f):
    """'opening' | 'closing' | 'totals' | None for a line's flat() text."""
    if OPENING_RE.search(f):
        return 'opening'
    if CLOSING_RE.search(f):
        return 'closing'
    if TOTALS_RE.search(f):
        return 'totals'
    if len(f) < 140:
        for kind, labels in FUZZY_LABELS:
            if any(near(lab, f, len(lab) // 5) for lab in labels):
                return kind
    return None


def _summary(ln_plain, amounts, footer, header):
    """Printed opening / totals / closing from a labelled line. True if the line is such a line."""
    if not amounts:
        return False
    kind = _label(ln_plain)
    if kind in ('opening', 'closing') and len(amounts) > 1:
        # two "label: amount" pairs on one line ("Số dư cuối ngày ... 168,905,607   Doanh số có tháng: 438,568,960"):
        # the first amount after the label is its own
        m = (OPENING_RE if kind == 'opening' else CLOSING_RE).search(ln_plain)
        if m:
            at = [(ln_plain.find(flat(txt), m.end()), (v, txt)) for v, txt in amounts]
            after = sorted(a for a in at if a[0] >= 0)
            if after:
                amounts = [after[0][1]]
    if kind == 'opening':
        if header.get('opening_ocr_value') is None:
            header.update(opening_ocr=amounts[-1][1], opening_ocr_value=amounts[-1][0], opening_ocr_fmt_ok=True)
        return True
    if kind == 'closing':
        footer['ending_balance'] = amounts[-1][0]
        return True
    if TOTAL_DEBIT_RE.search(ln_plain) and not TOTAL_CREDIT_RE.search(ln_plain):
        footer['total_debit'] = amounts[-1][0]
        return True
    if TOTAL_CREDIT_RE.search(ln_plain) and not TOTAL_DEBIT_RE.search(ln_plain):
        footer['total_credit'] = amounts[-1][0]
        return True
    return False


# ---------------------------------------------------------------------- the statement
def read_statement(page_boxes, page_kind):
    """{page: boxes} -> {'header', 'footer', 'records', 'columns', 'present', 'bank'} (pixel coordinates).
    Raises NoTable when no page has a transactions header."""
    cols, header, footer, records = None, {}, {}, []
    above, done = [], False
    for pno in sorted(page_boxes):
        if done:
            break
        ocr = page_kind.get(pno) == 'scan'
        toks = _tokens(_level(page_boxes[pno]) if ocr else page_boxes[pno])
        if not toks:
            continue
        lines, h = _lines(toks)
        found = _find_header(lines, h)
        if found:
            if cols is None:
                above += [ln for ln in lines if ln['y1'] < found[1] - 2 * h]
            cols = found[0]
            # below the header: by the line's middle (a tall OCR box of the first row can reach into the header)
            data = [ln for ln in lines if ln['y0'] > found[1] - 0.2 * h or ln['yc'] > found[1] + 0.2 * h]
        elif cols is not None:
            data = lines
        else:
            above += lines
            continue
        done = _read_page(pno, data, cols, h, ocr, header, footer, records)

    if cols is None:
        raise NoTable('Không tìm thấy bảng giao dịch: cần một dòng tiêu đề có cột Ngày, cột Nợ/Có (hoặc Số tiền) '
                      'và cột Số dư hoặc Diễn giải.')
    above_text = '\n'.join(_text(ln['toks']) for ln in above)
    info = header_info(above_text)
    for k, v in info.items():
        header.setdefault(k, v)
    for ln in above:
        t = _text(ln['toks'])
        p = flat(t)
        # "15/11/2026168,905,607", "168,905,607Doanh": a date or a word glued to the amount
        words = [w for t2 in ln['toks'] for w in UNGLUE_AMOUNT.sub(r'\1 ', UNGLUE_DATE.sub(r'\1 ', t2['text'])).split()]
        amounts = [(v, w) for w in words for v, _, ok in [_amount(w, False)] if v is not None and ok and GROUPED.search(w)]
        _summary(p, amounts, footer, header)
    _settle_signs(records, header.get('opening_ocr_value'))
    _settle_ids(records, cols)
    if not records:
        raise NoTable('Tìm thấy tiêu đề bảng nhưng không có dòng giao dịch nào (dòng bắt đầu bằng một ngày).')
    keys = {c['key']: c for c in cols if c['key']}
    present = {'description'}
    if 'booking' in keys or 'value' in keys:
        present.add('booking_date')
    if 'value' in keys and 'booking' in keys:
        present.add('value_date')
    if any(r['time'] for r in records):
        present.add('time')
    if 'seq' in keys:
        present.add('txn_id')
    ocr_titles = any(v == 'scan' for v in page_kind.values())
    title = lambda k, d: keys[k]['title'] if k in keys and not ocr_titles else d
    # a column of 1, 2, 3... whose title OCR misread ("LIS" for "STT") is the row number all the same
    for j, c in enumerate(cols):
        if not c['key'] and 'stt' not in keys and _counts_rows(records, f'c{j}'):
            c['key'] = 'stt'
            keys['stt'] = c
            for i, r in enumerate(records):
                r['stt_printed'] = int(re.sub(r'\D', '', r['extra'].pop(f'c{j}', '') or '0') or 0) or None
    # Excel columns in the statement's own order (titles as printed on text pages), so the output reads like the
    # statement and its Nợ / Có / Số dư columns sit side by side as they do there
    def extra_title(c):
        """A column VERA does not use: its printed title, or a clean name when OCR garbled it."""
        if not ocr_titles:
            return c['title']
        _, _, ph = column_match(c['title'], True)
        return CANON.get(ph, c['title'])
    std = {'stt': ('stt', 'STT'), 'seq': ('txn_id', 'Số GD / chứng từ'), 'desc': ('description', 'Diễn giải'),
           'debit': ('debit', 'Rút / Nợ'), 'credit': ('credit', 'Gửi / Có'), 'balance': ('balance', 'Số dư')}
    columns = []
    for j, c in enumerate(cols):
        k = c['key']
        if k == 'booking' or (k == 'value' and 'booking' not in keys):
            columns.append(('booking_date', title(k, 'Ngày giao dịch')))
            if 'time' in present:
                columns.append(('booking_time', 'Giờ GD'))
        elif k == 'value':
            columns.append(('value_date', title('value', 'Ngày hiệu lực')))
        elif k == 'amount':                         # one signed column: two in the output (the checks need them)
            columns += [('debit', 'Rút / Nợ'), ('credit', 'Gửi / Có')]
        elif k in std:
            columns.append((std[k][0], title(k, std[k][1])))
        elif not k:
            columns.append((f'extra.c{j}', extra_title(c)))
    # a column nothing was read in (a row-number column OCR merged into its neighbour) is left out
    columns = [(f, t) for f, t in columns if not f.startswith('extra.') or any(r['extra'].get(f[6:]) for r in records)]
    have = {f for f, _ in columns}
    columns += [d for d in (('description', 'Diễn giải'), ('debit', 'Rút / Nợ'), ('credit', 'Gửi / Có'), ('balance', 'Số dư'))
                if d[0] not in have]
    return {'header': header, 'footer': footer, 'records': records, 'columns': columns, 'present': present,
            'bank': bank_name(above_text), 'cols': cols}


def _read_page(pno, lines, cols, h, ocr, header, footer, records):
    """Transactions of one page, appended to `records`. True when the table ended (totals line)."""
    bounds = _bounds(cols, lines, h)
    key_col = {c['key']: j for j, c in enumerate(cols) if c['key']}
    date_cols = [key_col[k] for k in ('booking', 'value') if k in key_col]
    amount_cols = {key_col[k] for k in AMOUNT_KEYS if k in key_col}

    def cells_of(ln):
        out = {}
        for t in ln['toks']:
            for piece in _cut_at_bounds(t, bounds):
                out.setdefault(bisect.bisect_right(bounds, (piece['x0'] + piece['x1']) / 2), []).append(piece)
        return out

    def is_anchor(c):
        return any(_date(_text(c[j]), ocr) for j in date_cols if j in c)

    rows = [{'ln': ln, 'cells': cells_of(ln)} for ln in lines]
    _text_after_dates(rows, cols, key_col, h)
    _amounts_before_text(rows, cols, key_col)
    for r in rows:
        r['anchor'] = is_anchor(r['cells'])
    # a value printed a little above or below its row's date line belongs to that row
    merged = []
    for r in rows:
        if merged:
            p = merged[-1]
            close = abs(r['ln']['yc'] - p['ln']['yc']) < 0.8 * h
            if close and p['anchor'] != r['anchor'] and not (set(p['cells']) & set(r['cells'])):
                for j, ts in r['cells'].items():
                    p['cells'][j] = ts
                p['anchor'] = True
                p['ln'] = {**p['ln'], 'y0': min(p['ln']['y0'], r['ln']['y0']), 'y1': max(p['ln']['y1'], r['ln']['y1'])}
                continue
        merged.append(r)

    def amounts_in(c, cols_):
        out = []
        for j in sorted(cols_):
            if j in c:
                v, _, ok = _amount(''.join(t['text'] for t in c[j]), ocr)
                if v is not None and ok:
                    out.append((v, _text(c[j])))
        return out

    movement_of = lambda c: amounts_in(c, {key_col[k] for k in ('debit', 'credit', 'amount') if k in key_col})
    seq, prev, ended, seen_anchor = [], None, False, False
    for r in merged:
        c, ln = r['cells'], r['ln']
        p = flat(_text(ln['toks']))
        kind = None if (r['anchor'] and movement_of(c)) else _label(p)
        if ended:                                    # after the totals: only the closing balance may follow
            if kind in ('closing', 'opening'):
                _summary(p, _loose_amounts(ln, ocr), footer, header)
            continue
        money = amounts_in(c, amount_cols)
        movement = movement_of(c)
        if kind in ('opening', 'closing'):
            _summary(p, _loose_amounts(ln, ocr) or money, footer, header)
            if kind == 'closing' and seen_anchor:
                break
            continue
        if not r['anchor'] and kind == 'totals':
            got = movement or (prev and not prev['anchor'] and
                               amounts_in(prev['cells'], {key_col[k] for k in ('debit', 'credit') if k in key_col}))
            if got:                                  # a description that says "total" has no amounts here
                deb = amounts_in(c, {key_col['debit']}) if 'debit' in key_col else []
                cre = amounts_in(c, {key_col['credit']}) if 'credit' in key_col else []
                if not (deb or cre) and prev is not None:
                    deb = amounts_in(prev['cells'], {key_col['debit']}) if 'debit' in key_col else []
                    cre = amounts_in(prev['cells'], {key_col['credit']}) if 'credit' in key_col else []
                    if seq and seq[-1] is prev:
                        seq.pop()                    # that line held the totals, it is not part of a row
                if deb:
                    footer['total_debit'] = deb[0][0]
                if cre:
                    footer['total_credit'] = cre[0][0]
                ended = True
                continue
        r['money'] = bool(money)
        r['dates'] = {j for j in date_cols if j in c and _date(_text(c[j]), ocr)}
        seq.append(r)
        seen_anchor = seen_anchor or r['anchor']
        prev = r
    fixed = amount_cols | ({key_col['stt']} if 'stt' in key_col else set())
    for rec in _group(seq, fixed, h, pno):
        records.append(rec)
        _finish(rec, cols, bounds, key_col, h, ocr)
    return ended


def _group(seq, fixed, h, pno):
    """Lines of one page -> transactions ({'page', 'main': cells of the row itself, 'rows': its lines}).

    A row is anchored on a line with a date. Cells of one row are not always on one line:
      - a date cell with two lines (date over time) next to cells centred on the row puts the date a little
        above the line that carries the other date and the amounts: a date-only line right next to a line with
        amounts, with nothing in the same date / amount column, is the same row;
      - a description taller than the row's other cells, centred, starts above the anchor: between two anchors
        the lines are split at the widest vertical gap (the row border); when no gap stands out they all
        continue the row above (cells aligned at the top, the usual case)."""
    n = len(seq)
    anchors = [i for i in range(n) if seq[i]['anchor']]
    forced = {}                                       # date-only line -> the line with its amounts
    for i in anchors:
        r = seq[i]
        if r['money']:
            continue
        for k in (i + 1, i - 1, i + 2, i - 2):        # the nearest lines, the one below first
            if not (0 <= k < n) or not (seq[k]['anchor'] and seq[k]['money']) or k in forced:
                continue
            q = seq[k]
            # same row: no date in the same date column, nothing in the same amount / number column
            same_col = set(r['cells']) & set(q['cells']) & fixed
            taken = any(forced.get(m) == k and seq[m]['dates'] & r['dates'] for m in forced)
            if abs(q['ln']['yc'] - r['ln']['yc']) <= 1.6 * h and not (r['dates'] & q['dates']) and not same_col and not taken:
                forced[i] = k
                break
    final = [i for i in anchors if i not in forced]
    if not final:
        return []
    owner = dict(forced)
    gap = lambda a, b: seq[b]['ln']['y0'] - seq[a]['ln']['y1']
    for a, b in zip(final, final[1:]):
        mid = list(range(a + 1, b))
        lo = max([i for i in mid if owner.get(i) == a], default=a)       # up to here: row a for sure
        hi = min([i for i in mid if owner.get(i) == b], default=b)       # from here: row b for sure
        for i in mid:
            if i <= lo:
                owner.setdefault(i, a)
            elif i >= hi:
                owner.setdefault(i, b)
        free = [i for i in mid if lo < i < hi]
        if not free:
            continue
        chain = [lo] + free + [hi]
        gaps = [gap(chain[k], chain[k + 1]) for k in range(len(chain) - 1)]
        cut = len(gaps) - 1                            # default: everything continues row a
        widest = max(range(len(gaps)), key=lambda k: gaps[k])
        if widest != cut and gaps[widest] > 1.3 * max(gaps[cut], 0) + 0.15 * h:
            cut = widest
        for k, i in enumerate(free):
            owner[i] = a if k < cut else b
    for i in range(final[0] - 1, -1, -1):             # right above the first row (a centred description starts there)
        if i in owner:
            continue
        nxt = owner.get(i + 1, final[0] if i + 1 == final[0] else None)
        if gap(i, i + 1) < 0.9 * h and nxt == final[0] and not seq[i]['money'] and not seq[i]['dates']:
            owner[i] = final[0]
        else:
            break
    for i in range(final[-1] + 1, n):                 # below the last row
        owner.setdefault(i, final[-1])
    recs = []
    for a in final:
        mine = sorted([i for i, o in owner.items() if o == a] + [a])
        keep = [a]
        for i in [i for i in mine if i > a]:          # a wide gap ends the row (page footer, notes)
            if i in forced or gap(keep[-1], i) < 0.9 * h:
                keep.append(i)
            else:
                break
        up = [a]
        for i in reversed([i for i in mine if i < a]):
            if i in forced or gap(i, up[-1]) < 0.9 * h:
                up.append(i)
            else:
                break
        rows = [seq[i] for i in sorted(set(keep + up))]
        main = dict(seq[a]['cells'])
        for i, k in forced.items():                   # the date (and row number) of the date-only line
            if k == a:
                for j in seq[i]['dates']:             # the date first: the cell may also hold the time below it
                    main[j] = seq[i]['cells'][j] + [t for t in main.get(j, []) if t not in seq[i]['cells'][j]]
                for j in set(seq[i]['cells']) & fixed:
                    main.setdefault(j, seq[i]['cells'][j])
        recs.append({'page': pno, 'rows': rows, 'main': main})
    return recs


# "1,234,567" / "1.234,56", and a small amount with cents only ("0,00", "12.50") that is not part of a date
NUMBER_IN_TEXT = re.compile(r'[-+(]?\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{1,2})?\)?|(?<![\d.,/])\d{1,3}[.,]\d{2}(?![\d.,/])')


def _cut_at_bounds(t, bounds):
    """OCR may glue the texts of two cells into one word ("02/07/2026TranThi"): cut it at the column edge."""
    text = t['text']
    w = (t['x1'] - t['x0']) / max(len(text), 1)
    cuts = [round((b - t['x0']) / w) for b in bounds if t['x0'] + 1.5 * w < b < t['x1'] - 1.5 * w]
    if not cuts:
        return [t]
    m = LEAD_AMOUNT.match(text) or LEAD_DATE.match(text)   # "9,051,990API000785578": cut right after the amount
    if m:
        cuts = [m.end() if abs(c - m.end()) <= 3 else c for c in cuts]
    out, done = [], 0
    for c in cuts + [len(text)]:
        if c > done and text[done:c].strip():
            piece = {**t, 'text': text[done:c].strip(), 'x0': t['x0'] + w * done, 'x1': t['x0'] + w * c}
            # the second half of a word cut in two: joined back without a space if both halves meet again
            piece['glued'] = bool(out) and text[done - 1:done + 1].strip() == text[done - 1:done + 1] and \
                text[done - 1].isalnum() and text[done].isalnum()
            out.append(piece)
        done = c
    return out


def _loose_amounts(ln, ocr):
    """Amounts anywhere on a line, also glued to a label by OCR."""
    out = []
    for m in NUMBER_IN_TEXT.finditer(_text(ln['toks'])):
        v, _, ok = _amount(m.group(0), ocr)
        if v is not None and ok:
            out.append((v, m.group(0)))
    return out


def _finish(rec, cols, bounds, key_col, h, ocr):
    rows = rec.pop('rows')
    first = rec.pop('main')
    per_col = {}
    for r in rows:
        for j, ts in r['cells'].items():
            per_col.setdefault(j, []).append(sorted(ts, key=lambda t: t['x0']))

    def col_lines(k):
        return per_col.get(key_col[k], []) if k in key_col else []

    def first_text(k):
        return _text(first[key_col[k]]) if k in key_col and key_col[k] in first else ''

    booking = _date(first_text('booking'), ocr) if 'booking' in key_col else None
    value = _date(first_text('value'), ocr) if 'value' in key_col else None
    if booking is None and 'booking' not in key_col:
        booking, value = value, None
    tm = None
    for k in ('booking', 'value'):
        for toks in col_lines(k):
            m = TIME_RE.search(_unglue(_text(toks).translate(DIGIT_FIX) if ocr else _text(toks)))
            if m and tm is None:
                tm = f'{int(m.group(1)):02d}:{m.group(2)}' + (f':{m.group(3)}' if m.group(3) else '')
    seq_parts = [_text(t) for t in col_lines('seq')]
    seq = ''
    for part in seq_parts:
        seq += ('' if not seq or (' ' not in part and ' ' not in seq) else ' ') + part
    desc = ' '.join(_text(t) for t in col_lines('desc'))
    stt = re.sub(r'\D', '', first_text('stt')) if 'stt' in key_col else ''

    raw, vals, ok = {}, {}, {}
    for k in AMOUNT_KEYS:
        if k not in key_col:
            continue
        # on the date line, or else on the first line of the row that has it (the amounts of a two-line row
        # can sit level with its second line: "20/07/2026" above, "3.249  29.836,56  29.836,56" below)
        src = first if key_col[k] in first else next((r['cells'] for r in rows if key_col[k] in r['cells']), None)
        if src is None:
            continue
        text = ''.join(t['text'] for t in src[key_col[k]])
        v, sign, good = _amount(text, ocr)
        raw[k], ok[k] = _text(src[key_col[k]]), good
        vals[k] = (v, sign)
    deb = vals.get('debit', (None, 0))[0]
    cre = vals.get('credit', (None, 0))[0]
    pending = None
    if 'amount' in vals and vals['amount'][0] is not None:
        v, sign = vals['amount']
        if sign < 0:
            deb = v
            raw['debit'], ok['debit'] = raw['amount'], ok['amount']
        elif sign > 0:
            cre = v
            raw['credit'], ok['credit'] = raw['amount'], ok['amount']
        else:
            pending = v
    deb = abs(deb) if deb else None
    cre = abs(cre) if cre else None
    bal = vals.get('balance', (None, 0))[0]
    if bal is not None and vals['balance'][1] < 0:
        bal = -bal

    y0 = min(r['ln']['y0'] for r in rows) - 0.2 * h
    y1 = max(r['ln']['y1'] for r in rows) + 0.2 * h
    skew = next((t['skew'] for r in rows for t in r['ln']['toks'] if t.get('skew')), None)

    def box(k):
        j = key_col[k]
        x0 = bounds[j - 1] if j > 0 else cols[0]['x0'] - 1.5 * h
        x1 = bounds[j] if j < len(bounds) else cols[-1]['x1'] + 1.5 * h
        if k == 'desc':                              # words moved in from the date column lie left of the edge
            xs = [t['x0'] for toks in col_lines('desc') for t in toks]
            if xs:
                x0 = min(x0, min(xs) - 0.2 * h)
        if skew:                                     # rows were levelled (_level): back to the page image
            a, cx = skew
            mid, half = a * ((x0 + x1) / 2 - cx), abs(a) * (x1 - x0) / 2
            return (int(x0), int(y0 + mid - half), int(x1), int(y1 + mid + half))
        return (int(x0), int(y0), int(x1), int(y1))
    bboxes = {}
    for name, k in (('booking_date', 'booking'), ('time', 'booking'), ('value_date', 'value'), ('txn_id', 'seq'),
                    ('description', 'desc'), ('debit', 'debit'), ('credit', 'credit'), ('balance', 'balance')):
        if k in key_col:
            bboxes[name] = box(k)
    if 'amount' in key_col:
        bboxes.setdefault('debit', box('amount'))
        bboxes.setdefault('credit', box('amount'))
    if 'booking' not in key_col and 'value' in key_col:
        bboxes['booking_date'] = bboxes.pop('value_date')
    score = lambda k: min((t['score'] for toks in col_lines(k) for t in toks), default=1.0)
    extra = {f'c{j}': ' '.join(_text(t) for t in per_col[j]) for j, c in enumerate(cols)
             if not c['key'] and j in per_col}
    rec.update({
        'stt_printed': int(stt) if stt.isdigit() else None, 'booking_date': booking, 'time': tm,
        'value_date': value, 'debit': deb, 'credit': cre, 'balance': bal, 'pending_amount': pending,
        'amount_ok': {'debit': ok.get('debit', True), 'credit': ok.get('credit', True), 'balance': ok.get('balance', True)},
        'raw': {'debit': raw.get('debit'), 'credit': raw.get('credit'), 'balance': raw.get('balance'),
                'amount': raw.get('amount')},
        'txn_id': re.sub(r'\s+', ' ', seq).strip(), 'description': desc.strip(), 'extra': extra,
        'confidence': {'txn_id': score('seq'), 'description': score('desc')}, 'bboxes': bboxes,
    })


CANON = {'MA GIAO DICH': 'Mã giao dịch', 'MA GD': 'Mã giao dịch', 'SO CHUNG TU': 'Số chứng từ', 'SO CT': 'Số chứng từ',
         'MA GDV': 'Mã GDV', 'TELLER': 'Mã GDV', 'MA CN': 'Mã CN', 'BRANCH': 'Mã CN', 'CHI NHANH': 'Chi nhánh',
         'DOI TAC': 'Đối tác', 'REMITTER': 'Đối tác', 'DOI UNG': 'Đối ứng', 'TAI KHOAN DOI UNG': 'Tài khoản đối ứng',
         'NGUOI HUONG': 'Người hưởng', 'BENEFICIARY': 'Người hưởng', 'SO THAM CHIEU': 'Số tham chiếu',
         'REFERENCE': 'Số tham chiếu', 'LOAI GIAO DICH': 'Loại giao dịch', 'KENH GIAO DICH': 'Kênh giao dịch', 'FEE': 'Phí'}


def _counts_rows(records, key):
    """True when a column holds the row numbers 1, 2, 3... (in at least 80% of the rows)."""
    if len(records) < 3:
        return False
    hits = sum(1 for i, r in enumerate(records) if re.sub(r'\D', '', r['extra'].get(key) or '') == str(i + 1))
    return hits >= 0.8 * len(records)


def _settle_ids(records, cols):
    """A statement may have two code columns ("Mã giao dịch" = kind of transaction, "Số chứng từ" = its number).
    The transaction id is the one whose values differ from row to row: if the column taken as the id mostly
    repeats and another unnamed column does not, they change places."""
    seq = next((j for j, c in enumerate(cols) if c['key'] == 'seq'), None)
    if seq is None or len(records) < 4:
        return

    def distinct(values):
        vals = [v for v in values if v]
        return len(set(vals)) / len(vals) if len(vals) >= 0.6 * len(records) else 0.0

    if distinct(r['txn_id'] for r in records) >= 0.6:
        return
    best = max(((distinct(r['extra'].get(f'c{j}') for r in records), j) for j, c in enumerate(cols) if not c['key']), default=(0, None))
    if best[0] < 0.9 or not all(re.fullmatch(r'[\w.\-/ ]{3,40}', r['extra'].get(f'c{best[1]}') or 'xxx') for r in records):
        return
    j = best[1]
    cols[seq]['key'], cols[j]['key'] = None, 'seq'
    for r in records:
        old_id, r['txn_id'] = r['txn_id'], r['extra'].pop(f'c{j}', '')
        if old_id:
            r['extra'][f'c{seq}'] = old_id
        r['bboxes'].pop('txn_id', None)


def _settle_signs(records, opening):
    """A single unsigned "Số tiền" column: in or out is whichever keeps the balance chain."""
    prev = opening
    for rec in records:
        v = rec.pop('pending_amount', None)
        bal = rec['balance']
        if v is not None:
            if prev is not None and bal is not None and prev + v == bal:
                rec['credit'] = v
            elif prev is not None and bal is not None and prev - v == bal:
                rec['debit'] = v
            else:
                rec.setdefault('notes', []).append(f'Số tiền {money_text(v)} không rõ là tiền vào hay ra.')
        if bal is not None:
            prev = bal
        elif prev is not None and (rec['debit'] or rec['credit']):
            prev = prev + (rec['credit'] or 0) - (rec['debit'] or 0)
