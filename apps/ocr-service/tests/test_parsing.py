from datetime import date

from engines.base import make_box
from parsers.banks.sacombank import SacombankAdapter
from parsers.table_parser import norm_amount, split_boxes
from recovery.description import build_lexicon, fuse, lexicon_fix


def test_norm_amount():
    assert norm_amount('300,000,000') == (300000000, '300,000,000', True)
    assert norm_amount('8.450.000') == (8450000, '8,450,000', True)       # dots read instead of commas
    assert norm_amount('237,841,77')[2] is False                          # lost digit -> flagged
    assert norm_amount('·160,931,170')[0] == 160931170                    # scan speck
    assert norm_amount('Long ga') is None


def test_split_merged_row_box():
    b = make_box(213, 200, 1587, 250, '808/07/2026|08/07/2026|FT261893CX0F |Cui dot lo hoi ngay 2/5/2026', 0.96)
    parts = [p['text'] for p in split_boxes([b], SacombankAdapter())]
    assert parts[0] == '808/07/2026|08/07/2026'
    assert parts[1] == 'FT261893CX0F'
    assert parts[2].startswith('Cui dot lo hoi')


def test_sacombank_txn_id_encodes_date():
    a = SacombankAdapter()
    assert a.txn_id_date_ok('FT26182KQZ9T', date(2026, 7, 1), date(2026, 7, 1)) is True
    assert a.txn_id_date_ok('FT26183KQZ9T', date(2026, 7, 1), date(2026, 7, 1)) is False
    assert a.txn_id_date_ok('060324608071-20260930', date(2026, 10, 1), date(2026, 9, 30)) is True


def test_fuse_takes_spacing_from_tesseract_and_chars_from_primary():
    primary = 'Longgaphethai 23/6/2026VoAnhTuCKN808345-'
    tess = 'Long ga phe thal 23/6/2026 Vo Anh Tu CKN 808345-'
    assert fuse(primary, tess) == 'Long ga phe thai 23/6/2026 Vo Anh Tu CKN 808345-'


def test_lexicon_fix_only_frequent_variants():
    lex = build_lexicon(['Long ga phe thai'] * 40 + ['Nguyen thi Hoal'])
    assert lexicon_fix('Long ga phe thal', lex) == 'Long ga phe thai'
    assert lexicon_fix('Nguyen thi Hoal', lex) == 'Nguyen thi Hoal'       # names are not guessed
