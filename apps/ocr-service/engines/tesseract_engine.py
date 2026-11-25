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
