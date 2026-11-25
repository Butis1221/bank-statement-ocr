# DEPLOY_LOCAL.md — chạy trên máy local và mở cho người khác dùng

> **Dành cho agent (Claude Code / Codex / …) chạy trên máy của chủ dự án.**
> Làm lần lượt từng bước, **dừng lại hỏi người dùng** ở những chỗ đánh dấu 🛑.
> Chỉ coi là xong khi bước 6 in ra `N/N PASS` cho cả địa chỉ local **và** địa chỉ public.

Ứng dụng: chuyển sao kê ngân hàng PDF (có lớp chữ hoặc bản scan) → Excel theo template đã lưu.
Một service FastAPI (`apps/ocr-service`) + Postgres (lưu template). Không dùng API AI trả phí.

---

## 0. Quy tắc an toàn (đọc trước)

- **Không bao giờ mở ra internet khi chưa đặt `APP_PASSWORD`.** Sao kê là dữ liệu tài chính cá nhân
  (Luật Bảo vệ dữ liệu cá nhân 91/2025/QH15). Smoke test sẽ FAIL nếu URL public không có mật khẩu.
- Không commit `.env`, file sao kê thật (`*.pdf`), file Excel kết quả. `.gitignore` đã chặn sẵn — đừng `git add -f`.
- Mật khẩu, token Cloudflare/ngrok: **người dùng tự tạo và tự dán** vào `.env`. Agent không tự đăng ký tài khoản,
  không tự nhập thẻ/mật khẩu vào trang web nào.
- Tệp sao kê tải lên tự xoá sau `JOB_TTL_HOURS` (mặc định 24h). PDF gốc bị xoá ngay sau khi xử lý xong,
  chỉ giữ ảnh trang để đối chiếu.

---

## 1. Lấy code

```bash
git clone https://github.com/Butis1221/bank-statement-ocr.git
cd bank-statement-ocr
```
(Repo private: cần `gh auth login` hoặc SSH key của tài khoản có quyền.)

## 2. Chọn cách chạy

| | **A. Docker (khuyến nghị)** | **B. Không Docker** |
|---|---|---|
| Cần cài | Docker Desktop / Docker Engine + Compose v2 | Python **3.10–3.12** (KHÔNG dùng 3.13), Tesseract |
| Template lưu ở | Postgres trong compose (volume `pgdata`) | SQLite `data/templates.db` (hoặc `DATABASE_URL`) |
| Tự khởi động lại | Có (`restart: unless-stopped`) | Tự lo (launchd / systemd / tmux) |

Kiểm tra nhanh: `docker compose version` (A) hoặc `python3.12 --version && tesseract --version` (B).

## 3. Cấu hình `.env`

```bash
cp .env.example .env
```
🛑 **Hỏi người dùng** mật khẩu muốn đặt cho trang web rồi điền vào `.env`:
```
APP_PASSWORD=<mật khẩu người dùng chọn, ≥ 12 ký tự>
POSTGRES_PASSWORD=<chuỗi ngẫu nhiên>        # chỉ dùng cho cách A; có thể sinh: openssl rand -hex 16
```
Giữ `APP_BIND=127.0.0.1` nếu mở ra ngoài bằng tunnel (bước 5A/5B). Chỉ đổi sang `0.0.0.0` khi dùng mở cổng router (5C).
Muốn dùng Supabase thay Postgres local: điền `DATABASE_URL` = chuỗi *Session pooler* của Supabase (cách A bỏ qua service `db`).

## 4. Chạy và kiểm tra local

### A. Docker
```bash
docker compose up -d --build          # lần đầu build ~5–10 phút
docker compose ps                      # ocr-service: healthy, db: healthy
curl -s http://127.0.0.1:8000/health   # {"ok":true,"templates":"postgres"}
```

### B. Không Docker
```bash
./scripts/run_local.sh --check   # tạo .venv, cài thư viện, chạy test → phải "passed", không "failed"
./scripts/run_local.sh           # chạy server (giữ terminal mở hoặc chạy trong tmux)
```
macOS: `brew install python@3.12 tesseract tesseract-lang`. Ubuntu: `sudo apt install python3.12-venv tesseract-ocr tesseract-ocr-vie`.

### Kiểm tra (bắt buộc)
Cần môi trường có `httpx reportlab openpyxl xlrd xlwt` — cách B đã có trong `.venv`; cách A chạy:
`python3 -m venv .venv-check && .venv-check/bin/pip install -q httpx reportlab openpyxl xlrd xlwt`.
```bash
PY=.venv/bin/python   # hoặc .venv-check/bin/python
$PY scripts/smoke_test.py http://127.0.0.1:8000 --password "$(grep ^APP_PASSWORD= .env | cut -d= -f2-)" --require-postgres
```
- Cách B không dùng Postgres thì bỏ `--require-postgres`.
- Kết quả phải là `N/N PASS` (hiện tại 21 mục). Có FAIL → xem mục 8, sửa, chạy lại. **Không chuyển sang bước 5 khi còn FAIL.**
- Nếu người dùng có sao kê thật, chạy thêm (không commit file):
  `... smoke_test.py http://127.0.0.1:8000 --password ... --pdf /đường/dẫn/saoke.pdf --expect <số giao dịch>`
  (bản scan ~10–20 giây/trang trên CPU; 27 trang ≈ 5–10 phút).

## 5. Mở cho người khác dùng (chọn MỘT cách)

### 5A. Cloudflare Quick Tunnel — nhanh nhất, không cần tài khoản (URL đổi mỗi lần khởi động lại)
Docker:
```bash
docker compose --profile public up -d
docker compose logs tunnel 2>&1 | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' | tail -1
```
Không Docker: cài `cloudflared` (macOS `brew install cloudflared`; Linux: gói từ github.com/cloudflare/cloudflared/releases) rồi
`cloudflared tunnel --url http://127.0.0.1:8000` (in ra URL `https://….trycloudflare.com`).
Quick tunnel không có cam kết uptime → dùng để thử; dùng lâu dài thì 5B.

### 5B. Cloudflare Named Tunnel — URL cố định trên tên miền riêng (miễn phí, cần tên miền trên Cloudflare)
🛑 Người dùng tự làm trên dashboard: Cloudflare Zero Trust → Networks → Tunnels → *Create a tunnel* (Cloudflared)
→ Public hostname: `saoke.<tên-miền>` → Service `http://ocr-service:8000` (Docker) hoặc `http://127.0.0.1:8000` (không Docker)
→ copy **token** dán vào `.env`: `CLOUDFLARE_TUNNEL_TOKEN=...`
```bash
docker compose --profile public-named up -d        # Docker
cloudflared tunnel run --token "$CLOUDFLARE_TUNNEL_TOKEN"   # không Docker
```
(Tuỳ chọn, bảo mật hơn: thêm *Cloudflare Access* chặn theo email trước khi tới mật khẩu của app.)

### 5C. Mở cổng router (chỉ khi có IP public tĩnh và hiểu rủi ro)
`.env`: `APP_BIND=0.0.0.0`, rồi forward cổng TCP 8000 trên router về máy này. Không có HTTPS → mật khẩu đi dạng
gần như rõ. **Không khuyến nghị**; nếu bắt buộc, đặt reverse proxy có TLS (Caddy) phía trước.

Thay thế cho 5A/5B: `ngrok http 8000` (cần tài khoản ngrok + authtoken; bản free có 1 domain tĩnh).

## 6. Kiểm tra từ bên ngoài (bắt buộc)

```bash
$PY scripts/smoke_test.py https://<url-public> --password "<APP_PASSWORD>" --require-postgres
```
Phải `N/N PASS`, trong đó có 2 dòng `Không có mật khẩu thì bị chặn (401)` và `Sai mật khẩu thì bị chặn (401)`.
Sau đó mở URL trên điện thoại (4G, không cùng Wi-Fi) → trình duyệt hỏi user/mật khẩu → user `admin`.

## 7. Bàn giao cho người dùng

Báo lại: URL public, user `admin`, nơi đặt mật khẩu (`.env`), cách dừng/chạy lại:
```bash
docker compose --profile public up -d     # chạy lại (kèm tunnel)
docker compose --profile public down      # dừng (template vẫn còn trong volume pgdata)
docker compose logs -f ocr-service        # xem log
```
Cập nhật code mới: `git pull && docker compose up -d --build`.
Sao lưu template: `docker compose exec db pg_dump -U app app > backup_templates.sql`.

Cách dùng (nói với người dùng):
1. Tab **Template** → tải file output mẫu (vd. file import phần mềm kế toán .xls) → kiểm tra cột gợi ý
   (Ngày ưu tiên *ngày hiệu lực*, Diễn giải, Số tiền) → Lưu. Dữ liệu trong file mẫu không bị lưu.
2. Tab **Chuyển đổi** → chọn template → chọn PDF (nhập mật khẩu PDF nếu có) → Chuyển đổi.
3. Xem các ô **Cần kiểm tra** (có ảnh gốc), xác nhận/sửa → **Tải file output** (cùng định dạng template),
   hoặc bấm **Copy** ở đầu cột để dán thẳng vào Excel.

## 8. Xử lý sự cố

| Triệu chứng | Nguyên nhân / cách sửa |
|---|---|
| `pip` báo không tìm thấy `rapidocr_onnxruntime==1.4.4` | Đang dùng Python 3.13 → dùng 3.12 (`brew install python@3.12`) |
| `ImportError: libGL.so.1` | Còn bản `opencv-python` GUI → `pip uninstall -y opencv-python && pip install --force-reinstall --no-deps opencv-python-headless` (Dockerfile và run_local.sh đã làm sẵn) |
| `/health` báo `templates: error: …` | Postgres chưa chạy / sai `DATABASE_URL`. Docker: `docker compose ps db`; Supabase: dùng chuỗi *Session pooler* (IPv4), mật khẩu có ký tự đặc biệt phải URL-encode |
| Port 8000 đã bị dùng | Đổi `APP_PORT` trong `.env` (Docker: đổi cổng host; tunnel vẫn trỏ `ocr-service:8000`) |
| Job lỗi "PDF có mật khẩu" | Nhập mật khẩu PDF ở ô Mật khẩu khi tải lên |
| "Chưa nhận diện được ngân hàng của bản scan này" | Hiện đọc được scan Sacombank; scan ngân hàng khác cần thêm adapter (README → *Thêm ngân hàng mới*). PDF có lớp chữ của mọi ngân hàng (bảng có kẻ) đọc được qua adapter `generic` |
| Bản scan chậm | Bình thường ~10–20 s/trang trên CPU. Chỉ xử lý 1 file một lúc; file sau xếp hàng |
| Trình duyệt không hỏi mật khẩu / 401 liên tục | Kiểm tra `APP_PASSWORD` trong `.env`, khởi động lại (`docker compose up -d`), user luôn là `admin` |
| Máy Mac ngủ → link chết | System Settings → Energy → *Prevent automatic sleeping*; hoặc `caffeinate -dims` |

## 9. Tham chiếu nhanh

- Kiến trúc, quy tắc kiểm tra số dư, thêm ngân hàng: `README.md`
- Test đầy đủ: `cd apps/ocr-service && pytest` (20 test, không cần file thật).
  Nghiệm thu với file thật (không commit file):
  `SACOMBANK_PDF=… SACOMBANK_EXPECTED_TX=844 BIDV_PDF=… BIDV_TRUTH_XLSX=… pytest tests/test_acceptance_*.py`
- Biến môi trường: `.env.example`
