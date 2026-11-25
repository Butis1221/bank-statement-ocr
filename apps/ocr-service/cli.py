"""Command line: convert one statement.

    python cli.py convert saoke.pdf -o saoke.xlsx [--password ...] [--bank sacombank] [--json out.json]

Exit code 0 = every check passed, 2 = finished but some cells need human review, 1 = error.
"""
import argparse
import logging
import sys
import tempfile
import time
from pathlib import Path

from config import settings
from exporters.excel import export
from pipeline import Pipeline


def main(argv=None):
    ap = argparse.ArgumentParser(description='Sao kê ngân hàng PDF → Excel')
    sub = ap.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('convert')
    c.add_argument('pdf')
    c.add_argument('-o', '--output', help='đường dẫn .xlsx (mặc định: cạnh tệp PDF)')
    c.add_argument('--json', help='ghi kết quả chuẩn hoá ra JSON')
    c.add_argument('--password')
    c.add_argument('--bank', help='bỏ qua tự nhận diện, ví dụ: sacombank')
    c.add_argument('--work-dir', help='thư mục lưu ảnh trang, OCR cache và ảnh cắt (mặc định: thư mục tạm)')
    c.add_argument('--engine', choices=['auto', 'paddle', 'rapid'], default=None)
    c.add_argument('-v', '--verbose', action='store_true')
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO if a.verbose else logging.WARNING)
    if a.engine:
        settings.ocr_engine = a.engine

    pdf = Path(a.pdf)
    out = Path(a.output) if a.output else pdf.with_suffix('.xlsx')
    work = Path(a.work_dir) if a.work_dir else Path(tempfile.mkdtemp(prefix='pdf2xlsx_'))

    def progress(stage, frac, msg=''):
        print(f'\r[{time.strftime("%H:%M:%S")}] {stage:<9} {msg:<40}', end='', file=sys.stderr, flush=True)

    try:
        res = Pipeline(settings, progress).run(pdf, work, password=a.password, bank=a.bank)
    except Exception as e:
        print(f'\nLỗi: {e}', file=sys.stderr)
        return 1
    print(file=sys.stderr)
    export(res, out, work / 'crops')
    if a.json:
        Path(a.json).write_text(res.model_dump_json(indent=1), encoding='utf-8')

    print(f'{res.bank} · {res.pages} trang · {len(res.transactions)} giao dịch · {res.engine} · {res.timings.get("total")}s')
    for chk in res.reconciliation.checks:
        print(f'  [{"ĐẠT " if chk.ok else "CHƯA"}] {chk.name}: {chk.detail}')
    print(f'Excel: {out}')
    print(f'Ảnh trang / ảnh cắt: {work}')
    return 0 if all(c.ok for c in res.reconciliation.checks) else 2


if __name__ == '__main__':
    sys.exit(main())
