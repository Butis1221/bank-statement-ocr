"""Image enhancement for re-reading single cells (second OCR pass)."""
import cv2


def upscale(img, f=2):
    return cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC)


def enhance_variants(cell):
    """Several renderings of one cell; each engine reads every variant.

    up2      plain 2x upscale
    otsu     binarised (removes grey scan noise)
    novline  binarised with table rules removed (rules touching digits confuse OCR)
    median   median-filtered (speckle noise)
    """
    up = upscale(cell)
    out = [('up2', up)]
    _, th = cv2.threshold(up, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    out.append(('otsu', th))
    inv = 255 - th
    vk = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(20, up.shape[0] // 2)))
    vlines = cv2.morphologyEx(inv, cv2.MORPH_OPEN, vk)
    out.append(('novline', 255 - cv2.subtract(inv, vlines)))
    out.append(('median', cv2.medianBlur(up, 3)))
    return out
