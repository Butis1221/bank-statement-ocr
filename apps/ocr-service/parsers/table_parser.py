"""Table reconstruction: OCR boxes -> transaction rows.

Works on boxes from either OCR (scanned pages) or the PDF text layer.
Rows are anchored on three independent signals (date line, transaction id,
time line) so a row survives when OCR misses one of them. Each column then gets
its own vertical offset, because on skewed scans the amount column can sit half
a line above the STT column.
"""
import re
import statistics

DATE_RE = re.compile(r'(\d{2})/(\d{2})/(\d{4})')
LOOSE_DATE = re.compile(r'[\dOoIl]{2}/[\dOoIl]{2}/[\dOoIl]{4}')
TIME_RE = re.compile(r'(\d{2}):(\d{2}):(\d{2})')
AMOUNT_RE = re.compile(r'^\d{1,3}(,\d{3})+$|^\d{1,3}$')


def fix_digits(s):
    """Map letters OCR commonly confuses with digits (only for numeric fields)."""
    return (s.replace('O', '0').replace('o', '0').replace('l', '1').replace('I', '1')
             .replace('|', '/').replace('S', '5')) if s else s


def norm_amount(t):
    """Parse a Vietnamese-statement amount ("1,234,567").

    Returns (value, cleaned_text, format_ok) or None. format_ok is False when the
    thousand groups are malformed (e.g. "237,841,77"), which is a strong signal
    that a digit was lost.
    """
    s = t.strip().replace(' ', '').replace('.', ',').replace(';', ',')
    s = s.lstrip('-·.,\'"`*').rstrip('.,\'"`*|')
    s = s.replace('O', '0').replace('o', '0')
    if not s or not re.fullmatch(r'[\d,]+', s):
        return None
    digits = s.replace(',', '')
    if not digits:
        return None
    return int(digits), s, bool(AMOUNT_RE.match(s))


def _piece(b, text, x0, x1):
    return {**b, 'text': text, 'x0': x0, 'x1': x1, 'xc': (x0 + x1) / 2}


def split_boxes(boxes, adapter, s=1.0):
    """Split boxes where OCR merged STT+dates, txn id and description into one line."""
    txn_split = re.compile(r'^(' + adapter.txn_id_re.pattern + r')\s*[|\]\[.]?\s*(.*)$')
    out = []
    for b in boxes:
        t = b['text']
        w = (b['x1'] - b['x0']) / max(len(t), 1)
        ms = list(LOOSE_DATE.finditer(t))
        if b['x0'] < 700 * s and ms and ms[0].start() <= 6 and ms[-1].end() < len(t) - 3:
            end = ms[-1].end()
            cut = b['x0'] + w * end
            out.append(_piece(b, t[:end], b['x0'], cut))
            rest = t[end:]
            lead = len(rest) - len(rest.lstrip(' |]['))
            b = _piece(b, rest.strip(' |]['), cut + w * lead, b['x1'])
            t = b['text']
            if not t:
                continue
        m = txn_split.match(t.strip())
        if m and m.group(2) and b['x0'] < 800 * s:
            cut = b['x0'] + w * len(m.group(1))
            out.append(_piece(b, m.group(1), b['x0'], cut))
            rest_x0 = b['x0'] + w * (len(t) - len(m.group(2)))
            out.append(_piece(b, m.group(2), max(rest_x0, cut + 30 * s), b['x1']))
            continue
        out.append(b)
    return out


def _cluster(vals, tol):
    vals = sorted(vals, key=lambda v: v[0])
    groups = []
    for v in vals:
        if groups and v[0] - groups[-1][-1][0] < tol:
            groups[-1].append(v)
        else:
            groups.append([v])
    return groups


def lines_text(bs, line_h=18):
    bs = sorted(bs, key=lambda b: (round(b['yc'] / line_h), b['x0']))
    return ' '.join(b['text'] for b in bs).strip()


def parse_page(pno, boxes, adapter, dpi=300, is_first_page=False):
    """Return (rows, meta). Each row holds the raw boxes of its cells."""
    s = dpi / 300.0
    boxes = split_boxes(boxes, adapter, s)

    stop_y = None
    for b in boxes:
        if adapter.totals_label_re.search(b['text']) or adapter.ending_label_re.search(b['text']):
            stop_y = b['y0'] - 5 * s if stop_y is None else min(stop_y, b['y0'] - 5 * s)
    top_y = 0
    for b in boxes:
        if b['yc'] < 1000 * s and adapter.header_re.search(b['text']):
            top_y = max(top_y, b['y1'] + 5 * s)
    live = [b for b in boxes if b['yc'] > top_y and (stop_y is None or b['yc'] < stop_y - 10 * s)]

    def date_match(b):
        t = fix_digits(b['text']).replace(' ', '')
        m = DATE_RE.search(t)
        return m if (m and m.start() <= 6) else None

    txn_full = re.compile(r'^' + adapter.txn_id_re.pattern + r'$')
    date_b = [b for b in live if b['x0'] < 700 * s and date_match(b) and not re.search(r'[A-Za-z]{3,}', b['text'])]
    time_b = [b for b in live if b['x0'] < 500 * s and TIME_RE.search(fix_digits(b['text']).replace(' ', ''))]
    txn_b = [b for b in live if 450 * s < b['x0'] < 800 * s and txn_full.match(b['text'].strip())]

    dts = [t['yc'] - d['yc'] for t in time_b for d in date_b
           if 20 * s < t['yc'] - d['yc'] < 70 * s and abs(t['x0'] - d['x0']) < 150 * s]
    dt = statistics.median(dts) if dts else 40 * s
    ev = [(b['yc'], 'date', b) for b in date_b] + [(b['yc'], 'txn', b) for b in txn_b] + \
         [(b['yc'] - dt, 'time', b) for b in time_b]
    anchors = []
    for g in _cluster(ev, 30 * s):
        strong = [v[0] for v in g if v[1] in ('date', 'txn')]
        yc = statistics.median(strong) if strong else statistics.median(v[0] for v in g)
        anchors.append({'yc': yc, 'dates': [v[2] for v in g if v[1] == 'date'],
                        'times': [v[2] for v in g if v[1] == 'time'], 'kinds': {v[1] for v in g}})
    if not anchors:
        return [], {'n_rows': 0, 'stop_y': stop_y}
    gaps = [anchors[i + 1]['yc'] - anchors[i]['yc'] for i in range(len(anchors) - 1)]
    gap = statistics.median(gaps) if gaps else 97 * s
    # booking + value date may be one box (OCR) or two boxes (text layer): use per-row extremes
    rights = [max(d['x1'] for d in a['dates']) for a in anchors if a['dates']]
    lefts = [min(d['x0'] for d in a['dates']) for a in anchors if a['dates']]
    dates_right = statistics.median(rights) if rights else 600 * s
    date_left = statistics.median(lefts) if lefts else 200 * s

    nums = []
    for b in live:
        if b['x0'] < dates_right + adapter.amount_min_x * s:
            continue
        na = norm_amount(b['text'])
        if na:
            nums.append({**b, 'val': na[0], 'raw': na[1], 'fmt_ok': na[2]})
    rights = sorted(n['x1'] for n in nums)
    bal_right = rights[int(len(rights) * 0.9)] if rights else 0
    bal = [n for n in nums if n['x1'] > bal_right - adapter.balance_band * s]
    amt = [n for n in nums if n['x1'] <= bal_right - adapter.balance_band * s]

    def est_off(items, lo=-0.7, hi=0.5, tol=0.15):
        best = None
        for cand in range(int(lo * gap), int(hi * gap), 2):
            hits = [b['yc'] - a['yc'] for b in items for a in anchors if abs(b['yc'] - a['yc'] - cand) < tol * gap]
            if best is None or len(hits) > best[0]:
                best = (len(hits), hits)
        return statistics.median(best[1]) if best and best[1] else 0

    off = est_off(bal, tol=0.2)

    def nearest_anchor(y, o):
        i = min(range(len(anchors)), key=lambda i: abs(anchors[i]['yc'] + o - y))
        return i if abs(anchors[i]['yc'] + o - y) < 0.45 * gap else None

    def band_index(y, o):
        idx = None
        for i, a in enumerate(anchors):
            if y >= a['yc'] + o - 0.22 * gap:
                idx = i
        if idx is None:
            return None
        if idx == len(anchors) - 1 and y > anchors[idx]['yc'] + o + 1.6 * gap:
            return None
        return idx

    rows = []
    for a in anchors:
        stt, dates, raw = None, [], []
        for d in sorted(a['dates'], key=lambda d: d['x0']):
            t = fix_digits(d['text']).replace(' ', '')
            m = DATE_RE.search(t)
            if m and stt is None:
                stt = re.sub(r'\D', '', t[:m.start()]) or None
            dates += ['/'.join(x) for x in DATE_RE.findall(t)]
            raw.append(d['text'])
        tm, tscore = None, None
        if a['times']:
            tb = a['times'][0]
            tm = ':'.join(TIME_RE.search(fix_digits(tb['text']).replace(' ', '')).groups())
            tscore = tb['score']
        rows.append({'page': pno, 'anchor_y': a['yc'], 'dates': dates, 'date_raw': ' '.join(raw),
                     'date_score': min([d['score'] for d in a['dates']], default=None),
                     'time': tm, 'time_score': tscore, 'stt': stt, 'txn': [], 'desc': [], 'bal': [], 'amt': [],
                     'kinds': sorted(a['kinds'])})

    for n in bal:
        i = nearest_anchor(n['yc'], off)
        if i is not None:
            rows[i]['bal'].append(n)
    for n in amt:
        i = nearest_anchor(n['yc'], off)
        if i is not None:
            n['side'] = 'credit' if n['x1'] > bal_right - adapter.debit_credit_split * s else 'debit'
            rows[i]['amt'].append(n)

    used = {id(b) for a in anchors for b in a['dates'] + a['times']}
    num_keys = {(round(n['x0']), round(n['yc'])) for n in nums}
    txn_left = dates_right + 15 * s
    txn_right = dates_right + adapter.txn_col_width * s
    desc_right = min([n['x0'] for n in amt] + [bal_right - 600 * s]) - 5 * s
    stt_b, tx_b, desc_b = [], [], []
    for b in live:
        if id(b) in used or (round(b['x0']), round(b['yc'])) in num_keys:
            continue
        t = b['text'].strip()
        if b['x1'] < date_left + 15 * s and re.fullmatch(r"[\d\.\-'`,]+", t):
            stt_b.append(b)
        elif txn_left - 60 * s <= b['xc'] <= txn_right and b['x1'] < txn_right + 60 * s:
            tx_b.append(b)
        elif b['x0'] >= txn_right - 60 * s and b['x0'] < desc_right and b['x1'] <= desc_right + 140 * s:
            desc_b.append(b)
    for b in stt_b:
        c = [i for i, a in enumerate(anchors) if -0.3 * gap <= b['yc'] - a['yc'] <= 0.6 * gap]
        if c:
            i = min(c, key=lambda i: abs(b['yc'] - anchors[i]['yc']))
            if rows[i]['stt'] is None:
                rows[i]['stt'] = re.sub(r'\D', '', b['text'])
    txn_off = est_off(tx_b)
    desc_off = est_off(desc_b)
    for b in tx_b:
        j = band_index(b['yc'], txn_off)
        if j is not None:
            rows[j]['txn'].append(b)
    for b in desc_b:
        j = band_index(b['yc'], desc_off)
        if j is not None:
            rows[j]['desc'].append(b)
    for i, r in enumerate(rows):
        r['next_anchor_y'] = rows[i + 1]['anchor_y'] if i + 1 < len(rows) else r['anchor_y'] + gap * 1.4
    meta = {'gap': gap, 'off': off, 'txn_off': txn_off, 'desc_off': desc_off, 'bal_right': bal_right,
            'date_left': date_left, 'dates_right': dates_right, 'desc_left': txn_right - 20 * s,
            'desc_right': desc_right, 'stop_y': stop_y, 'n_rows': len(rows), 'dt': dt, 'scale': s}
    return rows, meta


# ---------------------------------------------------------------- cell geometry
def cell_boxes(row, meta, adapter):
    """Pixel boxes of every cell of a parsed row (used for re-OCR and review crops)."""
    s = meta['scale']
    g = meta['gap']
    br = meta['bal_right']
    y = row['anchor_y'] + meta['off']
    out = {}
    for col, (a, b) in adapter.cell_offsets.items():
        out[col] = (int(br + a * s), int(y - 0.33 * g), int(br + b * s), int(y + 0.30 * g))
    y0 = row['anchor_y'] + meta['desc_off'] - 0.22 * g
    y1 = row['next_anchor_y'] + meta['desc_off'] - 0.22 * g
    if meta.get('stop_y'):
        y1 = min(y1, meta['stop_y'])
    out['description'] = (int(meta['desc_left'] + 15 * s), int(y0), int(meta['desc_right'] + 10 * s), int(y1))
    ty = row['anchor_y'] + meta['txn_off']
    out['txn_id'] = (int(meta['dates_right'] + 10 * s), int(ty - 0.3 * g), int(meta['desc_left'] + 5 * s), int(ty + 0.75 * g))
    out['dates'] = (int(meta['date_left'] - 10 * s), int(row['anchor_y'] - 0.3 * g),
                    int(meta['dates_right'] + 12 * s), int(row['anchor_y'] + 0.25 * g))
    out['booking_date'] = out['value_date'] = out['dates']
    out['time'] = (int(meta['date_left'] - 10 * s), int(row['anchor_y'] + 0.1 * g),
                   int(meta['dates_right'] + 12 * s), int(row['anchor_y'] + 0.75 * g))
    out['stt'] = (int(meta['date_left'] - 95 * s), int(row['anchor_y'] - 0.3 * g),
                  int(meta['date_left'] + 2 * s), int(row['anchor_y'] + 0.35 * g))
    return out
