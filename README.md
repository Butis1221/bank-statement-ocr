# VERA — Verified Extraction & Reconciliation of Accounts

Sao kê ngân hàng PDF → Excel, khớp đến từng đồng (Zero LLM API Cost).

Chuyển sao kê ngân hàng (PDF văn bản hoặc PDF scan) sang Excel, **tự kiểm tra số dư** và đánh dấu
những ô không xác minh được để người dùng đối chiếu với ảnh gốc. Không dùng API AI trả phí:
toàn bộ OCR và kiểm tra chạy trên máy chủ của bạn.

**Template output**: tải lên một file Excel output mẫu (.xls/.xlsx, ví dụ file import phần mềm kế toán),
chọn cột nào lấy *Ngày* (ưu tiên ngày hiệu lực) / *Diễn giải* / *Số tiền*… Lần sau chọn template đó và tải PDF
mới lên là ra đúng định dạng ấy — cùng đuôi file, cùng dòng tiêu đề, cùng vị trí cột. Output có 2 sheet:
sheet dữ liệu theo template và sheet **Cần kiểm tra** (ô chưa xác minh + ảnh cắt từ bản gốc).

**Lịch sử**: kết quả của mỗi sao kê (giao dịch, kiểm tra số dư, template đã dùng) được lưu trong Postgres theo tài khoản,
nên người dùng mở lại, sửa ô và tải lại file output bất cứ lúc nào trong `HISTORY_DAYS`, kể cả sau khi máy chủ khởi động lại
và mất đĩa. Tệp PDF gốc bị xoá ngay khi xử lý xong; ảnh trang bị xoá sau `JOB_TTL_HOURS`.

Kiến trúc: **API bằng Go** (`apps/api`: trang web, đăng nhập Google, template, nhận tệp, hàng đợi job) +
**worker OCR bằng Python** (`apps/ocr-service`: pipeline bên dưới, chạy nhiều worker song song) + **Postgres**
(template và hàng đợi). Người dùng đăng nhập bằng Google; mỗi tài khoản chỉ thấy dữ liệu của mình. Billing chưa làm.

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
├── apps/api/                   Go: cổng vào duy nhất (không bao giờ chờ một lần chuyển đổi)
│   ├── main.go, app.go         server, các trang, /health, dọn job hết hạn, đưa job của worker chết về hàng đợi
│   ├── auth.go                 đăng nhập Google (OAuth code flow), cookie phiên có chữ ký, mật khẩu quản trị
│   ├── handlers.go             API template + job (tải lên ghi thẳng xuống đĩa, phân quyền theo tài khoản, giới hạn)
│   ├── store.go                Postgres: bảng output_templates và jobs (hàng đợi)
│   └── ocr.go                  gọi API nội bộ của worker (đọc file mẫu, áp dụng chỉnh sửa)
├── apps/web/                   giao diện: landing.html, app.html, privacy.html, terms.html, static/
├── apps/ocr-service/           Python: worker OCR (nội bộ, không mở ra ngoài)
│   ├── main.py                 vòng lặp lấy job từ hàng đợi + API nội bộ /internal/*
│   ├── jobqueue.py             nhận job bằng FOR UPDATE SKIP LOCKED, báo tiến độ, heartbeat
│   ├── pipeline.py             điều phối toàn bộ luồng + áp dụng chỉnh sửa của người dùng
│   ├── cli.py                  chạy một file từ dòng lệnh
│   ├── config.py, models.py    cấu hình (env) và cấu trúc dữ liệu chuẩn (Pydantic)
│   ├── engines/                paddle_engine.py (PP-OCRv6), rapid_engine.py (PP-OCR ONNX), tesseract_engine.py
│   ├── preprocessing/          render.py, deskew.py, denoise.py
│   ├── parsers/                pdf_parser.py, table_parser.py, ruled_table.py, header.py, banks/{base,sacombank,bidv,generic}.py
│   ├── validators/             balance.py, transaction.py, reconciliation.py
│   ├── recovery/               reocr.py (đọc lại từng ô), description.py (ghép 2 engine cho diễn giải)
│   ├── exporters/              excel.py, template_io.py (template output)
│   └── tests/
├── deploy/single/              Dockerfile một container (API + worker) cho host chỉ chạy được 1 container
├── scripts/                    run_local.sh, smoke_test.py (kiểm tra end-to-end), load_test.py (tải đồng thời)
├── docker-compose.yml          api + ocr-worker + db (+ tunnel)
└── DEPLOY_LOCAL.md             hướng dẫn chạy, đăng nhập Google, mở ra internet, dịch vụ miễn phí
```

## Chạy

Hướng dẫn đầy đủ từng bước: **[DEPLOY_LOCAL.md](DEPLOY_LOCAL.md)**.

```bash
cp .env.example .env                 # đặt APP_PASSWORD, POSTGRES_PASSWORD, INTERNAL_TOKEN
docker compose up -d --build         # http://localhost:8000
docker compose up -d --scale ocr-worker=3   # thêm worker khi nhiều người dùng cùng lúc
```
Một container duy nhất (API + worker, Postgres ngoài): `docker build -f deploy/single/Dockerfile -t saoke .`
Render free + Neon free (không cần thẻ): Blueprint `render.yaml`, xem [DEPLOY_LOCAL.md](DEPLOY_LOCAL.md) mục 10b. Bản scan được
OCR trên một máy mạnh hơn bằng `scripts/remote_worker.sh` (mục 10c).
Không Docker: `./scripts/run_local.sh` (cần Go 1.24+, Python 3.10–3.12, Tesseract, Postgres).

Chỉ chạy pipeline từ dòng lệnh, không cần API:
```bash
cd apps/ocr-service
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt            # + requirements-paddle.txt nếu muốn PaddleOCR
python cli.py convert ~/Downloads/saoke.pdf -o saoke.xlsx --work-dir /tmp/saoke
```
CLI trả mã thoát `0` khi mọi kiểm tra đạt, `2` khi còn ô cần người kiểm tra, `1` khi lỗi.

### API (do `apps/api` phục vụ; cần phiên đăng nhập Google hoặc HTTP Basic `admin` + `APP_PASSWORD`)
| Method | Path | |
|---|---|---|
| POST | `/api/jobs` | form-data `file` (+ `password`, `bank`, `template_id`) → `{id}`; 429 khi vượt `MAX_ACTIVE_JOBS` |
| GET | `/api/jobs` | lịch sử của tài khoản, mới nhất trước; `?limit=`, `?before=<created_at>` để xem thêm, `?q=` tìm theo tên tệp |
| GET | `/api/jobs/{id}` | trạng thái, tiến độ, vị trí trong hàng đợi (`queue_ahead`), tóm tắt kiểm tra |
| GET | `/api/jobs/{id}/result` | JSON chuẩn hoá (`StatementResult`) |
| POST | `/api/jobs/{id}/corrections` | `{"corrections":[{"stt":13,"cell":"balance","value":"237841770"}]}` |
| GET | `/api/jobs/{id}/crops/{stt}_{cell}.png`, `/api/jobs/{id}/pages/{n}` | ảnh cắt / ảnh trang |
| DELETE | `/api/jobs/{id}` | xoá dữ liệu |
| GET/POST | `/api/templates` | danh sách / tạo template (form-data `file`, `name`, `mapping` JSON) |
| POST | `/api/templates/inspect` | đọc file mẫu: sheet, dòng tiêu đề, cột, gợi ý mapping |
| PUT/DELETE | `/api/templates/{id}` | sửa tên/mapping, xoá |
| GET | `/api/jobs/{id}/output`, `/api/jobs/{id}/preview` | file output theo template / dữ liệu xem trên web |
| GET | `/` | trang giới thiệu (công khai) |
| GET | `/app` | giao diện web (Chuyển đổi · Template) — cần đăng nhập |
| GET | `/auth/google/login`, `/auth/google/callback`, `/auth/status`; POST `/auth/logout` | đăng nhập bằng Google |

### Cấu hình (biến môi trường)
`OCR_ENGINE` (`auto`|`paddle`|`rapid`), `PADDLE_DET_MODEL`/`PADDLE_REC_MODEL` (mặc định PP-OCRv6 medium),
`TESSERACT_LANG` (`eng`; `vie+eng` cho sao kê có dấu), `RENDER_DPI` (300), `FUSE_DESCRIPTIONS` (1),
`OCR_WORKERS` (3 luồng mỗi tệp), `OCR_JOBS` (1 tệp cùng lúc mỗi worker), `DATA_DIR`, `JOB_TTL_HOURS` (24 — tự xoá ảnh trang và file tạm),
`HISTORY_DAYS` (90 — kết quả nằm trong Lịch sử của tài khoản; 0 = đến khi người dùng xoá),
`MAX_UPLOAD_MB` (50), `MAX_ACTIVE_JOBS` (3 tệp đang chờ mỗi tài khoản), `MAX_QUEUE` (200), `INTERNAL_TOKEN` (khoá giữa API và worker),
`DATABASE_URL` (Postgres cho template và hàng đợi; bắt buộc), `APP_PASSWORD` (mật khẩu quản trị cho `/app` và API, user `admin`; trống = không đặt),
`GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` (đăng nhập bằng Google), `ALLOWED_EMAILS` (email / @tên-miền được phép; trống = mọi tài khoản),
`PUBLIC_URL`, `SESSION_SECRET`, `SESSION_DAYS` (30), `CONTACT_EMAIL`, `APP_PASSWORD_SHA256` (mật khẩu quản trị dưới dạng SHA-256).
Máy chủ nhỏ: `OCR_MAX_RSS_MB` (bộ nhớ tối đa cho một tệp, vượt thì tệp bị dừng với thông báo rõ ràng thay vì sập server),
`OCR_JOB_TIMEOUT` (3600 s), `OCR_MAX_SIDE` (2000; 1280 tốn ~60% bộ nhớ OCR), `OCR_ALLOW_SCAN` (0 = từ chối bản scan ngay). Mỗi tài khoản Google chỉ thấy template và job của mình; xem `apps/api/auth.go`.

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
| BIDV | PDF văn bản và scan | `ruled`: bảng có đường kẻ, đọc từng ô trực tiếp (`parsers/ruled_table.py`); bản scan đi qua bộ đọc theo tiêu đề cột |
| Ngân hàng khác | PDF văn bản và scan | `parsers/column_table.py`: tìm dòng tiêu đề (Ngày, Nợ/Có hoặc Số tiền +/−, Số dư, Diễn giải; tiếng Việt/Anh, 1–3 dòng, có tiêu đề nhóm), đo khe trống giữa các cột trên các dòng dữ liệu, mỗi dòng có ngày ở cột ngày là một giao dịch. Không cần đường kẻ. PDF văn bản có lưới kẻ vẫn thử đọc ô trực tiếp trước. Tên ngân hàng lấy từ phần đầu trang 1 (`BANK_NAMES`) |

## Thêm ngân hàng mới
Tạo `parsers/banks/<bank>.py` kế thừa `BankAdapter`, đăng ký trong `parsers/banks/__init__.py`:
- `detect()` nhận diện từ chữ trang 1; `export_columns` = các cột Excel đúng như sao kê của ngân hàng;
- bảng không kẻ → `strategy = 'anchors'` + regex nhãn, mẫu Số GD, vị trí cột so với cột Số dư;
- bảng có kẻ (PDF văn bản) → `strategy = 'ruled'` + `parse_ruled()` ánh xạ tiêu đề cột (xem `bidv.py`).
Validator, exporter và giao diện không cần sửa.

## Tests & nghiệm thu
```bash
cd apps/ocr-service
pytest                                   # unit + PDF văn bản tổng hợp + API nội bộ của worker
(cd ../api && go test ./...)              # API Go: đăng nhập, phân quyền theo tài khoản, giới hạn tải lên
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
- Adapter riêng mới có Sacombank và BIDV; ngân hàng khác đọc bằng bộ đọc theo tiêu đề cột, đã thử trên 4 kiểu bố cục mẫu (`tests/fixtures/make_banks.py`: kiểu VCB, Techcombank, TPBank, ACB — PDF văn bản và scan), chưa thử trên sao kê thật của từng ngân hàng. Bố cục cột dọc giữa (ô nhiều dòng căn giữa theo chiều dọc) có thể ghép nhầm dòng diễn giải: số dư vẫn được kiểm tra.
