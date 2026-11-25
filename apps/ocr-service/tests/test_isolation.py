"""Every job runs in a child process that is watched for memory and time (main.run_isolated)."""
import json
import shutil
import sys
import uuid

import pytest

import main
from make_statement import make_transactions, write_pdf

class FakeQueue:
    def __init__(self, cancel_after=None):
        self.progress_calls, self.finished, self.failed, self.cancel_after = [], None, None, cancel_after

    def progress(self, job_id, stage, frac, msg=''):
        self.progress_calls.append(stage)
        if self.cancel_after and len(self.progress_calls) >= self.cancel_after:
            raise main.JobCancelled(job_id)

    def heartbeat(self, job_id):
        pass

    def finish(self, job_id, summary):
        self.finished = summary

    def fail(self, job_id, error):
        self.failed = error

    def handoff(self, job_id, needs, message):
        self.handed = needs


def child(code):
    return [sys.executable, '-c', code]


def test_memory_limit_kills_only_the_child():
    hog = 'import time, sys; sys.stdin.read(); x = bytearray(400 * 1024 * 1024); x[::4096] = b"x" * len(x[::4096]); time.sleep(30)'
    rc, reason, peak, secs = main.run_isolated(child(hog), b'{}', lambda m: None, max_rss_mb=150)
    assert reason == 'memory' and peak > 150 and secs < 20 and rc == -9


def test_timeout_and_messages():
    seen = []
    code = 'import json, sys, time; sys.stdin.read(); print(json.dumps({"progress": ["ocr", 0.5, "x"]}), flush=True); time.sleep(30)'
    rc, reason, peak, secs = main.run_isolated(child(code), b'{}', seen.append, timeout=1)
    assert reason == 'timeout' and secs < 10 and seen == [{'progress': ['ocr', 0.5, 'x']}]


def test_cancel_from_the_queue_stops_the_child():
    q = FakeQueue(cancel_after=1)

    def on_message(m):
        q.progress('j', *m['progress'])
    code = 'import json, sys, time\nsys.stdin.read()\nwhile True:\n    print(json.dumps({"progress": ["ocr", 0.1, ""]}), flush=True); time.sleep(0.1)'
    rc, reason, _, secs = main.run_isolated(child(code), b'{}', on_message)
    assert reason == 'cancelled' and secs < 10


@pytest.fixture()
def job(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'JOBS', tmp_path / 'jobs')
    job_id = uuid.uuid4().hex
    d = tmp_path / 'jobs' / job_id
    d.mkdir(parents=True)
    tx, opening = make_transactions(n=25, seed=4)
    write_pdf(d / 'input.pdf', tx, opening)
    meta = main.meta()
    (d / 'template.json').write_text(json.dumps(meta['default_template'], ensure_ascii=False))
    return job_id, d


def test_a_whole_job_in_the_child_process(job, monkeypatch):
    job_id, d = job
    q = FakeQueue()
    main.run_claimed(q, {'id': job_id})
    assert q.failed is None, q.failed
    assert q.finished['transactions'] == 25 and all(c['ok'] for c in q.finished['checks'])
    assert q.finished['worker']['seconds'] > 0 and 'done' in q.progress_calls
    assert (d / 'output.xlsx').exists() and (d / 'preview.json').exists() and not (d / 'input.pdf').exists()


def test_errors_reach_the_user(job, monkeypatch):
    job_id, d = job
    (d / 'input.pdf').write_bytes(b'%PDF-1.4 broken')
    q = FakeQueue()
    main.run_claimed(q, {'id': job_id})
    assert q.finished is None and 'PDF bị hỏng' in q.failed

    shutil.rmtree(d / 'pages', ignore_errors=True)
    (d / 'input.pdf').unlink()
    q = FakeQueue()
    main.run_claimed(q, {'id': job_id})
    assert 'Không tìm thấy tệp' in q.failed


def test_scans_can_be_refused_at_once(job, monkeypatch, tmp_path):
    from make_statement import make_scanned
    job_id, d = job
    make_scanned(d / 'input.pdf', tmp_path / 'scan.pdf')
    (tmp_path / 'scan.pdf').replace(d / 'input.pdf')
    monkeypatch.setenv('OCR_ALLOW_SCAN', '0')                       # read by the job process
    q = FakeQueue()
    main.run_claimed(q, {'id': job_id})
    assert q.finished is None and 'bản scan' in q.failed and 'lớp chữ' in q.failed


def test_scans_go_back_to_the_queue_for_a_scan_worker(job, monkeypatch, tmp_path):
    from make_statement import make_scanned
    job_id, d = job
    make_scanned(d / 'input.pdf', tmp_path / 'scan.pdf')
    (tmp_path / 'scan.pdf').replace(d / 'input.pdf')
    monkeypatch.setenv('OCR_ALLOW_SCAN', '0')
    monkeypatch.setenv('OCR_SCAN_HANDOFF', '1')
    q = FakeQueue()
    main.run_claimed(q, {'id': job_id})
    assert q.handed == 'scan' and q.failed is None and q.finished is None
    assert (d / 'input.pdf').exists()                               # the scan worker still needs it


def test_a_job_over_the_memory_limit_fails_with_a_clear_message(job, monkeypatch):
    job_id, _ = job
    monkeypatch.setattr(main.settings, 'ocr_max_rss_mb', 30)     # far below what the pipeline needs
    q = FakeQueue()
    main.run_claimed(q, {'id': job_id})
    assert q.finished is None and 'bộ nhớ' in q.failed and '30 MB' in q.failed
