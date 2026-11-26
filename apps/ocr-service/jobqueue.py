"""The job queue: a Postgres table shared with the Go API (apps/api creates it).

Any number of workers (threads, processes, containers, machines) can take jobs at the same time:
`FOR UPDATE SKIP LOCKED` hands every queued job to exactly one of them. A worker that dies stops
sending heartbeats, and the API puts its job back in the queue.
"""
import gzip
import json
import threading
import time

import psycopg


class JobCancelled(Exception):
    """The job row is gone (the user deleted it) or was taken away from this worker."""


class Db:
    """One autocommit connection, reopened when it drops; safe to share between threads."""

    def __init__(self, url: str):
        self.url = url
        self._conn = None
        self._lock = threading.Lock()      # progress callbacks come from the OCR threads too

    def _exec(self, sql, params=(), fetch=False):
        with self._lock:
            for attempt in (1, 2):
                try:
                    if self._conn is None or self._conn.closed:
                        # prepare_threshold=None: works behind Supabase's / Neon's transaction pooler too
                        self._conn = psycopg.connect(self.url, autocommit=True, prepare_threshold=None, connect_timeout=10)
                    cur = self._conn.execute(sql, params)
                    return cur.fetchone() if fetch else cur.rowcount
                except psycopg.OperationalError:
                    try:
                        self._conn and self._conn.close()
                    finally:
                        self._conn = None
                    if attempt == 2:
                        raise


    def close(self):
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None


class Archive(Db):
    """The saved content of finished statements (table `job_results`, created by the Go API).

    What a user needs to look at a statement again and download its output: the normalised result
    and the template snapshot. Page images and the PDF are NOT kept here; they stay on disk and are
    deleted after JOB_TTL_HOURS. The row goes away with the job (ON DELETE CASCADE).
    """

    def save(self, job_id: str, result_json: bytes, template_json: str, template_file: bytes | None):
        self._exec("""INSERT INTO job_results (job_id, result, template, template_file, updated_at)
                      VALUES (%s, %s, %s, %s, %s)
                      ON CONFLICT (job_id) DO UPDATE SET result = EXCLUDED.result, template = EXCLUDED.template,
                          template_file = EXCLUDED.template_file, updated_at = EXCLUDED.updated_at""",
                   (job_id, gzip.compress(result_json, 6), template_json, template_file, time.time()))

    def save_layout(self, job_id: str, layout_gz: bytes):
        """The masked layout of a badly read statement (diagnostics.py); goes away with the job."""
        self._exec("""INSERT INTO job_layouts (job_id, layout, created_at) VALUES (%s, %s, %s)
                      ON CONFLICT (job_id) DO UPDATE SET layout = EXCLUDED.layout, created_at = EXCLUDED.created_at""",
                   (job_id, layout_gz, time.time()))

    def load(self, job_id: str):
        """(result_json bytes, template_json str, template_file bytes | None), or None."""
        row = self._exec('SELECT result, template, template_file FROM job_results WHERE job_id = %s', (job_id,), fetch=True)
        if not row:
            return None
        return gzip.decompress(bytes(row[0])), row[1], bytes(row[2]) if row[2] is not None else None


class JobQueue(Db):
    def __init__(self, url: str, worker: str):
        super().__init__(url)
        self.worker = worker

    def claim(self, scan=True, defer=0.0):
        """Take the oldest queued job this worker can do, or None.

        scan=False skips jobs handed off as needing OCR. defer > 0 leaves jobs younger than that many seconds
        to a remote worker, but only while one answered a wake-up in the last 10 minutes (it is on).
        """
        now = time.time()
        row = self._exec('''
            WITH j AS (SELECT id FROM jobs WHERE state = 'queued'
                         AND (needs IS NULL OR %(scan)s)
                         AND (%(defer)s = 0 OR created_at < %(now)s - %(defer)s
                              OR NOT EXISTS (SELECT 1 FROM workers WHERE wake_ok_at > %(now)s - 600))
                       ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1)
            UPDATE jobs SET state = 'running', stage = 'start', progress = 0, message = 'Bắt đầu xử lý', error = NULL,
                   worker = %(worker)s, attempts = attempts + 1, started_at = %(now)s, updated_at = %(now)s
            FROM j WHERE jobs.id = j.id
            RETURNING jobs.id, jobs.pdf_password, jobs.bank''',
            {'worker': self.worker, 'now': now, 'scan': bool(scan), 'defer': float(defer)}, fetch=True)
        return row and {'id': row[0], 'password': row[1], 'bank': row[2]}

    def handoff(self, job_id, needs: str, message: str):
        """Give the job back to the queue for a worker with `needs` (the attempt does not count)."""
        self._exec("""UPDATE jobs SET state = 'queued', needs = %s, worker = NULL, stage = 'handoff', progress = 0,
                      message = %s, attempts = GREATEST(attempts - 1, 0), updated_at = %s
                      WHERE id = %s AND worker = %s""", (needs, message[:500], time.time(), job_id, self.worker))

    def register(self, scan: bool, wake_url: str | None, host: str):
        """Announce this worker: the API wakes it through wake_url when a job is queued."""
        now = time.time()
        self._exec("""INSERT INTO workers (id, scan, wake_url, host, registered_at, active_at)
                      VALUES (%s, %s, %s, %s, %s, %s)
                      ON CONFLICT (id) DO UPDATE SET scan = EXCLUDED.scan, wake_url = EXCLUDED.wake_url,
                          host = EXCLUDED.host, registered_at = EXCLUDED.registered_at, active_at = EXCLUDED.active_at""",
                   (self.worker, scan, wake_url, host, now, now))

    def unregister(self):
        self._exec('UPDATE workers SET wake_url = NULL, wake_ok_at = NULL WHERE id = %s', (self.worker,))

    def _mine(self, job_id, sets, params):
        n = self._exec(f"UPDATE jobs SET {sets}, updated_at = %s WHERE id = %s AND state = 'running' AND worker = %s",
                       (*params, time.time(), job_id, self.worker))
        if not n:
            raise JobCancelled(job_id)

    def progress(self, job_id, stage, frac, message=''):
        self._mine(job_id, 'stage = %s, progress = %s, message = %s', (stage, round(float(frac), 3), message))

    def heartbeat(self, job_id):
        self._mine(job_id, 'worker = worker', ())

    def finish(self, job_id, summary: dict):
        now = time.time()
        self._exec("""UPDATE jobs SET state = 'done', stage = 'done', progress = 1, message = 'Hoàn tất', summary = %s,
                      pdf_password = NULL, finished_at = %s, updated_at = %s WHERE id = %s AND worker = %s""",
                   (json.dumps(summary, ensure_ascii=False, default=str), now, now, job_id, self.worker))

    def fail(self, job_id, error: str):
        now = time.time()
        self._exec("""UPDATE jobs SET state = 'error', error = %s, pdf_password = NULL, finished_at = %s, updated_at = %s
                      WHERE id = %s AND worker = %s""", (error[:2000], now, now, job_id, self.worker))
