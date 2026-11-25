"""Page skew estimation from the table's vertical rules."""
import math

import cv2
import numpy as np


def estimate_skew(gray, max_angle=3.0):
    """Return skew angle in degrees (positive = rotated clockwise), 0.0 if unsure.

    Uses long vertical line segments (table column rules), which are reliable on
    bank statements and not disturbed by text or stamps.
    """
    h, w = gray.shape
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    vk = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(40, h // 40)))
    vert = cv2.morphologyEx(bw, cv2.MORPH_OPEN, vk)
    lines = cv2.HoughLinesP(vert, 1, np.pi / 1800, threshold=150, minLineLength=h // 12, maxLineGap=20)
    if lines is None:
        return 0.0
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
        return 0.0
    return float(np.average(angles, weights=weights))


def deskew(gray, angle):
    """Rotate so vertical rules become vertical. Returns (image, matrix)."""
    h, w = gray.shape
    m = cv2.getRotationMatrix2D((w / 2, h / 2), -angle, 1.0)
    out = cv2.warpAffine(gray, m, (w, h), flags=cv2.INTER_CUBIC, borderValue=255)
    return out, m
