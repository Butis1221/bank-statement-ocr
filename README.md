# pdf-to-excel — Sao kê ngân hàng PDF → Excel (Zero LLM API Cost)

Chuyển sao kê ngân hàng (PDF văn bản hoặc PDF scan) sang Excel, **tự kiểm tra số dư** và đánh dấu
những ô không xác minh được để người dùng đối chiếu với ảnh gốc. Không dùng API AI trả phí:
toàn bộ OCR và kiểm tra chạy trên máy chủ của bạn.

**Template output**: tải lên một file Excel output mẫu (.xls/.xlsx, ví dụ file import phần mềm kế toán),
chọn cột nào lấy *Ngày* (ưu tiên ngày hiệu lực) / *Diễn giải* / *Số tiền*… Lần sau chọn template đó và tải PDF
mới lên là ra đúng định dạng ấy — cùng đuôi file, cùng dòng tiêu đề, cùng vị trí cột. Output có 2 sheet:
sheet dữ liệu theo template và sheet **Cần kiểm tra** (ô chưa xác minh + ảnh cắt từ bản gốc).

Phạm vi: Phase 1–4 của plan + backend một service FastAPI (template lưu trong Postgres/Supabase).
NestJS, queue, user/billing chưa làm.

```
Upload PDF
  └─ Document Analyzer (từng trang)
       ├─ có lớp văn bản → pdfplumber (không OCR)
       └─ scan → pypdfium2 render 300 DPI → deskew (OpenCV) → PaddleOCR / RapidOCR
  └─ Table Reconstruction (bank adapter: Sacombank)
  └─ Financial Validation Engine
       ├─ hợp lệ ───────────────────────────────────────────────┐
       └─ không hợp lệ → cắt ô → tăng cường ảnh → đọc lại 2 engine │
                         → chọn ứng viên khớp công thức số dư      │
                         → vẫn không được → người dùng xác nhận    │
  └─ Excel Export (công thức tự kiểm tra + sheet ảnh gốc ô cần xem) ┘
Chi phí LLM API: $0
```

## Cấu trúc

```
pdf-to-excel/
├── apps/ocr-service/
│   ├── main.py                 FastAPI: API nội bộ + giao diện review
│   ├── cli.py                  chạy một file từ dòng lệnh
│   ├── pipeline.py             điều phối toàn bộ luồng + áp dụng chỉnh sửa của người dùng
│   ├── config.py, models.py    cấu hình (env) và cấu trúc dữ liệu chuẩn (Pydantic)
│   ├── engines/                paddle_engine.py (PP-OCRv6), rapid_engine.py (PP-OCR ONNX), tesseract_engine.py
│   ├── preprocessing/          render.py, deskew.py, denoise.py
│   ├── parsers/                pdf_parser.py, table_parser.py, ruled_table.py, header.py, banks/{base,sacombank,bidv}.py
│   ├── validators/             balance.py, transaction.py, reconciliation.py
│   ├── recovery/               reocr.py (đọc lại từng ô), description.py (ghép 2 engine cho diễn giải)
│   ├── exporters/excel.py
│   ├── review/                 index.html, review.html, static/
│   └── tests/
├── docker-compose.yml
└── README.md
```

## Chạy

### Bản dùng thử: Hugging Face Spaces (PRO) + Supabase (miễn phí)
0. Hugging Face hiện yêu cầu gói **PRO** để tạo Space Docker (từ 07/2026).
1. **Supabase**: tạo project → *Connect* → copy chuỗi **Session pooler** (`postgresql://postgres.xxx:[MẬT KHẨU]@aws-…pooler.supabase.com:5432/postgres`).
2. **Hugging Face**: tạo Space *Docker / Blank / Private* → *Settings → Variables and secrets* → secret `DATABASE_URL` = chuỗi trên.
3. **Hugging Face → Settings → Access Tokens**: tạo token quyền *Write*.
4. **GitHub repo → Settings → Secrets and variables → Actions**: secret `HF_TOKEN` = token trên; (tuỳ chọn) variable `HF_SPACE` = `<user-hf>/<tên-space>`, mặc định `Jayson1221/sao-ke-pdf-excel`.
5. Push lên `main` (hoặc *Actions → Deploy to Hugging Face Space → Run workflow*): Action đẩy `apps/ocr-service` sang Space, Space tự build.

Space free: 2 vCPU / 16 GB RAM, ngủ sau 48 giờ không dùng (mở lại tự chạy, mất ~1 phút). Ổ đĩa của Space bị xoá
khi khởi động lại → tệp sao kê đã xử lý mất (đúng ý: tự xoá), template vẫn còn vì nằm trong Supabase.

### Docker
```bash
docker compose up --build            # http://localhost:8000
# thêm PaddleOCR PP-OCRv6: đặt WITH_PADDLE: "1" trong docker-compose.yml
```

### Máy cá nhân (Python 3.12, đã có Tesseract: `brew install tesseract tesseract-lang`)
```bash
cd apps/ocr-service
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt            # + requirements-paddle.txt nếu muốn PaddleOCR
uvicorn main:app --reload                      # giao diện: http://localhost:8000
python cli.py convert ~/Downloads/saoke.pdf -o saoke.xlsx --work-dir /tmp/saoke
```
CLI trả mã thoát `0` khi mọi kiểm tra đạt, `2` khi còn ô cần người kiểm tra, `1` khi lỗi.

### API
| Method | Path | |
|---|---|---|
| POST | `/api/jobs` | form-data `file` (+ `password`, `bank`) → `{id}` |
| GET | `/api/jobs/{id}` | trạng thái, tiến độ, tóm tắt kiểm tra |
| GET | `/api/jobs/{id}/result` | JSON chuẩn hoá (`StatementResult`) |
| GET | `/api/jobs/{id}/excel` | tải file Excel |
| POST | `/api/jobs/{id}/corrections` | `{"corrections":[{"stt":13,"cell":"balance","value":"237841770"}]}` |
| GET | `/api/jobs/{id}/crops/{stt}_{cell}.png`, `/api/jobs/{id}/pages/{n}` | ảnh cắt / ảnh trang |
| DELETE | `/api/jobs/{id}` | xoá dữ liệu |
| GET/POST | `/api/templates` | danh sách / tạo template (form-data `file`, `name`, `mapping` JSON) |
| POST | `/api/templates/inspect` | đọc file mẫu: sheet, dòng tiêu đề, cột, gợi ý mapping |
| PUT/DELETE | `/api/templates/{id}` | sửa tên/mapping, xoá |
| GET | `/api/jobs/{id}/output`, `/api/jobs/{id}/preview` | file output theo template / dữ liệu xem trên web |
| GET | `/` | giao diện web (Chuyển đổi · Template) |

### Cấu hình (biến môi trường)
`OCR_ENGINE` (`auto`|`paddle`|`rapid`), `PADDLE_DET_MODEL`/`PADDLE_REC_MODEL` (mặc định PP-OCRv6 medium),
`TESSERACT_LANG` (`eng`; `vie+eng` cho sao kê có dấu), `RENDER_DPI` (300), `FUSE_DESCRIPTIONS` (1),
`OCR_WORKERS` (3), `DATA_DIR`, `JOB_TTL_HOURS` (24 — tự xoá tài liệu), `MAX_UPLOAD_MB` (50),
`DATABASE_URL` (Postgres cho template; trống = SQLite), `APP_PASSWORD` (mật khẩu trang, user `admin`; trống = không đặt).

## Nguyên tắc kiểm tra (validators/)

1. **Số dư từng dòng**: `Số dư_i = Số dư_{i−1} + Gửi_i − Rút_i`.
2–4. **Tổng rút, tổng gửi, số dư cuối kỳ** so với số in cuối sao kê.
5. **Toàn vẹn**: ngày hợp lệ, trong kỳ, không giảm; STT; Số GD trùng; mã ngày trong Số GD
   (Sacombank: `FT26182…` = năm 26, ngày thứ 182 phải khớp Ngày GD/HL).

Khi một dòng sai, `validators/balance.py` xử lý theo thứ tự, **không bao giờ âm thầm sửa số cho khớp**:
1. **Đọc lại lần 2** ô số tiền/số dư (4 biến thể ảnh × 2 engine). Chỉ nhận giá trị khớp công thức → trạng thái `FIXED` (ô tô vàng).
2. **Bắc cầu**: con dấu che nhiều số dư liên tiếp nhưng số tiền đọc rõ → mang số dư qua đoạn đó,
   chỉ nhận khi khép kín chính xác với số dư đọc rõ ở cuối đoạn → `REVIEW` (ô tô cam, giá trị là *đề xuất*).
3. **Số tiền sai, số dư được dòng sau xác nhận** → đề xuất số tiền = chênh lệch số dư → `REVIEW`.
4. Không xác minh được → `REVIEW`, không đề xuất, người dùng nhập.

Số dư khớp **không** chứng minh Số GD / diễn giải đúng (các trường này không có tổng kiểm tra) —
xem tiêu chí ký tự bên dưới.

## Ngân hàng hỗ trợ
| Ngân hàng | Dạng PDF | Cách đọc bảng (`strategy`) |
|---|---|---|
| Sacombank | scan (OCR) và PDF văn bản | `anchors`: dò dòng theo ngày / Số GD / giờ, cột theo nội dung (trang không có đường kẻ ngang) |
| BIDV | PDF văn bản | `ruled`: bảng có đường kẻ, đọc từng ô trực tiếp (`parsers/ruled_table.py`) |
| Ngân hàng khác | PDF văn bản có bảng kẻ | `generic`: tự nhận cột theo tên tiêu đề (Ngày GD / Ngày HL / Nợ / Có / Số dư / Diễn giải, Việt hoặc Anh) |

## Thêm ngân hàng mới
Tạo `parsers/banks/<bank>.py` kế thừa `BankAdapter`, đăng ký trong `parsers/banks/__init__.py`:
- `detect()` nhận diện từ chữ trang 1; `export_columns` = các cột Excel đúng như sao kê của ngân hàng;
- bảng không kẻ → `strategy = 'anchors'` + regex nhãn, mẫu Số GD, vị trí cột so với cột Số dư;
- bảng có kẻ (PDF văn bản) → `strategy = 'ruled'` + `parse_ruled()` ánh xạ tiêu đề cột (xem `bidv.py`).
Validator, exporter và giao diện không cần sửa.

## Tests & nghiệm thu
```bash
cd apps/ocr-service
pytest                                   # unit + PDF văn bản tổng hợp + API
SACOMBANK_PDF=/path/Sacombank_Q3.26.pdf SACOMBANK_WORK=/tmp/sacom pytest tests/test_acceptance_sacombank.py -s
BIDV_PDF=/path/Q1.2026_VND.pdf BIDV_TRUTH_XLSX=/path/Q1.2026_VND.xlsx pytest tests/test_acceptance_bidv.py -s
```
Sao kê thật chứa dữ liệu cá nhân nên **không** nằm trong repo; `tests/fixtures/make_statement.py`
sinh sao kê giả cùng bố cục để test. Thêm `tests/fixtures/sacombank_groundtruth.csv` (đã kiểm tra tay)
để bật tiêu chí "100% số tiền so với ảnh gốc" và "≥ 99% ký tự".

### Kết quả trên BIDV Q1/2026 (PDF văn bản, 4 trang) — so với file Excel do BIDV xuất
| Chỉ số | Kết quả |
|---|---|
| Giao dịch | 73/73, không thiếu/thừa |
| 10 cột dữ liệu × 73 dòng (ngày+giờ, ngày HL, mã GD, nợ, có, số dư, số CT, mã GDV, mã CN, diễn giải) | 730/730 ô khớp |
| Diễn giải khớp tuyệt đối từng ký tự | 68/73 — 5 dòng chỉ khác số dấu cách liên tiếp (Excel gốc có ~100 dấu cách, PDF hiển thị thành xuống dòng) |
| Số dư đầu/cuối kỳ, tổng nợ/có | khớp |
| Thời gian | ~2 giây |
Các cột Tài khoản/Tên/Ngân hàng đối ứng, Số tham chiếu có trong Excel của BIDV nhưng **không in trên PDF** nên không trích xuất được.

### Kết quả trên Sacombank Q3/2026 (27 trang scan, RapidOCR PP-OCRv4 + Tesseract, 2 vCPU)
| Chỉ số | Mục tiêu | Kết quả |
|---|---|---|
| Số giao dịch trích xuất | 844/844 | 844/844 |
| Bỏ sót / trùng | 0 / 0 | 0 / 0 |
| Số dư liên tiếp khớp | 100% | 844/844 |
| Tổng rút / gửi / số dư cuối khớp | 100% | 12,376,043,345 / 12,480,072,214 / 189,610,639 — khớp |
| Ô cần người xem | — | 7 ô số dư bị con dấu che (có đề xuất + ảnh gốc) |
| Thời gian | — | ~9 phút (OCR ~11 s/trang trên CPU) |

## Hạn chế đã biết
- PaddleOCR (PP-OCRv6) đã được tích hợp nhưng **chưa benchmark** trên file này (môi trường dựng
  không tải được model của Baidu); kết quả trên đo bằng RapidOCR — cùng họ model PP-OCR, bản v4.
  Bước tiếp theo: chạy `--engine paddle` và so sánh.
- Tên chủ tài khoản ở header bị con dấu che nên đọc sai; Số tài khoản được lấy lại từ dòng trả lãi.
- Độ chính xác Số GD/diễn giải chưa đo được vì chưa có ground truth kiểm tra tay.
- Mới có adapter Sacombank và BIDV (BIDV: chỉ PDF văn bản, chưa hỗ trợ bản scan). Ngân hàng khác cần file mẫu để viết adapter.
