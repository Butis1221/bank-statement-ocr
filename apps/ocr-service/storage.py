"""Template storage: Postgres (DATABASE_URL, e.g. Supabase) or a local SQLite file.

Templates must survive restarts of free hosting (whose disks are wiped), so
production uses Postgres. Jobs (uploaded statements) stay on local disk and are
deleted after JOB_TTL_HOURS on purpose.
"""
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager


class TemplateStore:
    def __init__(self, database_url: str | None, sqlite_path='./data/templates.db'):
        self.pg = bool(database_url) and database_url.startswith(('postgres://', 'postgresql://'))
        self.url = database_url
        self.sqlite_path = sqlite_path
        self._init()

    @contextmanager
    def _conn(self):
        if self.pg:
            import psycopg
            # prepare_threshold=None: works behind Supabase's transaction pooler too
            with psycopg.connect(self.url, prepare_threshold=None, connect_timeout=10) as c:
                yield c
        else:
            import os
            os.makedirs(os.path.dirname(self.sqlite_path) or '.', exist_ok=True)
            c = sqlite3.connect(self.sqlite_path)
            try:
                yield c
                c.commit()
            finally:
                c.close()

    def _q(self, sql):
        return sql if self.pg else sql.replace('%s', '?')

    def _init(self):
        blob = 'BYTEA' if self.pg else 'BLOB'
        with self._conn() as c:
            c.execute(f'''CREATE TABLE IF NOT EXISTS output_templates (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, data TEXT NOT NULL, file {blob},
                filename TEXT, created_at DOUBLE PRECISION, updated_at DOUBLE PRECISION)''')

    @property
    def backend(self):
        return 'postgres' if self.pg else 'sqlite'

    def list(self):
        with self._conn() as c:
            rows = c.execute('SELECT id, name, data, filename, created_at, updated_at FROM output_templates '
                             'ORDER BY updated_at DESC').fetchall()
        out = []
        for r in rows:
            d = json.loads(r[2])
            out.append({'id': r[0], 'name': r[1], 'filename': r[3], 'created_at': r[4], 'updated_at': r[5],
                        'format': d.get('format'), 'sheet': d.get('sheet'), 'mapping': d.get('mapping', {})})
        return out

    def get(self, tid, with_file=False):
        with self._conn() as c:
            r = c.execute(self._q('SELECT id, name, data, filename, file FROM output_templates WHERE id=%s'),
                          (tid,)).fetchone()
        if not r:
            return None
        d = json.loads(r[2])
        d.update({'id': r[0], 'name': r[1], 'filename': r[3]})
        return (d, bytes(r[4]) if r[4] is not None else None) if with_file else d

    def create(self, name, data: dict, file_bytes: bytes | None, filename: str | None):
        tid = uuid.uuid4().hex[:12]
        now = time.time()
        with self._conn() as c:
            c.execute(self._q('INSERT INTO output_templates (id, name, data, file, filename, created_at, updated_at) '
                              'VALUES (%s, %s, %s, %s, %s, %s, %s)'),
                      (tid, name, json.dumps(data, ensure_ascii=False), file_bytes, filename, now, now))
        return tid

    def update(self, tid, name=None, data: dict | None = None):
        cur = self.get(tid)
        if not cur:
            return False
        merged = {k: v for k, v in cur.items() if k not in ('id', 'name', 'filename')}
        if data:
            merged.update(data)
        with self._conn() as c:
            c.execute(self._q('UPDATE output_templates SET name=%s, data=%s, updated_at=%s WHERE id=%s'),
                      (name or cur['name'], json.dumps(merged, ensure_ascii=False), time.time(), tid))
        return True

    def delete(self, tid):
        with self._conn() as c:
            c.execute(self._q('DELETE FROM output_templates WHERE id=%s'), (tid,))
