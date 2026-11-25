"""API flow: template from an example file -> job -> preview -> output in the same format -> corrections."""
import io
import time

import pytest
import xlrd
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

import main
from make_statement import make_transactions, write_pdf
from storage import TemplateStore


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'JOBS', tmp_path / 'jobs')
    (tmp_path / 'jobs').mkdir()
    monkeypatch.setattr(main, '_store', TemplateStore(None, str(tmp_path / 't.db')))
    monkeypatch.setattr(main.settings, 'app_password', '')    # independent of the machine's .env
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


def wait_done(client, job_id, timeout=120):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = client.get(f'/api/jobs/{job_id}').json()
        if st['state'] in ('done', 'error'):
            return st
        time.sleep(0.3)
    raise TimeoutError


def test_template_roundtrip_and_job(client, statement):
    tx, pdf = statement
    ex = example_xlsx()
    info = client.post('/api/templates/inspect', files={'file': ('NKV.xlsx', ex)}).json()
    assert info['sheet'] == 'KTSC' and info['header_row'] == 1
    assert info['suggested_mapping'] == {'D': 'date', 'G': 'description', 'F': 'amount'}

    r = client.post('/api/templates', files={'file': ('NKV.xlsx', ex)},
                    data={'name': 'NKV test', 'mapping': '{"D":"date","G":"description","F":"amount","A":"const"}',
                          'constants': '{"A":"CTNH"}'})
    assert r.status_code == 200, r.text
    tid = r.json()['id']
    names = [t['name'] for t in client.get('/api/templates').json()['templates']]
    assert names == ['Mặc định (Ngày · Diễn giải · Số tiền · Thu/Chi)', 'NKV test']
    # the example's data rows are not stored anywhere
    stored, fb = main._store.get(tid, with_file=True)
    assert b'SECRET' not in fb and 'SECRET' not in str(stored)

    assert client.post('/api/jobs', files={'file': ('x.txt', b'hello')}).status_code == 400
    job = client.post('/api/jobs', files={'file': ('saoke.pdf', pdf, 'application/pdf')}, data={'template_id': tid}).json()
    st = wait_done(client, job['id'])
    assert st['state'] == 'done', st
    assert all(c['ok'] for c in st['summary']['checks'])

    pv = client.get(f'/api/jobs/{job["id"]}/preview').json()
    assert [c['letter'] for c in pv['columns']] == ['A', 'D', 'F', 'G']
    first = pv['rows'][0]['cells']
    want_amount = tx[0]['debit'] or tx[0]['credit']
    assert first[0]['v'] == 'CTNH' and first[1]['v'] == tx[0]['value_date'].strftime('%d/%m/%Y')
    assert first[2]['v'] == want_amount and first[3]['v'] == tx[0]['description']

    out = client.get(f'/api/jobs/{job["id"]}/output')
    assert out.status_code == 200 and 'NKV_test.xlsx' in out.headers['content-disposition']
    wb = load_workbook(io.BytesIO(out.content))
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
    tid = client.post('/api/templates', files={'file': ('tpl.xls', p.read_bytes())},
                      data={'name': 'XLS', 'mapping': '{"B":"date","C":"amount","D":"description"}'}).json()['id']
    job = client.post('/api/jobs', files={'file': ('s.pdf', pdf, 'application/pdf')}, data={'template_id': tid}).json()
    assert wait_done(client, job['id'])['state'] == 'done'
    out = client.get(f'/api/jobs/{job["id"]}/output')
    book = xlrd.open_workbook(file_contents=out.content)
    sh = book.sheet_by_index(0)
    assert sh.row_values(0) == ['LCTG', 'NGAY_HD', 'TTVND', 'MATHANG']
    assert sh.nrows == 41 and sh.cell_value(1, 3) == tx[0]['description']


def test_corrections_and_template_edit(client, statement):
    tx, pdf = statement
    job = client.post('/api/jobs', files={'file': ('s.pdf', pdf, 'application/pdf')}).json()   # default template
    assert wait_done(client, job['id'])['state'] == 'done'
    res = client.get(f'/api/jobs/{job["id"]}/result').json()
    bad = res['transactions'][4]['balance'] + 1000
    s = client.post(f'/api/jobs/{job["id"]}/corrections',
                    json={'corrections': [{'stt': 5, 'cell': 'balance', 'value': f'{bad:,}'}]}).json()
    assert not next(c for c in s['checks'] if c['name'].startswith('Số dư từng'))['ok']
    s = client.post(f'/api/jobs/{job["id"]}/corrections',
                    json={'corrections': [{'stt': 5, 'cell': 'balance', 'value': str(tx[4]['balance'])},
                                          {'stt': 6, 'cell': 'balance', 'value': str(tx[5]['balance'])}]}).json()
    assert next(c for c in s['checks'] if c['name'].startswith('Số dư từng'))['ok']

    tid = client.post('/api/templates', files={'file': ('NKV.xlsx', example_xlsx())},
                      data={'name': 'A', 'mapping': '{"D":"date"}'}).json()['id']
    t = client.put(f'/api/templates/{tid}', json={'name': 'B', 'mapping': {'D': 'value_date', 'G': 'description'}}).json()
    assert t['name'] == 'B' and t['mapping'] == {'D': 'value_date', 'G': 'description'}
    assert client.put(f'/api/templates/{tid}', json={'mapping': {'D': 'nonsense'}}).status_code == 400
    assert client.delete(f'/api/templates/{tid}').status_code == 200
    assert client.get(f'/api/templates/{tid}').status_code == 404
    assert client.get('/api/jobs/../../etc').status_code == 404
    assert client.delete(f'/api/jobs/{job["id"]}').status_code == 200


def test_app_password(client, monkeypatch):
    monkeypatch.setattr(main.settings, 'app_password', 's3cret')
    assert client.get('/health').status_code == 200                       # health stays open for probes
    assert client.get('/').status_code == 401
    assert client.get('/api/templates').status_code == 401
    assert client.get('/', auth=('admin', 'wrong')).status_code == 401
    assert client.get('/', auth=('admin', 's3cret')).status_code == 200
    assert client.get('/api/templates', auth=('anyone', 's3cret')).status_code == 200
