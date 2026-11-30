"""Remote OCR worker: runs on a stronger machine (e.g. the owner's computer) for a deployment whose own
server is too small to OCR scanned statements (Render free: 512 MB / 0.1 CPU).

    python -m remote_worker            # settings from the environment, see below / scripts/remote_worker.sh

How it fits:
* the queue is the deployment's Postgres (DATABASE_URL): this worker claims jobs like any other, and
  is the only kind of worker allowed to take statements handed off as "needs scan";
* the uploaded PDF lives on the deployment's disk: it is downloaded from API_URL/worker/jobs/<id>/input
  and the finished files are sent back to API_URL/worker/jobs/<id>/result (WORKER_TOKEN);
* it does NOT poll the database all day (that would keep a scale-to-zero database awake and use its free
  quota): a quick Cloudflare tunnel gives it a public wake-up URL, registered in the `workers` table;
  the API calls it when a job is queued, and the worker then polls for a few minutes before going idle.
  A slow safety poll (REMOTE_SAFETY_POLL, default 30 min) catches a lost wake-up.

Nothing of a statement is kept on this machine: the job's folder is deleted when the job ends.
"""
import io
import json
import logging
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

import main                                          # run_isolated, failure_message, archive_job
import photos
from config import settings
from jobqueue import JobCancelled, JobQueue

log = logging.getLogger('remote-worker')
API_URL = os.environ.get('API_URL', '').rstrip('/')
WORKER_TOKEN = os.environ.get('WORKER_TOKEN', '')
WORKER_ID = os.environ.get('WORKER_ID') or f'remote-{socket.gethostname().split(".")[0].lower()}'
ACTIVE_WINDOW = float(os.environ.get('REMOTE_ACTIVE_SECONDS', '180'))     # keep polling this long after work
SAFETY_POLL = float(os.environ.get('REMOTE_SAFETY_POLL', '1800'))
CLOUDFLARED = os.environ.get('CLOUDFLARED', shutil.which('cloudflared') or 'cloudflared')
INPUT_FILES = {'input.pdf', 'template.json', 'template.bin', 'optimized.json', 'photos.json'}
RESULT_RE = re.compile(r'^(result\.json|preview\.json|template\.json|template\.bin|output\.xlsx|output\.xls|'
                       r'pages/p[0-9]{2,4}\.jpg|crops/[A-Za-z0-9_\-]{1,80}\.png)$')

# keep the deployment awake in working hours (Render's free instance sleeps after 15 min without a request)
KEEP_AWAKE_HOURS = os.environ.get('KEEP_AWAKE_HOURS', '7-21')          # local time, start-end; "off" disables
KEEP_AWAKE_EVERY = float(os.environ.get('KEEP_AWAKE_EVERY', '600'))

wake = threading.Event()
stopping = threading.Event()


def keep_awake():
    """GET <API_URL>/ping every KEEP_AWAKE_EVERY seconds inside KEEP_AWAKE_HOURS. /ping touches nothing but the
    web process, so the database still sleeps when nobody works."""
    try:
        start, end = (int(x) for x in KEEP_AWAKE_HOURS.split('-'))
    except ValueError:
        log.info('keep-awake off')
        return
    log.info('keep-awake: %s/ping every %.0f min, %02d:00-%02d:00', API_URL, KEEP_AWAKE_EVERY / 60, start, end)
    inside = None
    while not stopping.is_set():
        now_in = start <= time.localtime().tm_hour < end
        if now_in != inside:
            log.info('keep-awake: %s', 'working hours, keeping the server awake' if now_in else 'outside working hours, letting it sleep')
            inside = now_in
        if now_in:
            try:
                httpx.get(f'{API_URL}/ping', timeout=90)       # a sleeping instance takes up to a minute to answer
            except Exception as e:
                log.warning('keep-awake ping failed: %s', e)
        stopping.wait(KEEP_AWAKE_EVERY)


# ------------------------------------------------------------------ wake-up endpoint behind a tunnel
class WakeHandler(BaseHTTPRequestHandler):
    secret = ''

    def do_POST(self):
        ok = self.path == f'/wake/{self.secret}'
        self.send_response(200 if ok else 404)
        self.end_headers()
        if ok:
            wake.set()

    do_GET = do_POST

    def log_message(self, *args):                    # quiet: one line per job is enough
        pass


class Tunnel:
    """`cloudflared tunnel --url` (no account needed): a random https URL to this machine, restarted if it dies."""

    def __init__(self, port, on_url):
        self.port, self.on_url, self.proc, self.url = port, on_url, None, None

    def start(self):
        threading.Thread(target=self._run, daemon=True, name='tunnel').start()

    @staticmethod
    def kill_leftover():
        """A tunnel left running by a previous run of this worker that was killed (kill -9, crash)."""
        pid_file = settings.data_dir / 'tunnel.pid'
        try:
            pid = int(pid_file.read_text())
            cmd = subprocess.run(['ps', '-p', str(pid), '-o', 'command='], capture_output=True, text=True).stdout
            if 'cloudflared' in cmd and '--url http://127.0.0.1:' in cmd:
                os.kill(pid, signal.SIGTERM)
                log.info('stopped a tunnel left by a previous run (pid %s)', pid)
        except (OSError, ValueError):
            pass

    def _run(self):
        self.kill_leftover()
        while not stopping.is_set():
            self.proc = subprocess.Popen([CLOUDFLARED, 'tunnel', '--no-autoupdate', '--url', f'http://127.0.0.1:{self.port}'],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            try:
                (settings.data_dir / 'tunnel.pid').write_text(str(self.proc.pid))
            except OSError:
                pass
            for line in self.proc.stderr:
                m = re.search(r'https://[a-z0-9-]+\.trycloudflare\.com', line)
                if m and m.group(0) != self.url:
                    self.url = m.group(0)
                    self.on_url(self.url)
            self.proc.wait()
            if not stopping.is_set():
                log.warning('tunnel stopped (exit %s), restarting in 5 s', self.proc.returncode)
                time.sleep(5)

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()


# ------------------------------------------------------------------ one job
def api_client():
    return httpx.Client(base_url=API_URL, headers={'Authorization': f'Bearer {WORKER_TOKEN}'},
                        timeout=httpx.Timeout(60, read=300), follow_redirects=True)


def with_retries(fn, what, attempts=6):
    """The deployment may be waking up (free hosting sleeps): retry with a growing pause."""
    delay = 3
    for i in range(attempts):
        try:
            return fn()
        except (httpx.TransportError, httpx.HTTPStatusError) as e:
            status = getattr(getattr(e, 'response', None), 'status_code', 0)
            if status and status < 500 and status != 429:
                raise                                # a real answer (401, 404, 410): no point retrying
            if i == attempts - 1:
                raise
            log.info('%s failed (%s), retrying in %ss', what, e, delay)
            time.sleep(delay)
            delay = min(delay * 2, 30)


def download_input(job_id, d: Path):
    with api_client() as c:
        def get():
            r = c.get(f'/worker/jobs/{job_id}/input')
            r.raise_for_status()
            return r.content
        raw = with_retries(get, 'download')
    d.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:') as tf:
        for m in tf.getmembers():
            if m.isfile() and (m.name in INPUT_FILES or photos.PATTERN.match(m.name)):
                (d / m.name).write_bytes(tf.extractfile(m).read())
    if not ((d / 'input.pdf').exists() or photos.photos_in(d)) or not (d / 'template.json').exists():
        raise RuntimeError('incomplete input from the server')


def upload_result(job_id, d: Path):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz', compresslevel=5) as tf:
        for p in sorted(d.rglob('*')):
            rel = p.relative_to(d).as_posix()
            if p.is_file() and RESULT_RE.match(rel):
                tf.add(p, arcname=rel)
    body = buf.getvalue()
    with api_client() as c:
        def put():
            r = c.put(f'/worker/jobs/{job_id}/result', content=body, headers={'Content-Type': 'application/gzip'})
            r.raise_for_status()
            return r.json()
        out = with_retries(put, 'upload')
    return len(body), out


def run_job(q: JobQueue, job: dict):
    job_id = job['id']
    d = settings.data_dir / 'jobs' / job_id
    stop_hb = threading.Event()
    result = {}
    t0 = time.monotonic()

    def heartbeat():
        while not stop_hb.wait(15):
            try:
                q.heartbeat(job_id)
            except Exception:
                return

    def on_message(m):
        if 'progress' in m:
            q.progress(job_id, *m['progress'])
        elif 'summary' in m:
            result['summary'] = m['summary']
        elif 'error' in m:
            result['error'] = m['error']

    threading.Thread(target=heartbeat, daemon=True).start()
    try:
        q.progress(job_id, 'start', 0, 'Máy xử lý OCR đang tải tệp')
        try:
            download_input(job_id, d)
        except httpx.HTTPStatusError as e:
            detail = ''
            try:
                detail = e.response.json().get('detail', '')
            except Exception:
                pass
            q.fail(job_id, detail or 'Không tải được tệp từ máy chủ. Hãy tải lên lại.')
            return
        payload = json.dumps({'dir': str(d), 'password': job.get('password'), 'bank': job.get('bank')}).encode()
        rc, reason, peak, secs = main.run_isolated([sys.executable, '-m', 'jobrunner'], payload, on_message,
                                                   settings.ocr_max_rss_mb, settings.ocr_job_timeout)
        if reason == 'cancelled':
            log.info('job %s cancelled', job_id)
            return
        main.archive_layout(job_id, d)
        if rc != 0 or 'summary' not in result:
            q.fail(job_id, result.get('error') if reason is None and result.get('error') else main.failure_message(reason, rc, peak))
            log.info('job %s failed: %s', job_id, result.get('error') or reason or rc)
            return
        q.progress(job_id, 'done', 0.99, 'Đang gửi kết quả về máy chủ')
        try:
            size, _ = upload_result(job_id, d)
        except Exception as e:                       # the result is still saved to the history below
            size = 0
            log.error('job %s: files not delivered (%s); the history copy will be used', job_id, e)
        main.archive_job(job_id, d)
        q.finish(job_id, {**result['summary'], 'worker': {'peak_rss_mb': round(peak), 'seconds': round(secs, 1),
                                                         'host': WORKER_ID, 'total_seconds': round(time.monotonic() - t0, 1)}})
        log.info('job %s done: %s pages, %.0f s OCR, %.0f s total, peak %.0f MB, sent %.1f MB',
                 job_id, result['summary'].get('pages'), secs, time.monotonic() - t0, peak, size / 1048576)
    except JobCancelled:
        log.info('job %s cancelled or taken back by the queue', job_id)
    except Exception as e:
        log.exception('job %s crashed', job_id)
        try:
            q.fail(job_id, 'Không xử lý được tệp này. Nếu lặp lại, hãy báo cho quản trị viên kèm tên tệp.')
        except Exception:
            pass
    finally:
        stop_hb.set()
        shutil.rmtree(d, ignore_errors=True)         # nothing of the statement stays on this machine


# ------------------------------------------------------------------ main loop
def serve():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s', force=True)
    logging.getLogger('httpx').setLevel(logging.WARNING)     # one line per job is enough in a long-running log
    missing = [k for k, v in {'DATABASE_URL': settings.database_url, 'API_URL': API_URL, 'WORKER_TOKEN': WORKER_TOKEN}.items() if not v]
    if missing:
        sys.exit(f'missing settings: {", ".join(missing)}')
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    q = JobQueue(settings.database_url, WORKER_ID)

    WakeHandler.secret = secrets.token_urlsafe(24)
    server = ThreadingHTTPServer(('127.0.0.1', 0), WakeHandler)
    threading.Thread(target=server.serve_forever, daemon=True, name='wake').start()

    def registered(url):
        try:
            q.register(settings.allow_scan, f'{url}/wake/{WakeHandler.secret}', socket.gethostname())
            log.info('ready: wake-up URL registered (%s/wake/…)', url)
            wake.set()
        except Exception as e:
            log.error('could not register: %s', e)

    tunnel = Tunnel(server.server_address[1], registered)
    tunnel.start()
    threading.Thread(target=keep_awake, daemon=True, name='keep-awake').start()

    def stop(*_):
        stopping.set()
        wake.set()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    log.info('worker %s: OCR_WORKERS=%s OCR_THREADS=%s OCR_MAX_SIDE=%s scan=%s, waiting for the tunnel',
             WORKER_ID, settings.workers, settings.ocr_threads or 'auto', settings.ocr_max_side, settings.allow_scan)
    active_until = 0.0
    while not stopping.is_set():
        if time.time() < active_until:
            try:
                job = q.claim(scan=settings.allow_scan)
            except Exception as e:
                log.warning('queue not reachable: %s', e)
                time.sleep(5)
                continue
            if job:
                run_job(q, job)
                active_until = time.time() + ACTIVE_WINDOW
                continue
            if wake.wait(1.5):                       # a new wake-up while active: just keep going
                wake.clear()
                active_until = time.time() + ACTIVE_WINDOW
            continue
        q.close()                                    # idle: no open connection keeps the database awake
        log.info('idle (next safety check in %.0f min)', SAFETY_POLL / 60)
        woke = wake.wait(SAFETY_POLL)
        wake.clear()
        if not stopping.is_set():
            log.info('woken up' if woke else 'safety check')
            active_until = time.time() + (ACTIVE_WINDOW if woke else 5)

    try:
        q.unregister()
    except Exception:
        pass
    tunnel.stop()
    server.shutdown()
    log.info('stopped')


if __name__ == '__main__':
    serve()
