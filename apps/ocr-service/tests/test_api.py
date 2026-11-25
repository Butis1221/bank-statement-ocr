"""API flow: upload -> poll -> result -> human correction -> Excel download -> delete."""
import io
import time

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

import main
from make_statement import make_transactions, write_pdf


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'JOBS', tmp_path / 'jobs')
    (tmp_path / 'jobs').mkdir()
    return TestClient(main.app)


def wait_done(client, job_id, timeout=120):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = client.get(f'/api/jobs/{job_id}').json()
        if st['state'] in ('done', 'error'):
            return st
        time.sleep(0.3)
    raise TimeoutError


def test_full_flow(client, tmp_path):
    tx, opening = make_transactions(n=40, seed=3)
    pdf = write_pdf(tmp_path / 's.pdf', tx, opening)

    assert client.post('/api/jobs', files={'file': ('x.txt', b'hello')}).status_code == 400
    r = client.post('/api/jobs', files={'file': ('saoke.pdf', pdf.read_bytes(), 'application/pdf')})
    assert r.status_code == 200
    job_id = r.json()['id']
    st = wait_done(client, job_id)
    assert st['state'] == 'done', st
    assert st['summary']['transactions'] == 40
    assert all(c['ok'] for c in st['summary']['checks'])

    res = client.get(f'/api/jobs/{job_id}/result').json()
    assert res['transactions'][0]['balance'] == tx[0]['balance']

    # a human edits a balance to a wrong value -> the chain check must catch it
    bad = res['transactions'][4]['balance'] + 1000
    s = client.post(f'/api/jobs/{job_id}/corrections',
                    json={'corrections': [{'stt': 5, 'cell': 'balance', 'value': f'{bad:,}'}]}).json()
    assert not next(c for c in s['checks'] if c['name'].startswith('Số dư từng'))['ok']
    # ...and fixing it back makes everything pass again
    s = client.post(f'/api/jobs/{job_id}/corrections',
                    json={'corrections': [{'stt': 5, 'cell': 'balance', 'value': str(tx[4]['balance'])},
                                          {'stt': 6, 'cell': 'balance', 'value': str(tx[5]['balance'])}]}).json()
    assert next(c for c in s['checks'] if c['name'].startswith('Số dư từng'))['ok']

    x = client.get(f'/api/jobs/{job_id}/excel')
    assert x.status_code == 200
    wb = load_workbook(io.BytesIO(x.content))
    assert wb.sheetnames == ['Giao dịch', 'Đối chiếu', 'Cần kiểm tra']
    assert wb['Giao dịch'].max_row == 41

    assert client.get(f'/jobs/{job_id}').status_code == 200
    assert client.get('/api/jobs/../../etc').status_code == 404
    assert client.delete(f'/api/jobs/{job_id}').status_code == 200
    assert client.get(f'/api/jobs/{job_id}').status_code == 404
