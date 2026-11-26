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

    def rotation(self, gray, min_confidence=2.0):
        """Degrees to turn a page clockwise so that its text is upright (0, 90, 180, 270): a page scanned
        sideways or upside down. 0 when unsure or when Tesseract's orientation data is not installed."""
        small = cv2.resize(gray, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)   # ~150 DPI is enough
        fd, name = tempfile.mkstemp(suffix='.png')
        os.close(fd)
        try:
            cv2.imwrite(name, small)
            out = subprocess.run([self.cmd, name, '-', '--psm', '0'], capture_output=True, text=True, timeout=60).stdout
        except Exception:
            return 0
        finally:
            os.unlink(name)
        info = {k.strip(): v.strip() for k, _, v in (line.partition(':') for line in out.splitlines())}
        try:
            turn, conf = int(info['Rotate']), float(info['Orientation confidence'])
        except (KeyError, ValueError):
            return 0
        return turn if turn in (90, 180, 270) and conf >= min_confidence else 0
