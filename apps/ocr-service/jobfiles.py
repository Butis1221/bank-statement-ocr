"""The files of one job (DATA_DIR/jobs/<id>/, shared with the Go API) and what the user sees of a result.

Light imports only: the OCR pipeline itself runs in a separate process (jobrunner.py).
"""
import fcntl
import json
from contextlib import contextmanager
from pathlib import Path

from exporters import template_io
from models import StatementResult


def load_result(d: Path) -> StatementResult:
    return StatementResult.model_validate_json((d / 'result.json').read_text())


def job_template(d: Path):
    tpl = json.loads((d / 'template.json').read_text())
    fb = (d / 'template.bin').read_bytes() if (d / 'template.bin').exists() else None
    return tpl, fb


def summary(res: StatementResult) -> dict:
    counts = {}
    for t in res.transactions:
        counts[t.status] = counts.get(t.status, 0) + 1
    return {'bank': res.bank, 'pages': res.pages, 'source_type': res.source_type, 'engine': res.engine,
            'account_no': res.account_no, 'account_holder': res.account_holder,
            'period_from': res.period_from and res.period_from.isoformat(),
            'period_to': res.period_to and res.period_to.isoformat(),
            'transactions': len(res.transactions), 'status_counts': counts,
            'review_cells': sum(len(t.review_cells) for t in res.transactions),
            'checks': [c.model_dump() for c in res.reconciliation.checks], 'timings': res.timings}


def build_preview(res: StatementResult, tpl: dict) -> dict:
    """The output rows as they appear in the template (for the on-screen table / copying)."""
    if tpl.get('kind') == 'statement':                # the statement's own columns, worked out from the result
        tpl = template_io.statement_layout(res)
    rows, flags = template_io.build_rows(res, tpl)
    letters = sorted(tpl['mapping'], key=template_io.col_index)
    headers = tpl.get('headers') or {c['letter']: c['header'] for c in tpl.get('columns', [])}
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
    return {'template': tpl.get('name'), 'format': tpl['format'], 'decimals': res.decimals,
            'columns': [{'letter': l, 'header': headers.get(l, ''), 'source': tpl['mapping'][l],
                         'source_label': template_io.SOURCES.get(tpl['mapping'][l], '')} for l in letters],
            'rows': out_rows, 'start_row': tpl.get('data_start_row', 2)}


def _write_atomic(path: Path, text: str):
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(text)
    tmp.replace(path)                       # the API serves these files: never a half-written one


def save_result(d: Path, res: StatementResult):
    tpl, fb = job_template(d)
    out = d / f'output.{tpl["format"]}'
    tmp = d / f'output.tmp.{tpl["format"]}'
    template_io.write_output(res, tpl, tmp, d / 'crops', fb)
    tmp.replace(out)
    _write_atomic(d / 'preview.json', json.dumps(build_preview(res, tpl), ensure_ascii=False, default=str))
    _write_atomic(d / 'result.json', res.model_dump_json())


@contextmanager
def job_lock(d: Path):
    """One writer per job at a time, also across processes / containers sharing the volume."""
    with open(d / '.lock', 'w') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


SPLIT_HINT = 'Hãy tách sao kê thành nhiều tệp nhỏ hơn rồi tải lên lại.'


def friendly_error(e: Exception) -> str:
    """What the user sees when a statement cannot be processed (the traceback goes to the log)."""
    msg, kind = str(e), type(e).__name__.lower()
    low = msg.lower()
    if 'password' in low or 'incorrect' in low:
        return 'PDF có mật khẩu: nhập đúng mật khẩu của tệp rồi tải lên lại.'
    if isinstance(e, MemoryError):
        return 'Máy chủ không đủ bộ nhớ cho tệp này. ' + SPLIT_HINT
    if 'pdf' in kind or 'psexception' in kind or '/root' in low or 'failed to load document' in low:
        return 'Tệp PDF bị hỏng hoặc không mở được. Hãy tải lại tệp từ ngân hàng rồi thử lại.'
    if isinstance(e, (ValueError, FileNotFoundError)) and msg:
        return msg                                   # raised on purpose with a message for the user
    return 'Không xử lý được tệp này. Nếu lặp lại, hãy báo cho quản trị viên kèm tên tệp.'
