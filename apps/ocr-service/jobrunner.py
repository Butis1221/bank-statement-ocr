"""One statement, in a process of its own:  python -m jobrunner < job.json

The worker (main.py) starts this process for every job and watches its memory. Running out of memory
(a big scan on a 512 MB free-tier server) then kills this process only: the job fails with a clear
message and the service keeps running.

Input (stdin, JSON): {"dir": ".../jobs/<id>", "password": "...", "bank": "..."}
Output (stdout, one JSON object per line): {"progress": [stage, fraction, message]}, then
{"summary": {...}} on success or {"error": "message for the user"}.
"""
import json
import logging
import os
import sys
import time
import traceback
from pathlib import Path


def process_job(d: Path, password=None, bank=None, progress=None) -> dict:
    """Run the whole pipeline for the statement in `d` and write the results next to it."""
    import jobfiles
    from config import settings
    from pipeline import Pipeline                    # OpenCV, ONNX Runtime, OCR models: only in this process

    import diagnostics
    from pipeline import NeedsScanWorker
    pl = Pipeline(settings, progress or (lambda *a: None))
    if not (d / 'input.pdf').exists():               # photos of the pages: one PDF, read like a scan
        import photos
        photos.to_pdf(d, progress)
    try:                                             # a big scan is made smaller first (also for the OCR machine)
        import optimize
        optimize.shrink(d / 'input.pdf', password, progress)
    except Exception:
        logging.getLogger('jobrunner').exception('optimize skipped')
    try:
        res = pl.run(d / 'input.pdf', d, password=password, bank=bank)
    except NeedsScanWorker:
        raise
    except Exception as e:
        if pl.diag.get('page_boxes'):                # read, but no table came out of it: keep the masked layout
            pl.diag['error'] = f'{type(e).__name__}: {e}'[:300]
            _try(lambda: diagnostics.write(d, pl.diag))
        raise
    q = pl.diag.get('quality') or {}
    if q.get('rows') and (q.get('amount_review_rows', 0) > max(2, 0.1 * q['rows'])
                          or q.get('field_review_rows', 0) > max(2, 0.3 * q['rows'])):
        _try(lambda: diagnostics.write(d, pl.diag))  # many cells not read: something in the layout was misread
    with jobfiles.job_lock(d):
        jobfiles.save_result(d, res)
    (d / 'input.pdf').unlink(missing_ok=True)        # keep page images for review, not the original PDF
    return jobfiles.summary(res)


def _try(f):
    try:
        f()
    except Exception:                                # diagnostics never fail a job
        logging.getLogger('jobrunner').exception('masked layout not written')


def main() -> int:
    proto = os.fdopen(os.dup(1), 'w', buffering=1)   # the protocol channel …
    os.dup2(2, 1)                                    # … and anything a library prints goes to the log
    try:                                             # if the kernel must kill something, kill this process
        with open('/proc/self/oom_score_adj', 'w') as f:
            f.write('1000')
    except OSError:
        pass
    logging.basicConfig(level=logging.INFO, format='%(levelname)s:jobrunner:%(message)s')

    def emit(**kw):
        proto.write(json.dumps(kw, ensure_ascii=False, default=str) + '\n')

    last = {'t': 0.0, 'stage': None}

    def progress(stage, frac, msg=''):
        now = time.time()
        if stage == last['stage'] and now - last['t'] < 0.4 and frac < 1:
            return                                   # the browser polls every second or so
        last.update(t=now, stage=stage)
        emit(progress=[stage, round(float(frac), 3), msg])

    job = json.loads(sys.stdin.read() or '{}')
    try:
        emit(summary=process_job(Path(job['dir']), job.get('password') or None, job.get('bank') or None, progress))
        return 0
    except Exception as e:
        from config import settings
        from pipeline import NeedsScanWorker
        if isinstance(e, NeedsScanWorker) and settings.scan_handoff:
            emit(handoff='scan', message=str(e))     # back to the queue for a worker that can OCR
            return 0
        traceback.print_exc()
        import jobfiles
        emit(error=jobfiles.friendly_error(e))
        return 3


if __name__ == '__main__':
    sys.exit(main())
