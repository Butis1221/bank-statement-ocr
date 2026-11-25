"""PDF -> page images with pypdfium2 (Apache-2.0/BSD, avoids PyMuPDF's AGPL)."""
import numpy as np
import pypdfium2 as pdfium


def open_pdf(path, password=None):
    return pdfium.PdfDocument(str(path), password=password)


def render_page(doc, index, dpi=300):
    """Render one page to a grayscale uint8 array."""
    page = doc[index]
    bitmap = page.render(scale=dpi / 72, grayscale=True)
    img = bitmap.to_numpy()
    if img.ndim == 3:
        img = img[..., 0]
    return np.ascontiguousarray(img)
