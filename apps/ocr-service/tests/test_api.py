"""The worker side: internal API (templates, corrections) + processing a job directory.

The Go API (apps/api) writes input.pdf + template.json (+ template.bin) into a job directory and
queues it; `submit()` below plays that part, so these tests need neither Go nor Postgres.
"""
import base64
import io
import json
import uuid

import pytest
import xlrd
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

import jobrunner
import main
from make_statement import make_transactions, write_pdf


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'JOBS', tmp_path / 'jobs')
    (tmp_path / 'jobs').mkdir()
    monkeypatch.setattr(main.settings, 'internal_token', '')
    monkeypatch.setattr(main.settings, 'database_url', '')     # no queue workers in tests
    return TestClient(main.app)


@pytest.fixture()
def statement(tmp_path):
    tx, opening = make_transactions(n=40, seed=3)
    return tx, write_pdf(tmp_path / 's.pdf', tx, opening).read_bytes()


def example_xlsx(real_rows=3):
    """An accounting-import style example: codes header + real data rows that must NOT be stored."""
    wb = Workbook()
    ws = wb.active
    ws.title = 'KTSC'
    ws.append(['LCTG', 'SR_HD', 'SO_HD', 'NGAY_HD', 'DIENGIAI', 'TTVND', 'MATHANG'])
    for i in range(real_rows):
        ws.append(['CTNH', 'BIDV01', 'BIDV01', '08/01/2026', 'Phí ngân hàng', 55000, f'SECRET ROW {i} PHI QUAN LY TAI KHOAN'])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def prepare(client, file, filename, name, mapping, constants='{}'):
    r = client.post('/internal/templates/prepare', files={'file': (filename, file)},
                    data={'name': name, 'mapping': mapping, 'constants': constants})
    assert r.status_code == 200, r.text
    p = r.json()
    tpl = {**p['template'], 'id': 'abc123def456', 'name': p['name'], 'filename': p['filename']}
    return tpl, base64.b64decode(p['file_b64']) if p['file_b64'] else None


def submit(pdf: bytes, tpl: dict, file_bytes: bytes | None = None):
    """What the Go API does on POST /api/jobs, then what a queue worker does with the job."""
    job_id = uuid.uuid4().hex
    d = main.JOBS / job_id
    d.mkdir()
    (d / 'input.pdf').write_bytes(pdf)
    (d / 'template.json').write_text(json.dumps(tpl, ensure_ascii=False))
    if file_bytes:
        (d / 'template.bin').write_bytes(file_bytes)
    seen = []
    summary = jobrunner.process_job(d, progress=lambda stage, frac, msg='': seen.append(stage))
    assert 'done' in seen and not (d / 'input.pdf').exists()        # the original PDF is not kept
    return job_id, d, summary


def test_meta_and_inspect(client):
    meta = client.get('/internal/meta').json()
    assert meta['sources']['date'] and meta['default_template']['id'] == 'default'
    assert [c['letter'] for c in meta['default_template']['columns']] == ['A', 'B', 'C', 'D']
    info = client.post('/internal/templates/inspect', files={'file': ('NKV.xlsx', example_xlsx())}).json()
    assert info['sheet'] == 'KTSC' and info['header_row'] == 1
    assert info['suggested_mapping'] == {'D': 'date', 'G': 'description', 'F': 'amount'}
    assert client.post('/internal/templates/inspect', files={'file': ('x.xlsx', b'not a workbook')}).status_code == 400


def test_template_roundtrip_and_job(client, statement):
    tx, pdf = statement
    tpl, fb = prepare(client, example_xlsx(), 'NKV.xlsx', 'NKV test',
                      '{"D":"date","G":"description","F":"amount","A":"const"}', '{"A":"CTNH"}')
    # the example's data rows are not stored anywhere
    assert b'SECRET' not in fb and 'SECRET' not in json.dumps(tpl, ensure_ascii=False)
    assert client.post('/internal/templates/prepare', files={'file': ('NKV.xlsx', example_xlsx())},
                       data={'name': 'x', 'mapping': '{"D":"nonsense"}'}).status_code == 400

    job_id, d, summary = submit(pdf, tpl, fb)
    assert all(c['ok'] for c in summary['checks']) and summary['transactions'] == 40

    pv = json.loads((d / 'preview.json').read_text())
    assert [c['letter'] for c in pv['columns']] == ['A', 'D', 'F', 'G']
    first = pv['rows'][0]['cells']
    want_amount = tx[0]['debit'] or tx[0]['credit']
    assert first[0]['v'] == 'CTNH' and first[1]['v'] == tx[0]['value_date'].strftime('%d/%m/%Y')
    assert first[2]['v'] == want_amount and first[3]['v'] == tx[0]['description']

    wb = load_workbook(d / 'output.xlsx')
    assert wb.sheetnames == ['KTSC', 'Cần kiểm tra']
    ws = wb['KTSC']
    assert [c.value for c in ws[1]] == ['LCTG', 'SR_HD', 'SO_HD', 'NGAY_HD', 'DIENGIAI', 'TTVND', 'MATHANG']
    assert ws.max_row == 41
    assert ws['F2'].value == want_amount and ws['G2'].value == tx[0]['description']
    assert ws['B2'].value is None          # unmapped columns stay empty


def test_xls_template_gives_xls_output(client, statement, tmp_path):
    import xlwt
    tx, pdf = statement
    wb = xlwt.Workbook()
    ws = wb.add_sheet('KTSC')
    for j, h in enumerate(['LCTG', 'NGAY_HD', 'TTVND', 'MATHANG']):
        ws.write(0, j, h)
    ws.write(1, 3, 'example row')
    p = tmp_path / 'tpl.xls'
    wb.save(str(p))
    tpl, fb = prepare(client, p.read_bytes(), 'tpl.xls', 'XLS', '{"B":"date","C":"amount","D":"description"}')
    _, d, _ = submit(pdf, tpl, fb)
    sh = xlrd.open_workbook(str(d / 'output.xls')).sheet_by_index(0)
    assert sh.row_values(0) == ['LCTG', 'NGAY_HD', 'TTVND', 'MATHANG']
    assert sh.nrows == 41 and sh.cell_value(1, 3) == tx[0]['description']


def test_corrections(client, statement):
    tx, pdf = statement
    job_id, d, _ = submit(pdf, client.get('/internal/meta').json()['default_template'])
    res = json.loads((d / 'result.json').read_text())
    bad = res['transactions'][4]['balance'] + 1000
    s = client.post(f'/internal/jobs/{job_id}/corrections',
                    json={'corrections': [{'stt': 5, 'cell': 'balance', 'value': f'{bad:,}'}]}).json()
    assert not next(c for c in s['checks'] if c['name'].startswith('Số dư từng'))['ok']
    s = client.post(f'/internal/jobs/{job_id}/corrections',
                    json={'corrections': [{'stt': 5, 'cell': 'balance', 'value': str(tx[4]['balance'])},
                                          {'stt': 6, 'cell': 'balance', 'value': str(tx[5]['balance'])}]}).json()
    assert next(c for c in s['checks'] if c['name'].startswith('Số dư từng'))['ok']
    # the files the API serves follow the correction
    assert json.loads((d / 'result.json').read_text())['transactions'][4]['balance'] == tx[4]['balance']
    r = client.post(f'/internal/jobs/{job_id}/corrections', json={'corrections': [{'stt': 3, 'cell': 'description', 'value': 'SUA TAY'}]})
    assert r.status_code == 200 and load_workbook(d / 'output.xlsx').worksheets[0]['B4'].value == 'SUA TAY'
    assert json.loads((d / 'preview.json').read_text())['rows'][2]['cells'][1]['v'] == 'SUA TAY'

    assert client.post(f'/internal/jobs/{job_id}/corrections', json={'corrections': [{'stt': 999, 'cell': 'balance', 'value': '1'}]}).status_code == 400
    assert client.post('/internal/jobs/' + '0' * 32 + '/corrections', json={'corrections': []}).status_code == 404
    assert client.post('/internal/jobs/..%2F..%2Fetc/corrections', json={'corrections': []}).status_code == 404


class MemArchive:
    def __init__(self):
        self.rows = {}

    def save(self, job_id, result_json, template_json, template_file):
        self.rows[job_id] = (result_json, template_json, template_file)

    def load(self, job_id):
        return self.rows.get(job_id)


def test_history_restore_after_the_files_are_gone(client, statement, monkeypatch):
    import shutil
    tx, pdf = statement
    mem = MemArchive()
    monkeypatch.setattr(main, '_archive', mem)
    tpl, fb = prepare(client, example_xlsx(), 'NKV.xlsx', 'NKV', '{"D":"date","G":"description","F":"amount"}')
    job_id, d, summary = submit(pdf, tpl, fb)
    assert summary['account_no'] == '060324600000' and summary['period_from'] == '2026-07-01'
    main.archive_job(job_id, d)                       # what the queue worker does when a job finishes
    assert client.post(f'/internal/jobs/{job_id}/restore').json() == {'restored': False}    # nothing to do

    # a correction updates the saved copy
    client.post(f'/internal/jobs/{job_id}/corrections', json={'corrections': [{'stt': 2, 'cell': 'description', 'value': 'DA SUA'}]})
    shutil.rmtree(d)                                  # server restarted / files expired
    assert client.post(f'/internal/jobs/{job_id}/corrections', json={'corrections': []}).status_code == 404
    assert client.post(f'/internal/jobs/{job_id}/restore').json() == {'restored': True}
    ws = load_workbook(d / 'output.xlsx')['KTSC']
    assert ws.max_row == 41 and ws['G3'].value == 'DA SUA' and ws['F2'].value == (tx[0]['debit'] or tx[0]['credit'])
    assert len(json.loads((d / 'preview.json').read_text())['rows']) == 40
    assert not (d / 'pages').exists() and not (d / 'input.pdf').exists()      # images and the PDF are not kept

    assert client.post('/internal/jobs/' + 'a' * 32 + '/restore').status_code == 404
    assert client.post('/internal/jobs/..%2Fx/restore').status_code == 404


def test_internal_token(client, monkeypatch):
    monkeypatch.setattr(main.settings, 'internal_token', 's3cret')
    assert client.get('/health').status_code == 200                       # health stays open for probes
    assert client.get('/internal/meta').status_code == 403
    assert client.get('/internal/meta', headers={'X-Internal-Token': 'wrong'}).status_code == 403
    assert client.get('/internal/meta', headers={'X-Internal-Token': 's3cret'}).status_code == 200
