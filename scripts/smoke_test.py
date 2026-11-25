#!/usr/bin/env python3
"""End-to-end check of a running deployment (local or public URL).

    python scripts/smoke_test.py http://127.0.0.1:8000 --password "$APP_PASSWORD"
    python scripts/smoke_test.py https://xxx.trycloudflare.com --password "$APP_PASSWORD" --pdf /path/real.pdf --expect 844

Creates a synthetic statement (fake data) and two templates (.xlsx and .xls), converts, downloads
the outputs, checks every value, then deletes what it created. Exit code 0 = all PASS.
Needs: httpx, reportlab, openpyxl, xlrd, xlwt (all in apps/ocr-service/requirements-dev.txt).
"""
import argparse
import io
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'apps' / 'ocr-service' / 'tests' / 'fixtures'))

import httpx  # noqa: E402
import xlrd  # noqa: E402
import xlwt  # noqa: E402
from make_statement import make_transactions, write_pdf  # noqa: E402
from openpyxl import Workbook, load_workbook  # noqa: E402

results = []


def check(name, ok, detail=''):
    results.append((name, bool(ok), detail))
    print(f'[{"PASS" if ok else "FAIL"}] {name}' + (f' — {detail}' if detail else ''), flush=True)
    return ok


def example_xlsx():
    wb = Workbook()
    ws = wb.active
    ws.title = 'KTSC'
    ws.append(['LCTG', 'SR_HD', 'SO_HD', 'NGAY_HD', 'DIENGIAI', 'TTVND', 'MATHANG'])
    ws.append(['CTNH', 'BIDV01', 'BIDV01', '08/01/2026', 'Phí ngân hàng', 55000, 'EXAMPLE ROW MUST NOT BE STORED'])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def example_xls():
    wb = xlwt.Workbook()
    ws = wb.add_sheet('KTSC')
    for j, h in enumerate(['LCTG', 'NGAY_HD', 'TTVND', 'MATHANG']):
        ws.write(0, j, h)
    ws.write(1, 3, 'EXAMPLE ROW')
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def wait_job(c, jid, timeout):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = c.get(f'api/jobs/{jid}').json()
        if st['state'] in ('done', 'error'):
            return st
        time.sleep(1.5)
    return {'state': 'timeout'}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('url')
    ap.add_argument('--password', default=os.environ.get('APP_PASSWORD', ''))
    ap.add_argument('--pdf', help='optional real statement to convert as well')
    ap.add_argument('--expect', type=int, help='expected number of transactions in --pdf')
    ap.add_argument('--timeout', type=int, default=900)
    ap.add_argument('--require-postgres', action='store_true', help='fail if templates are not stored in Postgres')
    a = ap.parse_args()

    base = a.url.rstrip('/') + '/'
    host = urlparse(base).hostname or ''
    local = host in ('127.0.0.1', 'localhost', '::1')
    auth = ('admin', a.password) if a.password else None
    c = httpx.Client(base_url=base, auth=auth, timeout=120, follow_redirects=True)
    anon = httpx.Client(base_url=base, timeout=60, follow_redirects=True)

    # ---------------------------------------------------------------- reachability + security
    try:
        h = anon.get('health').json()
    except Exception as e:
        check('Server trả lời /health', False, str(e))
        return finish()
    check('Server trả lời /health', h.get('ok'), json.dumps(h))
    tpl_backend = str(h.get('templates'))
    check('Kho template hoạt động', not tpl_backend.startswith('error'), tpl_backend)
    if a.require_postgres:
        check('Template lưu trong Postgres', tpl_backend == 'postgres', tpl_backend)

    # the landing page is public; the app (/app) and the whole API need a Google session or the admin password
    land = anon.get('')
    check('Trang giới thiệu mở được (công khai)', land.status_code == 200 and 'Sao kê PDF' in land.text,
          f'HTTP {land.status_code}')
    try:
        st = anon.get('auth/status').json()
    except Exception:
        st = {}
    if a.password:
        r = anon.get('api/templates')
        check('Không có mật khẩu thì bị chặn (401)', r.status_code == 401, f'HTTP {r.status_code}')
        r = httpx.get(base + 'app', timeout=30)                      # no redirect following
        check('Chưa đăng nhập thì không vào được ứng dụng', r.status_code in (401, 303), f'HTTP {r.status_code}')
        bad = httpx.get(base + 'api/templates', auth=('admin', a.password + 'x'), timeout=30)
        check('Sai mật khẩu thì bị chặn (401)', bad.status_code == 401, f'HTTP {bad.status_code}')
    else:
        check('Có bật đăng nhập (APP_PASSWORD hoặc Google) trước khi mở ra ngoài', local or st.get('required'),
              'chưa bật đăng nhập' + ('' if local else ' — URL public đang mở cho bất kỳ ai!'))
        if st.get('required'):
            check('Có --password để kiểm tra API', False, 'đặt APP_PASSWORD trong .env rồi chạy lại với --password')
            return finish()
    print(f'       đăng nhập Google: {"bật" if st.get("google") else "chưa cấu hình"}')
    page = c.get('app')
    check('Trang web mở được', page.status_code == 200 and 'Sao kê PDF' in page.text, f'HTTP {page.status_code}')
    js = c.get('static/app.js')
    check('Tài nguyên tĩnh tải được', js.status_code == 200 and 'loadTemplates' in js.text, f'HTTP {js.status_code}')

    created_t, created_j = [], []
    try:
        # ---------------------------------------------------------------- template .xlsx
        tx, opening = make_transactions(n=30, seed=42)
        tmp = Path(os.environ.get('TMPDIR', '/tmp')) / f'smoke_{os.getpid()}.pdf'
        pdf = write_pdf(tmp, tx, opening).read_bytes()
        tmp.unlink(missing_ok=True)
        ex = example_xlsx()
        info = c.post('api/templates/inspect', files={'file': ('NKV.xlsx', ex)}).json()
        check('Đọc file mẫu .xlsx + gợi ý cột', info.get('suggested_mapping') == {'D': 'date', 'G': 'description', 'F': 'amount'},
              json.dumps(info.get('suggested_mapping')))
        r = c.post('api/templates', files={'file': ('NKV.xlsx', ex)},
                   data={'name': f'SMOKE-xlsx-{int(time.time())}', 'mapping': json.dumps(info.get('suggested_mapping') or {}),
                         'constants': '{}'})
        ok = check('Lưu template .xlsx', r.status_code == 200, r.text[:200])
        if ok:
            tid = r.json()['id']
            created_t.append(tid)
            t = c.get(f'api/templates/{tid}').json()
            check('Template không chứa dòng dữ liệu mẫu', 'MUST NOT BE STORED' not in json.dumps(t, ensure_ascii=False))

            # ------------------------------------------------------------ job with that template
            r = c.post('api/jobs', files={'file': ('smoke.pdf', pdf, 'application/pdf')}, data={'template_id': tid})
            check('Tải PDF lên', r.status_code == 200, r.text[:200])
            jid = r.json()['id']
            created_j.append(jid)
            st = wait_job(c, jid, a.timeout)
            check('Xử lý xong', st['state'] == 'done', st.get('error') or st['state'])
            if st['state'] == 'done':
                checks = st['summary']['checks']
                check('Mọi kiểm tra số dư/tổng đạt', all(x['ok'] for x in checks),
                      '; '.join(x['name'] for x in checks if not x['ok']))
                pv = c.get(f'api/jobs/{jid}/preview').json()
                check('Preview đủ dòng', len(pv['rows']) == len(tx), f'{len(pv["rows"])}/{len(tx)}')
                out = c.get(f'api/jobs/{jid}/output')
                wb = load_workbook(io.BytesIO(out.content))
                ws = wb['KTSC']
                want = [(t['value_date'], t['debit'] or t['credit'], t['description']) for t in tx]
                got = [(ws.cell(row=i + 2, column=4).value.date(), ws.cell(row=i + 2, column=6).value,
                        ws.cell(row=i + 2, column=7).value) for i in range(len(tx))]
                check('Output .xlsx: tiêu đề giữ nguyên', [x.value for x in ws[1]][:7] ==
                      ['LCTG', 'SR_HD', 'SO_HD', 'NGAY_HD', 'DIENGIAI', 'TTVND', 'MATHANG'])
                check('Output .xlsx: Ngày (D) / Số tiền (F) / Diễn giải (G) đúng 100%', got == want,
                      f'{sum(g == w for g, w in zip(got, want))}/{len(want)} dòng khớp')
                check('Output có sheet "Cần kiểm tra"', 'Cần kiểm tra' in wb.sheetnames, str(wb.sheetnames))
                r = c.post(f'api/jobs/{jid}/corrections',
                           json={'corrections': [{'stt': 3, 'cell': 'description', 'value': 'SUA TAY'}]})
                out2 = load_workbook(io.BytesIO(c.get(f'api/jobs/{jid}/output').content))['KTSC']
                check('Sửa ô → file output cập nhật', r.status_code == 200 and out2['G4'].value == 'SUA TAY')

        # ---------------------------------------------------------------- template .xls -> .xls output
        r = c.post('api/templates', files={'file': ('tpl.xls', example_xls())},
                   data={'name': f'SMOKE-xls-{int(time.time())}', 'mapping': '{"B":"date","C":"amount","D":"description"}'})
        if check('Lưu template .xls', r.status_code == 200, r.text[:200]):
            tid = r.json()['id']
            created_t.append(tid)
            jid = c.post('api/jobs', files={'file': ('smoke.pdf', pdf, 'application/pdf')}, data={'template_id': tid}).json()['id']
            created_j.append(jid)
            st = wait_job(c, jid, a.timeout)
            if check('Xử lý xong (.xls)', st['state'] == 'done', st.get('error') or st['state']):
                out = c.get(f'api/jobs/{jid}/output')
                book = xlrd.open_workbook(file_contents=out.content)
                sh = book.sheet_by_index(0)
                ok = sh.row_values(0) == ['LCTG', 'NGAY_HD', 'TTVND', 'MATHANG'] and sh.nrows == len(tx) + 1 and \
                    all(sh.cell_value(i + 1, 2) == (t['debit'] or t['credit']) and sh.cell_value(i + 1, 3) == t['description']
                        for i, t in enumerate(tx))
                check('Output .xls đúng định dạng và dữ liệu', ok, f'{sh.nrows - 1} dòng')

        # ---------------------------------------------------------------- optional real file
        if a.pdf:
            data = Path(a.pdf).read_bytes()
            jid = c.post('api/jobs', files={'file': (Path(a.pdf).name, data, 'application/pdf')}).json()['id']
            created_j.append(jid)
            t0 = time.time()
            st = wait_job(c, jid, a.timeout)
            if check(f'File thật {Path(a.pdf).name} xử lý xong', st['state'] == 'done',
                     (st.get('error') or st['state']) + f' ({time.time() - t0:.0f}s)'):
                s = st['summary']
                if a.expect:
                    check('Số giao dịch file thật', s['transactions'] == a.expect, f'{s["transactions"]}/{a.expect}')
                money = [x for x in s['checks'] if 'Rule' in x['name']]
                check('File thật: số dư, tổng, số giao dịch đều khớp', all(x['ok'] for x in money),
                      '; '.join(f'{x["name"]}: {x["detail"]}' for x in money if not x['ok']))
                print(f'       ô cần người kiểm tra: {s["review_cells"]}')
    finally:
        for jid in created_j:
            c.delete(f'api/jobs/{jid}')
        for tid in created_t:
            c.delete(f'api/templates/{tid}')
    return finish()


def finish():
    n_ok = sum(1 for _, ok, _ in results if ok)
    print(f'\n{n_ok}/{len(results)} PASS')
    return 0 if results and n_ok == len(results) else 1


if __name__ == '__main__':
    sys.exit(main())
