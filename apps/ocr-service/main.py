"""Web app: statement PDF -> output in a saved template (same layout every time).

Jobs (uploaded statements) live on local disk and are deleted after JOB_TTL_HOURS.
Templates (layout + column mapping, no example data) live in Postgres (DATABASE_URL,
e.g. Supabase) so they survive restarts of free hosting; SQLite when not configured.
"""
import base64
import json
import logging
import re
import secrets
import shutil
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from config import settings
from exporters import template_io
from models import StatementResult
from pipeline import Pipeline, apply_corrections
from storage import TemplateStore

log = logging.getLogger('ocr-service')
logging.basicConfig(level=logging.INFO)
HERE = Path(__file__).parent
JOBS = settings.data_dir / 'jobs'
JOBS.mkdir(parents=True, exist_ok=True)
executor = ThreadPoolExecutor(max_workers=1)   # OCR is CPU-bound: one statement at a time
_locks: dict[str, threading.Lock] = {}
_store = None
_store_error = None


def store() -> TemplateStore:
    global _store, _store_error
    if _store is None:
        try:
            _store = TemplateStore(settings.database_url, str(settings.data_dir / 'templates.db'))
            _store_error = None
        except Exception as e:
            _store_error = str(e)
            log.error('template store unavailable: %s', e)
            raise HTTPException(503, f'Không kết nối được database template: {e}')
    return _store


app = FastAPI(title='Sao kê PDF → Excel theo template', version='0.2.0')
app.mount('/static', StaticFiles(directory=HERE / 'review' / 'static'), name='static')


@app.middleware('http')
async def basic_auth(request: Request, call_next):
    """Optional password for the whole app (APP_PASSWORD), user name: admin."""
    if settings.app_password and request.url.path != '/health':
        h = request.headers.get('authorization', '')
        ok = False
        if h.startswith('Basic '):
            try:
                user, _, pw = base64.b64decode(h[6:]).decode().partition(':')
                ok = secrets.compare_digest(pw, settings.app_password)
            except Exception:
                ok = False
        if not ok:
            return Response(status_code=401, headers={'WWW-Authenticate': 'Basic realm="pdf-to-excel"'})
    return await call_next(request)


# ------------------------------------------------------------------ jobs on disk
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
    tmp.write_text(json.dumps(st, ensure_ascii=False, default=str))
    tmp.replace(p)


def load_result(d: Path) -> StatementResult:
    return StatementResult.model_validate_json((d / 'result.json').read_text())


def job_template(d: Path):
    tpl = json.loads((d / 'template.json').read_text())
    fb = (d / 'template.bin').read_bytes() if (d / 'template.bin').exists() else None
    return tpl, fb


def output_path(d: Path, tpl) -> Path:
    return d / f'output.{tpl["format"]}'


def save_result(d: Path, res: StatementResult):
    (d / 'result.json').write_text(res.model_dump_json())
    tpl, fb = job_template(d)
    template_io.write_output(res, tpl, output_path(d, tpl), d / 'crops', fb)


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
        (d / 'input.pdf').unlink(missing_ok=True)       # keep page images for review, not the original PDF
        write_status(d, state='done', stage='done', progress=1.0, summary=summary(res))
    except Exception as e:
        log.error('job %s failed: %s', job_id, traceback.format_exc())
        msg = str(e)
        if 'password' in msg.lower() or 'incorrect' in msg.lower():
            msg = 'PDF có mật khẩu: nhập mật khẩu rồi thử lại.'
        write_status(d, state='error', error=msg)


def cleanup_loop():
    while True:
        cutoff = time.time() - settings.job_ttl_hours * 3600
        for d in JOBS.iterdir():
            try:
                if d.is_dir() and read_status(d).get('created_at', 0) < cutoff:
                    shutil.rmtree(d, ignore_errors=True)
            except Exception:
                pass
        time.sleep(600)


threading.Thread(target=cleanup_loop, daemon=True).start()


# ------------------------------------------------------------------ templates
def resolve_template(template_id: str | None):
    if not template_id or template_id == 'default':
        return dict(template_io.DEFAULT_TEMPLATE), None
    got = store().get(template_id, with_file=True)
    if not got:
        raise HTTPException(404, 'Template không tồn tại')
    return got


@app.get('/api/templates')
def list_templates():
    out = [{**{k: template_io.DEFAULT_TEMPLATE[k] for k in ('id', 'name', 'format', 'mapping')}, 'builtin': True}]
    try:
        out += store().list()
    except HTTPException as e:
        return JSONResponse({'templates': out, 'error': e.detail})
    return {'templates': out, 'storage': store().backend}


@app.get('/api/templates/sources')
def template_sources():
    return template_io.SOURCES


@app.post('/api/templates/inspect')
async def inspect_template(file: UploadFile = File(...)):
    data = await file.read()
    try:
        info = template_io.inspect(data, file.filename or 'x.xlsx')
    except Exception as e:
        raise HTTPException(400, f'Không đọc được file mẫu: {e}')
    return info


@app.post('/api/templates')
async def create_template(file: UploadFile = File(...), name: str = Form(...), mapping: str = Form(...),
                          constants: str = Form('{}'), header_row: int | None = Form(None)):
    data = await file.read()
    try:
        stored, fb = template_io.prepare_template(data, file.filename or 'x.xlsx', json.loads(mapping),
                                                  json.loads(constants or '{}'), header_row=header_row)
    except ValueError as e:
        raise HTTPException(400, str(e))
    tid = store().create(name.strip() or file.filename, stored, fb, file.filename)
    return {'id': tid}


@app.get('/api/templates/{tid}')
def get_template(tid: str):
    if tid == 'default':
        return {**template_io.DEFAULT_TEMPLATE, 'builtin': True,
                'columns': [{'letter': l, 'header': h} for l, h in zip('ABCD', template_io.DEFAULT_TEMPLATE['header_rows'][0])]}
    t = store().get(tid)
    if not t:
        raise HTTPException(404, 'Template không tồn tại')
    return t


class TemplateUpdate(BaseModel):
    name: str | None = None
    mapping: dict[str, str] | None = None
    constants: dict[str, str] | None = None


@app.put('/api/templates/{tid}')
def update_template(tid: str, body: TemplateUpdate):
    if tid == 'default':
        raise HTTPException(400, 'Không sửa được template mặc định')
    data = {}
    if body.mapping is not None:
        bad = {k: v for k, v in body.mapping.items() if v not in template_io.SOURCES}
        if bad or not body.mapping:
            raise HTTPException(400, f'Mapping không hợp lệ: {bad or "trống"}')
        data['mapping'] = {k.upper(): v for k, v in body.mapping.items()}
    if body.constants is not None:
        data['constants'] = body.constants
    if not store().update(tid, name=body.name, data=data):
        raise HTTPException(404, 'Template không tồn tại')
    return store().get(tid)


@app.delete('/api/templates/{tid}')
def delete_template(tid: str):
    if tid == 'default':
        raise HTTPException(400, 'Không xoá được template mặc định')
    store().delete(tid)
    return {'deleted': tid}


# ------------------------------------------------------------------ jobs API
@app.post('/api/jobs')
async def create_job(file: UploadFile = File(...), password: str | None = Form(None), bank: str | None = Form(None),
                     template_id: str | None = Form(None)):
    data = await file.read()
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(413, f'Tệp lớn hơn {settings.max_upload_mb} MB')
    if not data.startswith(b'%PDF'):
        raise HTTPException(400, 'Tệp không phải PDF')
    tpl, fb = resolve_template(template_id)
    job_id = uuid.uuid4().hex
    d = JOBS / job_id
    d.mkdir(parents=True)
    (d / 'input.pdf').write_bytes(data)
    (d / 'template.json').write_text(json.dumps(tpl, ensure_ascii=False, default=str))   # snapshot
    if fb:
        (d / 'template.bin').write_bytes(fb)
    write_status(d, id=job_id, filename=file.filename, template=tpl.get('name'), state='queued',
                 progress=0.0, created_at=time.time())
    executor.submit(run_job, job_id, password or None, bank or None)
    return {'id': job_id}


@app.get('/api/jobs/{job_id}')
def get_job(job_id: str):
    return read_status(job_dir(job_id))


@app.get('/api/jobs/{job_id}/result')
def get_result(job_id: str):
    d = job_dir(job_id)
    if not (d / 'result.json').exists():
        raise HTTPException(409, 'Job chưa xong')
    return json.loads((d / 'result.json').read_text())


@app.get('/api/jobs/{job_id}/preview')
def get_preview(job_id: str):
    """The output rows as they appear in the template (for the on-screen table / copying)."""
    d = job_dir(job_id)
    if not (d / 'result.json').exists():
        raise HTTPException(409, 'Job chưa xong')
    res = load_result(d)
    tpl, _ = job_template(d)
    rows, flags = template_io.build_rows(res, tpl)
    letters = sorted(tpl['mapping'], key=template_io.col_index)
    headers = {c['letter']: c['header'] for c in tpl.get('columns', [])}
    if not headers and tpl.get('header_rows'):
        headers = {template_io.col_letter(i): v for i, v in enumerate(tpl['header_rows'][-1]) if v}
    out_rows = []
    for t, row, fl in zip(res.transactions, rows, flags):
        cells = []
        for l in letters:
            v = row[template_io.col_index(l)]
            if hasattr(v, 'strftime'):
                v = v.strftime('%d/%m/%Y')
            cells.append({'v': v, 'review': template_io.col_index(l) in fl})
        out_rows.append({'stt': t.stt, 'status': t.status, 'cells': cells})
    return {'template': tpl.get('name'), 'format': tpl['format'],
            'columns': [{'letter': l, 'header': headers.get(l, ''), 'source': tpl['mapping'][l],
                         'source_label': template_io.SOURCES.get(tpl['mapping'][l])} for l in letters],
            'rows': out_rows, 'start_row': tpl.get('data_start_row', 2)}


@app.get('/api/jobs/{job_id}/output')
def get_output(job_id: str):
    d = job_dir(job_id)
    tpl, _ = job_template(d)
    p = output_path(d, tpl)
    if not p.exists():
        raise HTTPException(409, 'Job chưa xong')
    st = read_status(d)
    stem = Path(st.get('filename') or 'saoke.pdf').stem
    tname = re.sub(r'[^\w\-]+', '_', tpl.get('name') or 'output')[:40]
    media = 'application/vnd.ms-excel' if tpl['format'] == 'xls' else \
        'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    return FileResponse(p, filename=f'{stem}__{tname}.{tpl["format"]}', media_type=media)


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
        res = apply_corrections(load_result(d), [c.model_dump() for c in body.corrections])
        save_result(d, res)
        write_status(d, summary=summary(res))
    return summary(res)


@app.delete('/api/jobs/{job_id}')
def delete_job(job_id: str):
    shutil.rmtree(job_dir(job_id), ignore_errors=True)
    return {'deleted': job_id}


@app.get('/health')
def health():
    db = 'not-configured' if not settings.database_url else 'unknown'
    try:
        store()
        db = store().backend
    except HTTPException as e:
        db = f'error: {e.detail}'
    return {'ok': True, 'templates': db}


# ------------------------------------------------------------------ UI
@app.get('/', response_class=HTMLResponse)
def index():
    return (HERE / 'review' / 'app.html').read_text(encoding='utf-8')
