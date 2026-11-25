#!/usr/bin/env python3
"""Performance of a deployed instance, measured from where this runs (e.g. a laptop in Vietnam).

    python scripts/cloud_bench.py https://saoke-excel.onrender.com --password "$ADMIN_PASSWORD" [--scan]

1. latency: /health and the landing page, sequential requests;
2. one statement at a time, upload -> result: text PDFs of 1, 10 and 30 pages (made-up data), and with
   --scan a 1-page scanned copy (on a 512 MB instance it is expected to be refused with a clear message);
   after each job the service must still answer /health;
3. concurrency: --pollers clients ask for a job's status and the landing page while a 10-page statement
   is processed; then the per-account limit (MAX_ACTIVE_JOBS) is checked with a burst of uploads.
Everything it creates is deleted at the end. Needs: httpx, reportlab (+ numpy, pillow, pypdfium2 for --scan).
"""
import argparse
import os
import statistics
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'apps' / 'ocr-service' / 'tests' / 'fixtures'))

import httpx  # noqa: E402
from make_statement import make_transactions, write_pdf  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix='cloud_bench_'))


def pct(values, p):
    v = sorted(values)
    return v[min(len(v) - 1, int(len(v) * p / 100))] if v else 0.0


def ms(x):
    return f'{x * 1000:.0f} ms'


def statement(rows, scan=False):
    tx, opening = make_transactions(n=rows, seed=11)
    path = write_pdf(TMP / f'text_{rows}.pdf', tx, opening)
    if scan:
        from make_statement import make_scanned
        path = make_scanned(path, TMP / f'scan_{rows}.pdf')
    return path.read_bytes()


def wait_job(c, jid, timeout):
    t0, last = time.time(), {}
    while time.time() - t0 < timeout:
        try:
            last = c.get(f'api/jobs/{jid}').json()
        except Exception:
            time.sleep(2)
            continue
        if last.get('state') in ('done', 'error'):
            return last
        time.sleep(1)
    return {**last, 'state': 'timeout'}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('url')
    ap.add_argument('--password', default=os.environ.get('ADMIN_PASSWORD', ''))
    ap.add_argument('--scan', action='store_true', help='also try a 1-page scanned statement')
    ap.add_argument('--pollers', type=int, default=30)
    ap.add_argument('--timeout', type=int, default=900)
    a = ap.parse_args()
    base = a.url.rstrip('/') + '/'
    c = httpx.Client(base_url=base, auth=('admin', a.password), timeout=180,
                     limits=httpx.Limits(max_connections=a.pollers + 20))
    anon = httpx.Client(base_url=base, timeout=180)
    created, report = [], []

    # ---------------------------------------------------------------- 0. wake up (free instances sleep)
    t0 = time.perf_counter()
    h = anon.get('health')
    report.append(('Trả lời đầu tiên (có thể gồm thời gian thức dậy)', ms(time.perf_counter() - t0), h.text[:80]))
    print(f'first response: {ms(time.perf_counter() - t0)} {h.text[:100]}', flush=True)

    # ---------------------------------------------------------------- 1. latency
    for path, n in (('health', 20), ('', 10)):
        lat = []
        for _ in range(n):
            t0 = time.perf_counter()
            r = anon.get(path)
            lat.append(time.perf_counter() - t0)
            assert r.status_code == 200, (path, r.status_code)
        name = f'GET /{path}'
        report.append((f'{name} ({n} lần)', f'p50 {ms(pct(lat, 50))}, p95 {ms(pct(lat, 95))}', f'max {ms(max(lat))}'))
        print(f'{name}: p50 {ms(pct(lat, 50))} p95 {ms(pct(lat, 95))} max {ms(max(lat))}', flush=True)

    # ---------------------------------------------------------------- 2. one statement at a time
    cases = [('PDF có lớp chữ, 1 trang (30 giao dịch)', 30, False),
             ('PDF có lớp chữ, 10 trang (300 giao dịch)', 300, False),
             ('PDF có lớp chữ, 30 trang (900 giao dịch)', 900, False)]
    if a.scan:
        cases.append(('Bản scan, 1 trang (30 giao dịch)', 30, True))
    for name, rows, scan in cases:
        pdf = statement(rows, scan)
        t0 = time.perf_counter()
        r = c.post('api/jobs', files={'file': (f'bench_{rows}.pdf', pdf, 'application/pdf')})
        up = time.perf_counter() - t0
        if r.status_code != 200:
            report.append((name, f'tải lên bị từ chối HTTP {r.status_code}', r.text[:120]))
            continue
        jid = r.json()['id']
        created.append(jid)
        st = wait_job(c, jid, a.timeout)
        total = time.perf_counter() - t0
        s = st.get('summary') or {}
        w = s.get('worker') or {}
        alive = anon.get('health').status_code == 200
        if st['state'] == 'done':
            ok = all(x['ok'] for x in s.get('checks', []))
            res = f"xong sau {total:.1f} s (tải lên {up:.1f} s, xử lý {w.get('seconds', '?')} s)"
            detail = f"{s.get('transactions')} giao dịch, kiểm tra số dư {'đạt' if ok else 'CHƯA đạt'}, bộ nhớ đỉnh {w.get('peak_rss_mb', '?')} MB"
        else:
            res = f"{st['state']} sau {total:.1f} s"
            detail = (st.get('error') or '')[:160]
        detail += f"; server vẫn chạy: {'có' if alive else 'KHÔNG'}"
        report.append((f'{name}, {len(pdf) // 1024} KB', res, detail))
        print(f'{name}: {res} | {detail}', flush=True)

    # ---------------------------------------------------------------- 3. concurrency while a job runs
    pdf = statement(300)
    jid = c.post('api/jobs', files={'file': ('bench_poll.pdf', pdf, 'application/pdf')}).json()['id']
    created.append(jid)
    stop, lat, errors, lock = threading.Event(), [], [0], threading.Lock()

    def poller(i):
        mine = []
        while not stop.is_set():
            t0 = time.perf_counter()
            try:
                r = c.get(f'api/jobs/{jid}') if i % 2 else anon.get('')
                ok = r.status_code == 200
            except Exception:
                ok = False
            mine.append(time.perf_counter() - t0)
            if not ok:
                with lock:
                    errors[0] += 1
            time.sleep(0.5)
        with lock:
            lat.extend(mine)

    threads = [threading.Thread(target=poller, args=(i,), daemon=True) for i in range(a.pollers)]
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    st = wait_job(c, jid, a.timeout)
    stop.set()
    for t in threads:
        t.join(timeout=30)
    dur = time.perf_counter() - t0
    res = (f'{len(lat)} yêu cầu trong {dur:.0f} s ({len(lat) / dur:.1f}/s), {errors[0]} lỗi')
    detail = (f'p50 {ms(pct(lat, 50))}, p95 {ms(pct(lat, 95))}, max {ms(max(lat) if lat else 0)}; '
              f'job 10 trang: {st["state"]} sau {dur:.1f} s')
    report.append((f'{a.pollers} trình duyệt cùng hỏi trạng thái + trang chủ', res, detail))
    print(f'pollers: {res} | {detail}', flush=True)

    # ---------------------------------------------------------------- limits: burst of uploads from one account
    small = statement(30)
    with ThreadPoolExecutor(5) as ex:
        rs = list(ex.map(lambda i: c.post('api/jobs', files={'file': (f'burst_{i}.pdf', small, 'application/pdf')}), range(5)))
    codes = [r.status_code for r in rs]
    for r in rs:
        if r.status_code == 200:
            created.append(r.json()['id'])
    t0 = time.perf_counter()
    for jid in [r.json()['id'] for r in rs if r.status_code == 200]:
        wait_job(c, jid, a.timeout)
    report.append(('5 tệp tải lên cùng lúc từ 1 tài khoản', f'mã trả về {sorted(codes)}',
                   f'nhận {codes.count(200)}, từ chối {codes.count(429)} (giới hạn mỗi tài khoản); '
                   f'xử lý xong phần được nhận sau {time.perf_counter() - t0:.1f} s'))
    print(f'burst: {sorted(codes)}', flush=True)

    for jid in created:
        try:
            c.delete(f'api/jobs/{jid}')
        except Exception:
            pass

    print('\n| Phép đo | Kết quả | Chi tiết |\n|---|---|---|')
    for row in report:
        print('| ' + ' | '.join(str(x).replace('|', '/') for x in row) + ' |')
    return 0


if __name__ == '__main__':
    sys.exit(main())
