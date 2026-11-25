"""Internal OCR API (FastAPI) + review UI.

Jobs live on local disk (DATA_DIR/jobs/<id>/). Statements contain personal
financial data, so every job is deleted after JOB_TTL_HOURS, and can be deleted
on demand with DELETE /api/jobs/<id>.
"""
import json
import logging
import re
import shutil
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from config import settings
from exporters.excel import export
from models import StatementResult
from pipeline import Pipeline, apply_corrections

log = logging.getLogger('ocr-service')
logging.basicConfig(level=logging.INFO)
HERE = Path(__file__).parent
JOBS = settings.data_dir / 'jobs'
JOBS.mkdir(parents=True, exist_ok=True)
executor = ThreadPoolExecutor(max_workers=1)   # OCR is CPU-bound: one statement at a time
_locks: dict[str, threading.Lock] = {}

app = FastAPI(title='PDF sao kê → Excel (OCR service)', version='0.1.0')
app.mount('/static', StaticFiles(directory=HERE / 'review' / 'static'), name='static')


# ------------------------------------------------------------------ job storage
def job_dir(job_id: str) -> Path:
    if not re.fullmatch(r'[0-9a-f]{32}', job_id):
        raise HTTPException(404, 'Job không tồn tại')
    d = JOBS / job_id
    if not d.exists():
        raise HTTPException(404, 'Job không tồn tại')
    return d


def read_status(d: Path) -> dict:
    return json.loads((d / 'status.json').read_text())


def write_status(d: Path, **kw):
    p = d / 'status.json'
    st = json.loads(p.read_text()) if p.exists() else {}
    st.update(kw, updated_at=time.time())
    tmp = d / 'status.json.tmp'
    tmp.write_text(json.dumps(st, ensure_ascii=False))
    tmp.replace(p)


def load_result(d: Path) -> StatementResult:
    return StatementResult.model_validate_json((d / 'result.json').read_text())


def save_result(d: Path, res: StatementResult):
    (d / 'result.json').write_text(res.model_dump_json())
    export(res, d / 'output.xlsx', d / 'crops')


def summary(res: StatementResult) -> dict:
    counts = {}
    for t in res.transactions:
        counts[t.status] = counts.get(t.status, 0) + 1
    return {'bank': res.bank, 'pages': res.pages, 'source_type': res.source_type, 'engine': res.engine,
            'transactions': len(res.transactions), 'status_counts': counts,
            'review_cells': sum(len(t.review_cells) for t in res.transactions),
            'checks': [c.model_dump() for c in res.reconciliation.checks], 'timings': res.timings}


def run_job(job_id: str, password: str | None, bank: str | None):
    d = JOBS / job_id
    write_status(d, state='running', stage='start', progress=0.0)

    def progress(stage, frac, msg=''):
        write_status(d, stage=stage, progress=round(frac, 3), message=msg)

    try:
        res = Pipeline(settings, progress).run(d / 'input.pdf', d, password=password, bank=bank)
        save_result(d, res)
        write_status(d, state='done', stage='done', progress=1.0, summary=summary(res))
    except Exception as e:
        log.error('job %s failed: %s', job_id, traceback.format_exc())
        write_status(d, state='error', error=str(e))


def cleanup_loop():
    while True:
        cutoff = time.time() - settings.job_ttl_hours * 3600
        for d in JOBS.iterdir():
            try:
                if d.is_dir() and read_status(d).get('created_at', 0) < cutoff:
                    shutil.rmtree(d, ignore_errors=True)
                    log.info('deleted expired job %s', d.name)
            except Exception:
                pass
        time.sleep(600)


threading.Thread(target=cleanup_loop, daemon=True).start()


# ------------------------------------------------------------------ API
@app.post('/api/jobs')
async def create_job(file: UploadFile = File(...), password: str | None = Form(None), bank: str | None = Form(None)):
    data = await file.read()
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(413, f'Tệp lớn hơn {settings.max_upload_mb} MB')
    if not data.startswith(b'%PDF'):
        raise HTTPException(400, 'Tệp không phải PDF')
    job_id = uuid.uuid4().hex
    d = JOBS / job_id
    d.mkdir(parents=True)
    (d / 'input.pdf').write_bytes(data)
    write_status(d, id=job_id, filename=file.filename, state='queued', progress=0.0, created_at=time.time())
    executor.submit(run_job, job_id, password or None, bank or None)
    return {'id': job_id, 'review_url': f'/jobs/{job_id}'}


@app.get('/api/jobs/{job_id}')
def get_job(job_id: str):
    return read_status(job_dir(job_id))


@app.get('/api/jobs/{job_id}/result')
def get_result(job_id: str):
    d = job_dir(job_id)
    if not (d / 'result.json').exists():
        raise HTTPException(409, 'Job chưa xong')
    return json.loads((d / 'result.json').read_text())


@app.get('/api/jobs/{job_id}/excel')
def get_excel(job_id: str):
    d = job_dir(job_id)
    if not (d / 'output.xlsx').exists():
        raise HTTPException(409, 'Job chưa xong')
    name = Path(read_status(d).get('filename') or 'saoke.pdf').stem + '.xlsx'
    return FileResponse(d / 'output.xlsx', filename=name,
                        media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@app.get('/api/jobs/{job_id}/crops/{name}')
def get_crop(job_id: str, name: str):
    if not re.fullmatch(r'[\w\-]+\.png', name):
        raise HTTPException(404)
    p = job_dir(job_id) / 'crops' / name
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p, media_type='image/png')


@app.get('/api/jobs/{job_id}/pages/{page}')
def get_page(job_id: str, page: int):
    p = job_dir(job_id) / 'pages' / f'p{page:02d}.jpg'
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p, media_type='image/jpeg')


class Correction(BaseModel):
    stt: int
    cell: str
    value: str | int | None = None


class Corrections(BaseModel):
    corrections: list[Correction]


@app.post('/api/jobs/{job_id}/corrections')
def post_corrections(job_id: str, body: Corrections):
    d = job_dir(job_id)
    lock = _locks.setdefault(job_id, threading.Lock())
    with lock:
        res = load_result(d)
        res = apply_corrections(res, [c.model_dump() for c in body.corrections])
        save_result(d, res)
        write_status(d, summary=summary(res))
    return summary(res)


@app.delete('/api/jobs/{job_id}')
def delete_job(job_id: str):
    shutil.rmtree(job_dir(job_id), ignore_errors=True)
    return {'deleted': job_id}


@app.get('/health')
def health():
    return {'ok': True}


# ------------------------------------------------------------------ UI
@app.get('/', response_class=HTMLResponse)
def index():
    return (HERE / 'review' / 'index.html').read_text(encoding='utf-8')


@app.get('/jobs/{job_id}', response_class=HTMLResponse)
def review_page(job_id: str):
    job_dir(job_id)
    return (HERE / 'review' / 'review.html').read_text(encoding='utf-8')
