#!/usr/bin/env python3
"""Concurrency check of a running deployment: many uploads at once, many browsers polling.

    python scripts/load_test.py http://127.0.0.1:8000 --password "$APP_PASSWORD" --uploads 30 --pollers 200

Uploads N synthetic statements (made-up data, text-layer PDFs) at the same moment, then keeps
`--pollers` clients asking for job status until every job is done. Reports how fast the API accepted
the uploads, how it answered while the workers were busy, and how long the queue took to drain.
Everything it created is deleted at the end. Needs: httpx, reportlab (see requirements-dev.txt).

The per-account limit (MAX_ACTIVE_JOBS) applies: run it against an instance started with
MAX_ACTIVE_JOBS=0, or keep --uploads at or below the limit.
"""
import argparse
import os
import random
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'apps' / 'ocr-service' / 'tests' / 'fixtures'))

import httpx  # noqa: E402
from make_statement import make_transactions, write_pdf  # noqa: E402


def pct(values, p):
    values = sorted(values)
    return values[min(len(values) - 1, int(len(values) * p / 100))] if values else 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('url')
    ap.add_argument('--password', default=os.environ.get('APP_PASSWORD', ''))
    ap.add_argument('--uploads', type=int, default=30)
    ap.add_argument('--pollers', type=int, default=200)
    ap.add_argument('--rows', type=int, default=300, help='transactions per synthetic statement')
    ap.add_argument('--timeout', type=int, default=900)
    a = ap.parse_args()

    auth = ('admin', a.password) if a.password else None
    limits = httpx.Limits(max_connections=a.pollers + a.uploads + 10, max_keepalive_connections=a.pollers + 10)
    c = httpx.Client(base_url=a.url.rstrip('/') + '/', auth=auth, timeout=120, limits=limits)

    tmp = Path(os.environ.get('TMPDIR', '/tmp')) / f'load_{os.getpid()}.pdf'
    tx, opening = make_transactions(n=a.rows, seed=7)
    pdf = write_pdf(tmp, tx, opening).read_bytes()
    tmp.unlink(missing_ok=True)
    print(f'statement: {a.rows} transactions, {len(pdf) / 1024:.0f} KB')

    # ---------------------------------------------------------------- all uploads at the same moment
    gate = threading.Barrier(a.uploads)

    def upload(i):
        gate.wait()
        t0 = time.perf_counter()
        r = c.post('api/jobs', files={'file': (f'load_{i:03d}.pdf', pdf, 'application/pdf')})
        return time.perf_counter() - t0, r.status_code, (r.json().get('id') if r.status_code == 200 else r.text[:120])

    t_start = time.perf_counter()
    with ThreadPoolExecutor(a.uploads) as ex:
        ups = list(ex.map(upload, range(a.uploads)))
    accept_wall = time.perf_counter() - t_start
    ids = [x[2] for x in ups if x[1] == 200]
    refused = [x for x in ups if x[1] != 200]
    lat = [x[0] for x in ups]
    print(f'uploads: {len(ids)}/{a.uploads} accepted in {accept_wall:.2f}s '
          f'(per request p50 {pct(lat, 50) * 1000:.0f} ms, max {max(lat) * 1000:.0f} ms)')
    for x in refused[:3]:
        print(f'  refused: HTTP {x[1]} {x[2]}')
    if not ids:
        return 1

    # ---------------------------------------------------------------- pollers while the workers are busy
    done = threading.Event()
    lats, errors, lock = [], [0], threading.Lock()

    def poller():
        mine = []
        while not done.is_set():
            t0 = time.perf_counter()
            try:
                ok = c.get(f'api/jobs/{random.choice(ids)}').status_code == 200
            except Exception:
                ok = False
            mine.append(time.perf_counter() - t0)
            if not ok:
                with lock:
                    errors[0] += 1
            time.sleep(0.2)
        with lock:
            lats.extend(mine)

    threads = [threading.Thread(target=poller, daemon=True) for _ in range(a.pollers)]
    for t in threads:
        t.start()

    states, first_done = {}, None
    try:
        while time.perf_counter() - t_start < a.timeout:
            jobs = {j['id']: j['state'] for j in c.get('api/jobs').json()['jobs']}
            states = {i: jobs.get(i, 'unknown') for i in ids}
            n_done = sum(s in ('done', 'error') for s in states.values())
            if n_done and first_done is None:
                first_done = time.perf_counter() - t_start
            if n_done == len(ids):
                break
            time.sleep(0.5)
        drain = time.perf_counter() - t_start
    finally:
        done.set()
        for t in threads:
            t.join(timeout=10)

    ok = sum(s == 'done' for s in states.values())
    failed = sum(s == 'error' for s in states.values())
    print(f'queue: {ok} done, {failed} failed, {len(ids) - ok - failed} unfinished in {drain:.1f}s '
          f'(first result after {first_done or 0:.1f}s, {ok / drain * 60:.0f} statements/minute)')
    if lats:
        print(f'status polling during processing: {len(lats)} requests from {a.pollers} clients, {errors[0]} errors, '
              f'{len(lats) / drain:.0f} req/s, p50 {pct(lats, 50) * 1000:.0f} ms, p95 {pct(lats, 95) * 1000:.0f} ms, '
              f'p99 {pct(lats, 99) * 1000:.0f} ms, max {max(lats) * 1000:.0f} ms, mean {statistics.mean(lats) * 1000:.0f} ms')

    with ThreadPoolExecutor(16) as ex:                      # clean up
        list(ex.map(lambda i: c.delete(f'api/jobs/{i}'), ids))
    return 0 if ok == len(ids) and not errors[0] else 1


if __name__ == '__main__':
    sys.exit(main())
