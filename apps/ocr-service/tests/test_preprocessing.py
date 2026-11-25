"""Image preprocessing must work across OpenCV versions (4.x and 5.x return different shapes)."""
import cv2
import numpy as np

from preprocessing.deskew import deskew, estimate_skew
from preprocessing.denoise import enhance_variants


def ruled_page(angle):
    img = np.full((1400, 1000), 255, np.uint8)
    for x in range(100, 1000, 150):                       # table column rules
        cv2.line(img, (x, 50), (x, 1350), 0, 3)
    for y in range(80, 1350, 60):                         # some text-like blobs
        cv2.putText(img, '01/07/2026  8,450,000', (120, y), cv2.FONT_HERSHEY_SIMPLEX, 0.8, 0, 2)
    m = cv2.getRotationMatrix2D((500, 700), -angle, 1.0)
    return cv2.warpAffine(img, m, (1000, 1400), borderValue=255)


def test_estimate_and_correct_skew():
    for angle in (0.0, 0.7, -0.6):
        img = ruled_page(angle)
        est = estimate_skew(img)
        assert abs(abs(est) - abs(angle)) < 0.15, (angle, est)
        fixed, _ = deskew(img, est)
        assert abs(estimate_skew(fixed)) < 0.15


def test_blank_page_has_no_skew():
    assert estimate_skew(np.full((800, 600), 255, np.uint8)) == 0.0


def test_enhance_variants_shapes():
    cell = ruled_page(0)[100:160, 100:400]
    out = enhance_variants(cell)
    assert [n for n, _ in out] == ['up2', 'otsu', 'novline', 'median']
    assert all(im.shape == (120, 600) for _, im in out)
