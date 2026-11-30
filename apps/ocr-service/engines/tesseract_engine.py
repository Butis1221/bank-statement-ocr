"""Tesseract engine (second opinion): used per cell, with column-specific settings."""
import os
import subprocess
import tempfile

import cv2

DIGITS = '0123456789,.'
TXN_CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-'
DATE_CHARS = '0123456789/|'


class TesseractEngine:
    name = 'tesseract'

    def __init__(self, cmd='tesseract', lang='eng'):
        self.cmd = cmd
        self.lang = lang

    def available(self):
        try:
            subprocess.run([self.cmd, '--version'], capture_output=True, check=True)
            return True
        except Exception:
            return False

    def read(self, gray, psm=7, whitelist=None, lang=None):
        """psm 7 = single line (numbers, ids); psm 6 = block (multi-line descriptions)."""
        padded = cv2.copyMakeBorder(gray, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
        fd, name = tempfile.mkstemp(suffix='.png')
        os.close(fd)
        try:
            cv2.imwrite(name, padded)
            args = [self.cmd, name, '-', '-l', lang or self.lang, '--psm', str(psm)]
            if whitelist:
                args += ['-c', f'tessedit_char_whitelist={whitelist}']
            out = subprocess.run(args, capture_output=True, text=True, timeout=60).stdout
        finally:
            os.unlink(name)
        return out.strip()

    def _osd(self, gray):
        """(degrees to turn clockwise, confidence) from Tesseract's orientation detection; (0, 0.0) if unknown."""
        small = cv2.resize(gray, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)   # ~150 DPI is enough
        fd, name = tempfile.mkstemp(suffix='.png')
        os.close(fd)
        try:
            cv2.imwrite(name, small)
            out = subprocess.run([self.cmd, name, '-', '--psm', '0', '--dpi', '150'], capture_output=True, text=True,
                                 timeout=60).stdout
        except Exception:
            return 0, 0.0
        finally:
            os.unlink(name)
        info = {k.strip(): v.strip() for k, _, v in (line.partition(':') for line in out.splitlines())}
        try:
            return int(info['Rotate']), float(info['Orientation confidence'])
        except (KeyError, ValueError):
            return 0, 0.0

    def rotation(self, gray):
        """Degrees to turn a page clockwise so that its text is upright (0, 90, 180, 270): a page scanned
        sideways or upside down. Two questions with two different tools:
          - sideways? Text lines make the ink per pixel row jump up and down; on a sideways page it is the ink
            per pixel column that does. Plain geometry, no OCR, hard to fool;
          - which way up? Tesseract's orientation detection, asked about a page that is no longer sideways
            (it is far surer about upright / upside down than about left / right)."""
        if sideways(gray):
            turned = cv2.rotate(gray, cv2.ROTATE_90_CLOCKWISE)
            turn, conf = self._osd(turned)
            return 270 if turn == 180 and conf >= 1.0 else 90
        turn, conf = self._osd(gray)
        return 180 if turn == 180 and conf >= 2.0 else 0


def sideways(gray):
    """True when the text lines of a page run top to bottom instead of left to right: then the ink per pixel
    column jumps up and down (line, gap, line...) more than the ink per pixel row does. Measured on synthetic
    scans of seven layouts: the ratio is 0.3-0.6 upright and 1.6-3.4 sideways."""
    k = 600.0 / max(gray.shape[:2])
    small = cv2.resize(gray, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    _, ink = cv2.threshold(small, 0, 1, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    ink = ink.astype('float32')
    jump = lambda v: float(abs(v[1:] - v[:-1]).mean())
    # a photo is never quite straight, and a tilt of a degree smears the line pattern of a page with little
    # text: measure each direction at the small angle where its lines stand out most
    h, w = ink.shape
    across = along = 0.0
    for a in (-3.0, -1.5, 0.0, 1.5, 3.0):
        m = cv2.getRotationMatrix2D((w / 2, h / 2), a, 1.0)
        r = cv2.warpAffine(ink, m, (w, h)) if a else ink
        across = max(across, jump(r.mean(axis=1)))       # lines running left to right
        along = max(along, jump(r.mean(axis=0)))         # lines running top to bottom
    return along > 1.0 * across + 1e-6
