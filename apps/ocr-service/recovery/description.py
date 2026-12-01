"""Description text: combine two engines.

PP-OCR reads characters well but often drops spaces ("Longgaphethai");
Tesseract keeps word spacing but confuses i/l more. We keep PP-OCR's
characters and take word boundaries from Tesseract via sequence alignment.
A small i/l correction then uses word frequencies learned from the same
document (never a fixed dictionary, so names are not "corrected").
"""
import collections
import difflib
import re


def clean_tesseract(text):
    out = []
    for ln in text.split('\n'):
        ln = ln.replace('|', ' ')
        ln = re.sub(r'^[\]\[\(\)\{\}!il:;.,\s_—~\'"`]+(?=[A-Z0-9])', '', ln.strip())
        ln = re.sub(r'\s+[\]\[\(\)\{\}!|il:;_—~\'"`\s]+$', '', ln)
        if len(re.sub(r'[^A-Za-z0-9]', '', ln)) >= 3:
            out.append(ln.strip())
    return ' '.join(out)


def fuse(primary, tess):
    """Characters from `primary`, word spacing from `tess`."""
    if not tess:
        return primary
    if not primary:
        return tess
    p_ns = primary.replace(' ', '')
    t_ns, t_space = [], set()
    for ch in tess:
        if ch == ' ':
            t_space.add(len(t_ns))
        else:
            t_ns.append(ch)
    t_ns = ''.join(t_ns)
    sm = difflib.SequenceMatcher(None, t_ns, p_ns, autojunk=False)
    if sm.ratio() < 0.6:   # engines disagree too much: keep the longer reading
        return tess if len(t_ns) > len(p_ns) * 1.2 else primary
    spaces = set()
    k = 0
    for ch in primary:
        if ch == ' ':
            spaces.add(k)
        else:
            k += 1
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == 'equal' or (tag == 'replace' and i2 - i1 == j2 - j1):
            for dd in range(i2 - i1):
                if i1 + dd in t_space:
                    spaces.add(j1 + dd)
        elif tag in ('replace', 'delete') and i1 in t_space:
            spaces.add(j1)
    # Tesseract's spaces only where they do not split one letter off a word ("T hu", "ph i", "M UAHANG": the
    # crop's edge or a faint stroke); the first reading's own spaces always stay
    own = set()
    k = 0
    for ch in primary:
        if ch == ' ':
            own.add(k)
        else:
            k += 1
    for s_ in sorted(spaces - own):
        left = max([x for x in spaces if x < s_], default=0)
        right = min([x for x in spaces if x > s_], default=len(p_ns))
        if (s_ - left == 1 and p_ns[left].isalpha()) or (right - s_ == 1 and p_ns[s_].isalpha()):
            spaces.discard(s_)
    out = []
    for j, ch in enumerate(p_ns):
        if j in spaces and j > 0:
            out.append(' ')
        out.append(ch)
    return re.sub(r'\s+', ' ', ''.join(out)).strip()


CONFUSIONS = [('l', 'i'), ('i', 'l'), ('j', 'i'), ('I', 'l'), ('1', 'l'), ('l', 'I')]


def build_lexicon(texts):
    c = collections.Counter()
    for t in texts:
        c.update(t.split())
    return c


def lexicon_fix(text, lex, min_count=15, ratio=8):
    """Replace a token by a 1-character i/l variant that is far more frequent in this document."""
    out = []
    for tok in text.split(' '):
        best = tok
        if re.search(r'[liIj1]', tok):
            for a, b in CONFUSIONS:
                for pos in [m.start() for m in re.finditer(re.escape(a), tok)]:
                    alt = tok[:pos] + b + tok[pos + 1:]
                    if lex[alt] >= min_count and lex[alt] >= ratio * max(lex[tok], 1) and lex[alt] > lex[best]:
                        best = alt
        out.append(best)
    return ' '.join(out)
