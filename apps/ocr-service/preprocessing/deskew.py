"""Page skew estimation from the table's vertical rules."""
import math

import cv2
import numpy as np


def straighten(gray, min_deg=0.3, max_angle=3.0):
    """Rotate the page upright by its table rules (by its text lines when it has none). Returns (image, info).
    A photo taken at an angle still has sloping rows afterwards: the column reader levels those from the
    positions of the text it read (column_table._level), which no stamp or shadow disturbs."""
    angle = estimate_skew(gray, max_angle)
    if abs(angle) < min_deg:
        return gray, {'rotate': 0.0}
    return deskew(gray, angle)[0], {'rotate': round(angle, 2)}


def estimate_skew(gray, max_angle=3.0):
    """Return skew angle in degrees (positive = rotated clockwise), 0.0 if unsure.

    Uses long vertical line segments (table column rules), which are reliable on
    bank statements and not disturbed by text or stamps.
    """
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    a = _rules_skew(bw, max_angle)
    return a if a is not None else _text_skew(bw, max_angle)


def _rules_skew(bw, max_angle):
    """Angle of the table's vertical rules (positive: they lean right going down), None without rules."""
    h, w = bw.shape
    vk = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(40, h // 40)))
    vert = cv2.morphologyEx(bw, cv2.MORPH_OPEN, vk)
    lines = cv2.HoughLinesP(vert, 1, np.pi / 1800, threshold=150, minLineLength=h // 12, maxLineGap=20)
    if lines is None:
        return None
    angles, weights = [], []
    # OpenCV 4 returns (N, 1, 4), OpenCV 5 returns (N, 4): normalise
    for x1, y1, x2, y2 in np.asarray(lines).reshape(-1, 4):
        dy, dx = (y2 - y1), (x2 - x1)
        if dy == 0:
            continue
        a = math.degrees(math.atan2(dx, dy))
        if a > 90:
            a -= 180
        if a < -90:
            a += 180
        if abs(a) <= max_angle:
            angles.append(a)
            weights.append(math.hypot(dx, dy))
    if len(angles) < 3:
        return None
    return float(np.average(angles, weights=weights))


def _text_skew(bw, max_angle):
    """No table rules (a photo, a table without lines): the angle at which the text lines are sharpest, i.e. the
    ink per pixel row is most uneven. 0.0 when the page is straight or no angle stands out."""
    h, w = bw.shape
    k = min(1.0, 1200.0 / max(h, w))
    small = cv2.resize(bw, None, fx=k, fy=k, interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    sh, sw = small.shape
    if small.mean() < 0.002:
        return 0.0

    def sharpness(a):
        m = cv2.getRotationMatrix2D((sw / 2, sh / 2), a, 1.0)
        rows = cv2.warpAffine(small, m, (sw, sh)).sum(axis=1)
        return float(np.var(rows))

    base = sharpness(0.0)
    coarse = max(np.arange(-max_angle, max_angle + 0.01, 0.25), key=sharpness)
    best = max(np.arange(coarse - 0.25, coarse + 0.26, 0.05), key=sharpness)
    if sharpness(best) < 1.03 * base:
        return 0.0
    return float(-best)                              # rotating by `best` straightens it: it leans the other way


def deskew(gray, angle):
    """Rotate so vertical rules become vertical. Returns (image, matrix)."""
    h, w = gray.shape
    m = cv2.getRotationMatrix2D((w / 2, h / 2), -angle, 1.0)
    out = cv2.warpAffine(gray, m, (w, h), flags=cv2.INTER_CUBIC, borderValue=255)
    return out, m
