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
    # the job queue (table `jobs`, created by the Go API). Empty -> no queue workers (tests, CLI)
    database_url: str = field(default_factory=lambda: _env('DATABASE_URL', ''))
    # statements processed at the same time in this process (each one uses OCR_WORKERS threads)
    ocr_jobs: int = field(default_factory=lambda: int(_env('OCR_JOBS', '1')))
    # RapidOCR shrinks a page to this many pixels (longest side) before text detection: lower = less
    # memory (2000: ~1 GB per A4 page at 300 DPI, 1280: ~0.6 GB), too low misses small print
    ocr_max_side: int = field(default_factory=lambda: int(_env('OCR_MAX_SIDE', '2000')))
    # 0 = refuse scanned pages at once (small servers: OCR needs ~0.6-1 GB per page and takes minutes on
    # a fraction of a CPU); text-layer PDFs still work
    allow_scan: bool = field(default_factory=lambda: _env('OCR_ALLOW_SCAN', '1') != '0')
    # 1 = a statement with scanned pages that this worker may not OCR (OCR_ALLOW_SCAN=0) goes back to the
    # queue for a scan-capable worker (e.g. one running on a stronger machine) instead of failing
    scan_handoff: bool = field(default_factory=lambda: _env('OCR_SCAN_HANDOFF', '0') == '1')
    # give a faster remote worker this many seconds to take a new job before this worker does
    # (only while a remote worker answered a wake-up in the last 10 minutes). 0 = take jobs at once
    queue_defer: float = field(default_factory=lambda: float(_env('QUEUE_DEFER_SECONDS', '0')))
    # scanned pages OCR'd at the same time (each needs ~0.6-1 GB). 1 = one page after the other
    page_workers: int = field(default_factory=lambda: int(_env('OCR_PAGE_WORKERS', '1')))
    # ONNX Runtime threads per OCR call; 0 = library default (all cores). With OCR_WORKERS pages in
    # parallel, cores / OCR_WORKERS avoids oversubscribing the CPU
    ocr_threads: int = field(default_factory=lambda: int(_env('OCR_THREADS', '0')))
    # a job whose process (and its Tesseract children) uses more memory than this is stopped and fails
    # with a clear message instead of the server running out of memory. 0 = no limit.
    ocr_max_rss_mb: int = field(default_factory=lambda: int(_env('OCR_MAX_RSS_MB', '0')))
    # a job running longer than this (seconds) is stopped. 0 = no limit.
    ocr_job_timeout: int = field(default_factory=lambda: int(_env('OCR_JOB_TIMEOUT', '3600')))
    # shared secret for /internal/* (sent by the Go API in X-Internal-Token); empty -> not checked
    internal_token: str = field(default_factory=lambda: _env('INTERNAL_TOKEN', ''))


settings = Settings()
