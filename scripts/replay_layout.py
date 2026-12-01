"""Run the current column reader on masked layouts (Quản trị -> "Tải bố cục che").

    cd apps/ocr-service && python ../../scripts/replay_layout.py <folder with *.json>

Words are x's and digits 9's, so only the structure is checked: how many rows, how many without an amount,
a balance, a description; how many amounts are malformed. "then" is what the reader did when the customer
ran the file, "NOW" what the current code makes of the same boxes.
"""
import json, re, sys
from pathlib import Path
sys.path.insert(0, '.')
import parsers.column_table as ct
from models import Money

def boxes_of(page):
    out = []
    for x0, y0, x1, y1, text, *tilt in page['boxes']:
        text = re.sub(r'99([/.-])99\1(9999|99)', lambda m: f'11{m[1]}11{m[1]}{"2011" if len(m[2]) == 4 else "11"}', text)   # a date that parses
        out.append({'x0': x0, 'y0': y0, 'x1': x1, 'y1': y1, 'xc': (x0 + x1) / 2, 'yc': (y0 + y1) / 2, 'text': text, 'score': 0.95,
                    **({'tilt': tilt[0]} if tilt else {})})
    return out

def replay(path):
    L = json.loads(Path(path).read_text())
    pb = {p['page']: boxes_of(p) for p in L['pages']}
    kinds = {p['page']: p.get('kind') or 'scan' for p in L['pages']}
    Money.decimals = 0
    # the mask hides short titles ("Nợ", "Có", "Dr"): use the columns the original run found, on the page that
    # has the header (the line with most boxes overlapping those columns' titles)
    cols = [dict(c) for c in L.get('columns') or []]
    orig = ct._find_header
    def find(lines, h):
        got = orig(lines, h)
        if got or not cols:
            return got
        best = None
        for ln in lines:
            hits = sum(1 for c in cols if any(t['x0'] < c['x1'] and t['x1'] > c['x0'] and re.search(r'[A-Za-z]', t['text']) for t in ln['toks']))
            if not ct._has_values(ln) and hits >= max(3, len(cols) - 2) and (best is None or hits > best[0]):
                best = (hits, ln)
        if best is None:
            return None
        ln = best[1]
        band = [x for x in lines if abs(x['yc'] - ln['yc']) < 1.6 * h and not ct._has_values(x)]
        return [dict(c) for c in cols], max(x['y1'] for x in band)
    ct._find_header = find
    try:
        parsed = ct.read_statement(pb, kinds)
    except Exception as e:
        return L, None, f'{type(e).__name__}: {e}'
    finally:
        ct._find_header = orig
    return L, parsed, None

if __name__ == '__main__':
    for f in sorted(Path(sys.argv[1]).glob('*.json')):
        L, parsed, err = replay(f)
        q = L.get('quality') or {}
        head = f"{f.stem} then: rows {q.get('rows')} amount-review {q.get('amount_review_rows')} field-review {q.get('field_review_rows')}"
        if err:
            print(head, '| NOW:', err[:100]); continue
        recs = parsed['records']
        n = len(recs)
        both = sum(1 for r in recs if r['debit'] is not None and r['credit'] is not None)
        none = sum(1 for r in recs if r['debit'] is None and r['credit'] is None)
        nobal = sum(1 for r in recs if r['balance'] is None)
        badfmt = sum(1 for r in recs if not all(r['amount_ok'].values()))
        nodesc = sum(1 for r in recs if not r['description'])
        noid = sum(1 for r in recs if not r['txn_id'])
        print(head, f"| NOW: rows {n}, no amount {none}, both amounts {both}, no balance {nobal}, bad amount format {badfmt}, empty desc {nodesc}, empty ref {noid}, footer {sorted(parsed['footer'])}")
