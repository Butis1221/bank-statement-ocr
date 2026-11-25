"""Engine selection: PaddleOCR (primary) -> RapidOCR (same PP-OCR models, ONNX) fallback."""
import logging

from .tesseract_engine import TesseractEngine  # noqa: F401

log = logging.getLogger(__name__)
_primary = None


def get_primary_engine(settings):
    global _primary
    if _primary is not None:
        return _primary
    choice = settings.ocr_engine
    errors = []
    if choice in ('auto', 'paddle'):
        try:
            from .paddle_engine import PaddleEngine
            _primary = PaddleEngine(settings.paddle_det_model, settings.paddle_rec_model)
            return _primary
        except Exception as e:  # not installed, or models not downloadable
            errors.append(f'paddle: {e}')
            if choice == 'paddle':
                raise
            log.warning('PaddleOCR unavailable (%s); falling back to RapidOCR', str(e)[:200])
    if choice in ('auto', 'rapid'):
        from .rapid_engine import RapidEngine
        _primary = RapidEngine(settings.ocr_max_side, settings.ocr_threads)
        return _primary
    raise RuntimeError(f'No OCR engine available: {errors}')


def page_engine(settings):
    """An engine for one page-OCR thread: RapidOCR gets its own instance per thread (its sessions keep
    per-call state); other engines are shared."""
    primary = get_primary_engine(settings)
    from .rapid_engine import RapidEngine
    if isinstance(primary, RapidEngine):
        return RapidEngine(settings.ocr_max_side, settings.ocr_threads)
    return primary


def get_tesseract(settings):
    return TesseractEngine(settings.tesseract_cmd, settings.tesseract_lang)
