"""Statement header (page 1) and totals footer (last page)."""
import re
from datetime import datetime

from .table_parser import DATE_RE, fix_digits, norm_amount


def _right_of(boxes, label, max_dy=30, min_x=None):
    out = [b for b in boxes if b is not label and abs(b['yc'] - label['yc']) < max_dy
           and b['x0'] > (min_x if min_x is not None else label['x1'])]
    return sorted(out, key=lambda b: b['x0'])


def _date(s):
    try:
        return datetime.strptime(s, '%d/%m/%Y').date()
    except ValueError:
        return None


def parse_header(boxes, adapter, table_top=None):
    """Account number, holder, currency, period and printed opening balance."""
    info = {}
    top = [b for b in boxes if table_top is None or b['yc'] < table_top]
    value_x = None
    for b in top:
        if adapter.currency_label_re.search(b['text']):
            vals = _right_of(top, b, 45)
            vals = [v for v in vals if re.fullmatch(r'[A-Z]{3}', v['text'].strip())]
            if vals:
                info['currency'] = vals[0]['text'].strip()
                value_x = vals[0]['x0'] - 60
    for b in top:
        if adapter.holder_label_re.search(b['text']) and 'holder' not in info:
            vals = [v for v in _right_of(top, b, 45, value_x) if not adapter.holder_label_re.search(v['text'])]
            if vals:
                info['holder'] = ' '.join(v['text'] for v in vals).strip()
        if adapter.account_label_re.search(b['text']) and 'account_no' not in info:
            vals = _right_of(top, b, 45)
            digits = ''.join(re.sub(r'\D', '', v['text']) for v in vals)
            if digits:
                info['account_no_ocr'] = digits
        if adapter.opening_label_re.search(b['text']) and 'opening_ocr' not in info:
            vals = _right_of(top, b, 45)
            for v in vals:
                na = norm_amount(v['text'])
                if na:
                    info['opening_ocr'] = na[1]
                    info['opening_ocr_value'] = na[0]
                    info['opening_ocr_fmt_ok'] = na[2]
                    break
        t = fix_digits(b['text']).replace(' ', '')
        ds = DATE_RE.findall(t)
        if len(ds) >= 2 and 'period_from' not in info and re.search(r'ngay|From|Tu', b['text'], re.I):
            info['period_from'] = _date('/'.join(ds[0]))
            info['period_to'] = _date('/'.join(ds[1]))
    return info


def parse_footer(boxes, adapter):
    """Printed total debit / total credit / ending balance (as read by OCR)."""
    out = {}
    lab = [b for b in boxes if adapter.totals_label_re.search(b['text'])]
    if lab:
        ly = lab[0]['yc']
        vals = []
        for b in boxes:
            if -90 < b['yc'] - ly < 40 and b['x0'] > lab[0]['x1'] - 100:
                for part in re.split(r'[|\s]+', b['text']):
                    na = norm_amount(part)
                    if na and na[2] and na[0] > 0:
                        vals.append((b['x0'], na[0]))
        vals.sort()
        if len(vals) >= 2:
            out['total_debit'], out['total_credit'] = vals[0][1], vals[1][1]
        out['totals_label_box'] = lab[0]
    end = [b for b in boxes if adapter.ending_label_re.search(b['text'])]
    if end:
        ey = end[0]['yc']
        cand = [norm_amount(b['text']) for b in boxes if abs(b['yc'] - ey) < 60 and b['x0'] > end[0]['x1']]
        cand = [c for c in cand if c and c[2]]
        if cand:
            out['ending_balance'] = cand[0][0]
        out['ending_label_box'] = end[0]
    return out
