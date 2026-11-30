"""OCR worker: takes statements from the job queue and turns them into the output workbook.

This service is internal. The public backend is the Go API (apps/api): pages, sign-in, templates,
uploads, job status. It hands work over in two ways:

* the queue (Postgres table `jobs`): the API writes DATA_DIR/jobs/<id>/input.pdf + template.json
  (+ template.bin) and a queued row; a worker here claims the row and runs the pipeline in a child
  process (jobrunner.py), which writes result.json, preview.json, output.<fmt>, crops/ and pages/
  back into the same directory;
* a few short HTTP calls (/internal/...): reading an example workbook, building the stored template,
  applying a user's corrections. They need the Excel libraries and the validators, not the OCR.

Every job runs in its own process, watched for memory (OCR_MAX_RSS_MB) and time (OCR_JOB_TIMEOUT):
a statement too big for the server fails with a clear message instead of taking the service down.
This process never loads OpenCV / ONNX Runtime, so it stays small.

More throughput: OCR_JOBS (jobs at the same time in this process) or more containers.
"""
import base64
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import traceback
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from pydantic import BaseModel

from config import settings
from corrections import apply_corrections
from exporters import template_io
import photos
from jobfiles import SPLIT_HINT, job_lock, load_result, save_result, summary
from jobqueue import Archive, JobCancelled, JobQueue
from models import StatementResult

log = logging.getLogger('ocr-worker')
logging.basicConfig(level=logging.INFO)
HERE = Path(__file__).resolve().parent
JOBS = settings.data_dir / 'jobs'
_workers: list[threading.Thread] = []
_archive = None


def archive():
    """Where finished results are kept for the history (None without a database: tests, CLI)."""
    global _archive
    if _archive is None and settings.database_url:
        _archive = Archive(settings.database_url)
    return _archive


def archive_job(job_id: str, d: Path):
    """Save the result + template snapshot so the statement can be shown again after its files are gone."""
    a = archive()
    if a is None:
        return
    try:
        fb = (d / 'template.bin').read_bytes() if (d / 'template.bin').exists() else None
        a.save(job_id, (d / 'result.json').read_bytes(), (d / 'template.json').read_text(), fb)
    except Exception as e:                           # the job itself is fine; only the history copy is missing
        log.error('job %s: result not saved to the history: %s', job_id, e)


def archive_layout(job_id: str, d: Path):
    """Keep the masked layout of a statement that was read badly (see diagnostics.py)."""
    f, a = d / 'layout.json.gz', archive()
    if a is None or not f.exists():
        return
    try:
        a.save_layout(job_id, f.read_bytes())
        log.info('job %s: masked layout kept for diagnostics', job_id)
    except Exception as e:
        log.warning('job %s: masked layout not saved: %s', job_id, e)


def job_dir(job_id: str) -> Path:
    d = JOBS / job_id
    if not (len(job_id) == 32 and all(c in '0123456789abcdef' for c in job_id)) or not d.is_dir():
        raise HTTPException(404, 'Job không tồn tại')
    return d


# ------------------------------------------------------------------ one job in a watched child process
def tree_rss_mb(pid: int) -> float:
    """Resident memory (MB) of a process and all its descendants: /proc on Linux, `ps` elsewhere."""
    if os.path.isdir('/proc/self/task'):
        total, stack, seen = 0, [pid], set()
        while stack:
            p = stack.pop()
            if p in seen:
                continue
            seen.add(p)
            try:
                with open(f'/proc/{p}/status') as f:
                    for line in f:
                        if line.startswith('VmRSS:'):
                            total += int(line.split()[1])
                            break
                for tid in os.listdir(f'/proc/{p}/task'):
                    try:
                        with open(f'/proc/{p}/task/{tid}/children') as f:
                            stack.extend(int(x) for x in f.read().split())
                    except OSError:
                        pass
            except (OSError, ValueError):
                pass
        return total / 1024
    try:                                             # macOS / BSD (local development)
        out = subprocess.run(['ps', '-A', '-o', 'pid=,ppid=,rss='], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return 0.0
    kids, rss = {}, {}
    for line in out.splitlines():
        try:
            p, pp, r = (int(x) for x in line.split())
        except ValueError:
            continue
        kids.setdefault(pp, []).append(p)
        rss[p] = r
    total, stack = 0, [pid]
    while stack:
        p = stack.pop()
        total += rss.get(p, 0)
        stack.extend(kids.get(p, []))
    return total / 1024


def run_isolated(cmd, payload: bytes, on_message, max_rss_mb=0, timeout=0, poll=0.2):
    """Run `cmd` with `payload` on stdin; call on_message(dict) for every JSON line it prints.

    The child and everything it starts (Tesseract) are killed together when their memory goes above
    max_rss_mb, when `timeout` seconds pass, or when on_message raises (the job was cancelled).
    Returns (returncode, reason, peak_mb, seconds); reason is None, 'memory', 'timeout' or 'cancelled'.
    """
    t0 = time.monotonic()
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=HERE, start_new_session=True)
    state = {'reason': None}

    def kill(reason):
        if state['reason'] is None:
            state['reason'] = reason
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    def reader():
        for line in proc.stdout:
            line = line.strip()
            if not line.startswith(b'{'):
                continue
            try:
                on_message(json.loads(line))
            except JobCancelled:
                kill('cancelled')
            except Exception:
                log.exception('bad message from the job process')

    rd = threading.Thread(target=reader, daemon=True)
    rd.start()
    try:
        proc.stdin.write(payload)
        proc.stdin.close()
    except BrokenPipeError:
        pass
    peak = 0.0
    while proc.poll() is None:
        rss = tree_rss_mb(proc.pid)
        peak = max(peak, rss)
        if max_rss_mb and rss > max_rss_mb:
            kill('memory')
        elif timeout and time.monotonic() - t0 > timeout:
            kill('timeout')
        time.sleep(poll)
    rd.join(timeout=5)
    try:                                             # Tesseract children left behind by a crash
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    return proc.returncode, state['reason'], peak, time.monotonic() - t0


def failure_message(reason, returncode, peak_mb):
    if reason == 'memory':
        return (f'Tệp này cần nhiều bộ nhớ hơn máy chủ cho phép (đã dùng {peak_mb:.0f} MB, giới hạn '
                f'{settings.ocr_max_rss_mb} MB). ' + SPLIT_HINT)
    if reason == 'timeout':
        return f'Xử lý quá {max(1, settings.ocr_job_timeout // 60)} phút nên đã dừng. ' + SPLIT_HINT
    if returncode == -signal.SIGKILL:                # killed by the kernel: the server ran out of memory
        return 'Máy chủ hết bộ nhớ khi xử lý tệp này. ' + SPLIT_HINT
    return 'Không xử lý được tệp này. Nếu lặp lại, hãy báo cho quản trị viên kèm tên tệp.'


def run_claimed(q, job: dict):
    job_id, d = job['id'], JOBS / job['id']
    stop = threading.Event()
    result = {}

    def heartbeat():
        while not stop.wait(15):
            try:
                q.heartbeat(job_id)
            except Exception:
                return

    def on_message(m):
        if 'progress' in m:
            q.progress(job_id, *m['progress'])       # raises JobCancelled when the row is gone
        elif 'summary' in m:
            result['summary'] = m['summary']
        elif 'error' in m:
            result['error'] = m['error']
        elif 'handoff' in m:
            result['handoff'] = m['handoff']

    threading.Thread(target=heartbeat, daemon=True).start()
    try:
        if not (d / 'input.pdf').exists() and not (d.exists() and photos.photos_in(d)):
            q.fail(job_id, 'Không tìm thấy tệp đã tải lên (có thể đã hết hạn). Hãy tải lên lại.')
            return
        payload = json.dumps({'dir': str(d), 'password': job.get('password'), 'bank': job.get('bank')}).encode()
        rc, reason, peak, secs = run_isolated([sys.executable, '-m', 'jobrunner'], payload, on_message,
                                              settings.ocr_max_rss_mb, settings.ocr_job_timeout)
        log.info('job %s: exit %s%s, peak %.0f MB, %.1f s', job_id, rc, f' ({reason})' if reason else '', peak, secs)
        if reason == 'cancelled':
            return                                   # deleted by the user or taken back by the queue
        if rc == 0 and result.get('handoff'):
            q.handoff(job_id, result['handoff'], 'Bản scan: đang chờ máy xử lý OCR nhận tệp')
            log.info('job %s handed off (needs %s)', job_id, result['handoff'])
            return
        archive_layout(job_id, d)
        if rc == 0 and 'summary' in result:
            archive_job(job_id, d)
            q.finish(job_id, {**result['summary'], 'worker': {'peak_rss_mb': round(peak), 'seconds': round(secs, 1)}})
        elif d.exists():
            q.fail(job_id, result.get('error') if reason is None and result.get('error') else failure_message(reason, rc, peak))
    except JobCancelled:
        log.info('job %s cancelled or taken back by the queue', job_id)
    except Exception:
        log.error('job %s failed: %s', job_id, traceback.format_exc())
        try:
            q.fail(job_id, 'Không xử lý được tệp này. Nếu lặp lại, hãy báo cho quản trị viên kèm tên tệp.')
        except Exception:
            log.error('could not record the failure of job %s', job_id)
    finally:
        stop.set()


_wake = threading.Event()     # set by POST /internal/wake (the API got a job) to end an idle sleep
IDLE_SLEEP_AFTER = float(os.environ.get('WORKER_IDLE_SLEEP_AFTER', '300'))   # seconds without a job
IDLE_SAFETY_POLL = float(os.environ.get('WORKER_IDLE_SAFETY_POLL', '1800'))


def worker_loop(n: int):
    q = JobQueue(settings.database_url, f'{socket.gethostname()}-{n}')
    log.info('worker %s waiting for jobs', q.worker)
    idle, last_job = 0.5, time.time()
    while True:
        try:
            job = q.claim(scan=settings.allow_scan, defer=settings.queue_defer)
        except Exception as e:                       # database restarting, table not created yet…
            log.warning('queue not reachable: %s', e)
            time.sleep(3)
            continue
        if not job:
            if IDLE_SLEEP_AFTER > 0 and time.time() - last_job > IDLE_SLEEP_AFTER:
                # nothing for a while: stop polling and close the connection so the database can scale
                # to zero; the API wakes us when a job arrives (and a slow safety poll catches a lost wake-up)
                q.close()
                _wake.wait(IDLE_SAFETY_POLL)
                _wake.clear()
                last_job, idle = time.time(), 0.5
                continue
            time.sleep(idle)
            idle = min(idle * 1.5, 2.0)              # back off a little while the queue is empty
            continue
        idle, last_job = 0.5, time.time()
        run_claimed(q, job)
        last_job = time.time()


@asynccontextmanager
async def lifespan(_app):
    if settings.database_url and not _workers:
        JOBS.mkdir(parents=True, exist_ok=True)
        for n in range(max(1, settings.ocr_jobs)):
            t = threading.Thread(target=worker_loop, args=(n,), daemon=True, name=f'ocr-worker-{n}')
            t.start()
            _workers.append(t)
    yield


def internal_only(x_internal_token: str | None = Header(None)):
    if settings.internal_token and x_internal_token != settings.internal_token:
        raise HTTPException(403, 'Forbidden')


app = FastAPI(title='OCR worker (internal)', version='0.3.0', lifespan=lifespan, docs_url=None, redoc_url=None,
              openapi_url=None)


# ------------------------------------------------------------------ internal API (called by the Go backend only)
@app.get('/health')
def health():
    return {'ok': True, 'workers': sum(t.is_alive() for t in _workers), 'queue': bool(settings.database_url)}


@app.post('/internal/wake', dependencies=[Depends(internal_only)])
def wake_workers():
    _wake.set()
    return {'ok': True}


@app.get('/internal/meta', dependencies=[Depends(internal_only)])
def meta():
    d = template_io.DEFAULT_TEMPLATE
    default = {**d, 'columns': [{'letter': l, 'header': h} for l, h in zip('ABCD', d['header_rows'][0])]}
    return {'sources': template_io.SOURCES, 'allow_scan': settings.allow_scan, 'default_template': default,
            # built-in templates, the first one is what a new user gets
            'builtin_templates': [template_io.STATEMENT_TEMPLATE, default]}


@app.post('/internal/templates/inspect', dependencies=[Depends(internal_only)])
async def inspect_template(file: UploadFile = File(...)):
    data = await file.read()
    try:
        return template_io.inspect(data, file.filename or 'x.xlsx')
    except Exception as e:
        raise HTTPException(400, f'Không đọc được file mẫu: {e}')


@app.post('/internal/templates/prepare', dependencies=[Depends(internal_only)])
async def prepare_template(file: UploadFile = File(...), name: str = Form(...), mapping: str = Form(...),
                           constants: str = Form('{}'), header_row: int | None = Form(None)):
    """What the API stores for a new template: layout + mapping, WITHOUT the example's data rows."""
    data = await file.read()
    try:
        stored, fb = template_io.prepare_template(data, file.filename or 'x.xlsx', json.loads(mapping),
                                                  json.loads(constants or '{}'), header_row=header_row)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(400, f'Không đọc được file mẫu: {e}')
    return {'name': name.strip() or file.filename, 'filename': file.filename, 'template': stored,
            'file_b64': base64.b64encode(fb).decode() if fb else None}


class Correction(BaseModel):
    stt: int
    cell: str
    value: str | int | None = None


class Corrections(BaseModel):
    corrections: list[Correction]


@app.post('/internal/jobs/{job_id}/corrections', dependencies=[Depends(internal_only)])
def post_corrections(job_id: str, body: Corrections):
    d = job_dir(job_id)
    if not (d / 'result.json').exists():
        raise HTTPException(409, 'Job chưa xong')
    with job_lock(d):
        try:
            res = apply_corrections(load_result(d), [c.model_dump() for c in body.corrections])
        except KeyError:
            raise HTTPException(400, 'Dòng không tồn tại')
        except ValueError as e:
            raise HTTPException(400, f'Giá trị không hợp lệ: {e}')
        save_result(d, res)
        archive_job(job_id, d)
    return summary(res)


@app.post('/internal/jobs/{job_id}/restore', dependencies=[Depends(internal_only)])
def restore_job(job_id: str):
    """Bring a finished job's files back from the history (the server restarted, or they expired)."""
    if not (len(job_id) == 32 and all(c in '0123456789abcdef' for c in job_id)):
        raise HTTPException(404, 'Job không tồn tại')
    d = JOBS / job_id

    def complete():
        if not ((d / 'result.json').exists() and (d / 'preview.json').exists() and (d / 'template.json').exists()):
            return False
        return (d / f"output.{json.loads((d / 'template.json').read_text())['format']}").exists()

    if complete():
        return {'restored': False}
    a = archive()
    saved = a.load(job_id) if a else None
    if not saved:
        raise HTTPException(404, 'Kết quả của tệp này không còn được lưu.')
    result_json, template_json, template_file = saved
    d.mkdir(parents=True, exist_ok=True)
    with job_lock(d):
        if not complete():
            (d / 'template.json').write_text(template_json)
            if template_file is not None:
                (d / 'template.bin').write_bytes(template_file)
            save_result(d, StatementResult.model_validate_json(result_json))
    return {'restored': True}
