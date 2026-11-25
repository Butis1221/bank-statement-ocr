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

    def claim(self):
        """Take the oldest queued job, or None."""
        now = time.time()
        row = self._exec('''
            WITH j AS (SELECT id FROM jobs WHERE state = 'queued' ORDER BY created_at
                       FOR UPDATE SKIP LOCKED LIMIT 1)
            UPDATE jobs SET state = 'running', stage = 'start', progress = 0, message = 'Bắt đầu xử lý', error = NULL,
                   worker = %s, attempts = attempts + 1, started_at = %s, updated_at = %s
            FROM j WHERE jobs.id = j.id
            RETURNING jobs.id, jobs.pdf_password, jobs.bank''', (self.worker, now, now), fetch=True)
        return row and {'id': row[0], 'password': row[1], 'bank': row[2]}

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
