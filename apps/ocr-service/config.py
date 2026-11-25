"""Runtime settings, read from environment variables."""
import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(name, default):
    return os.environ.get(name, default)


@dataclass
class Settings:
    # OCR engine: "auto" tries PaddleOCR first, then RapidOCR (PP-OCR models in ONNX)
    ocr_engine: str = field(default_factory=lambda: _env('OCR_ENGINE', 'auto'))
    paddle_det_model: str = field(default_factory=lambda: _env('PADDLE_DET_MODEL', 'PP-OCRv6_medium_det'))
    paddle_rec_model: str = field(default_factory=lambda: _env('PADDLE_REC_MODEL', 'PP-OCRv6_medium_rec'))
    # Tesseract is the second engine (cross-check and re-read of failed cells)
    tesseract_cmd: str = field(default_factory=lambda: _env('TESSERACT_CMD', 'tesseract'))
    tesseract_lang: str = field(default_factory=lambda: _env('TESSERACT_LANG', 'eng'))
    render_dpi: int = field(default_factory=lambda: int(_env('RENDER_DPI', '300')))
    # fuse Tesseract word spacing into descriptions (one extra Tesseract call per row)
    fuse_descriptions: bool = field(default_factory=lambda: _env('FUSE_DESCRIPTIONS', '1') == '1')
    workers: int = field(default_factory=lambda: int(_env('OCR_WORKERS', '3')))
    data_dir: Path = field(default_factory=lambda: Path(_env('DATA_DIR', './data')))
    # uploaded statements contain personal financial data: delete jobs after this many hours
    job_ttl_hours: float = field(default_factory=lambda: float(_env('JOB_TTL_HOURS', '24')))
    max_upload_mb: int = field(default_factory=lambda: int(_env('MAX_UPLOAD_MB', '50')))
    # templates: Postgres URL (Supabase "Session pooler" connection string); empty -> local SQLite
    database_url: str = field(default_factory=lambda: _env('DATABASE_URL', ''))
    # optional HTTP Basic password for the whole app (user "admin"); empty -> no password
    app_password: str = field(default_factory=lambda: _env('APP_PASSWORD', ''))


settings = Settings()
