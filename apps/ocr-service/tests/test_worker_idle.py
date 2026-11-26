"""The in-server OCR worker stops polling the queue when idle (so the database can sleep) and wakes on /internal/wake."""
import threading
import time

import main


class FakeQueue:
    def __init__(self, *_):
        self.worker = 'test'
        self.claims = 0
        self.closed = 0
        self.jobs = []

    def claim(self, **_):
        self.claims += 1
        return self.jobs.pop() if self.jobs else None

    def close(self):
        self.closed += 1


def test_idle_worker_sleeps_and_wakes(monkeypatch):
    q = FakeQueue()
    done = threading.Event()
    monkeypatch.setattr(main, 'JobQueue', lambda *a: q)
    monkeypatch.setattr(main, 'IDLE_SLEEP_AFTER', 0.3)
    monkeypatch.setattr(main, 'IDLE_SAFETY_POLL', 30)
    monkeypatch.setattr(main, 'run_claimed', lambda _q, job: done.set())
    main._wake.clear()
    threading.Thread(target=main.worker_loop, args=(0,), daemon=True).start()

    time.sleep(1.5)
    assert q.closed == 1, 'idle: the connection is closed'
    asleep = q.claims
    time.sleep(1.0)
    assert q.claims == asleep, 'asleep: no more polling'

    q.jobs.append({'id': 'j1'})
    from fastapi.testclient import TestClient
    r = TestClient(main.app).post('/internal/wake', headers={'X-Internal-Token': main.settings.internal_token or ''})
    assert r.status_code == 200
    assert done.wait(5), 'woken: the waiting job is taken'
