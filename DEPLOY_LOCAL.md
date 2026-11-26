# DEPLOY_LOCAL.md — chạy trên máy local và mở cho người khác dùng

> **Dành cho agent (Claude Code / Codex / …) chạy trên máy của chủ dự án.**
> Làm lần lượt từng bước, **dừng lại hỏi người dùng** ở những chỗ đánh dấu 🛑.
> Chỉ coi là xong khi bước 6 in ra `N/N PASS` cho cả địa chỉ local **và** địa chỉ public.

Ứng dụng: chuyển sao kê ngân hàng PDF (có lớp chữ hoặc bản scan) → Excel theo template đã lưu.
Không dùng API AI trả phí. Gồm ba phần:

| Phần | Thư mục | Việc |
|---|---|---|
| **API (Go)** | `apps/api` | Cổng vào duy nhất: trang web, đăng nhập, template, nhận tệp tải lên, hàng đợi job. Không bao giờ bị chặn bởi một lần chuyển đổi |
| **Worker OCR (Python)** | `apps/ocr-service` | Lấy job từ hàng đợi, đọc PDF / OCR, kiểm tra số dư, ghi file Excel. Không mở ra ngoài; chạy bao nhiêu worker cũng được |
| **Postgres** | (compose) | Template và hàng đợi job (bảng `jobs`) |

Giao diện nằm ở `apps/web`. Tệp của từng job nằm trên volume `/data` mà API và các worker dùng chung.

Các trang: `/` là trang giới thiệu, `/privacy` và `/terms` (công khai); `/app` là ứng dụng (phải đăng nhập).
Người dùng đăng nhập bằng **Google** (bước 3b); `APP_PASSWORD` là mật khẩu quản trị dùng cho smoke test và gọi API.
Mỗi tài khoản Google chỉ thấy template và kết quả của chính mình.

---

## 0. Quy tắc an toàn (đọc trước)

- **Không bao giờ mở ra internet khi chưa đặt `APP_PASSWORD`.** Sao kê là dữ liệu tài chính cá nhân
  (Luật Bảo vệ dữ liệu cá nhân 91/2025/QH15). Smoke test sẽ FAIL nếu ứng dụng và API trên URL public
  không bị chặn khi chưa đăng nhập. (Trang giới thiệu `/` thì công khai, không chứa dữ liệu.)
- Không commit `.env`, file sao kê thật (`*.pdf`), file Excel kết quả. `.gitignore` đã chặn sẵn — đừng `git add -f`.
- Mật khẩu, token Cloudflare/ngrok: **người dùng tự tạo và tự dán** vào `.env`. Agent không tự đăng ký tài khoản,
  không tự nhập thẻ/mật khẩu vào trang web nào.
- PDF gốc bị xoá ngay sau khi xử lý xong. Ảnh trang (để đối chiếu) tự xoá sau `JOB_TTL_HOURS` (mặc định 24h).
  Kết quả đọc (giao dịch, kiểm tra số dư) được lưu trong Postgres theo từng tài khoản trong `HISTORY_DAYS` ngày (mặc định 90,
  0 = đến khi người dùng xoá) để xem lại; người dùng xoá được bất cứ lúc nào. Trang `/privacy` nêu đúng các thời hạn này.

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
| Cần cài | Docker Desktop / Docker Engine + Compose v2 | Go **1.24+**, Python **3.10–3.12** (KHÔNG dùng 3.13), Tesseract, và một Postgres |
| Template + hàng đợi | Postgres trong compose (volume `pgdata`) | Postgres của bạn (`DATABASE_URL` bắt buộc; không còn SQLite) |
| Tự khởi động lại | Có (`restart: unless-stopped`) | Tự lo (launchd / systemd / tmux) |

Kiểm tra nhanh: `docker compose version` (A) hoặc `go version && python3.12 --version && tesseract --version` (B).

## 3. Cấu hình `.env`

```bash
cp .env.example .env
```
🛑 **Hỏi người dùng** mật khẩu muốn đặt cho trang web rồi điền vào `.env`:
```
APP_PASSWORD=<mật khẩu người dùng chọn, ≥ 12 ký tự>
POSTGRES_PASSWORD=<chuỗi ngẫu nhiên>        # chỉ dùng cho cách A; có thể sinh: openssl rand -hex 16
INTERNAL_TOKEN=<chuỗi ngẫu nhiên>           # khoá nội bộ giữa API và worker: openssl rand -hex 16
```
Giữ `APP_BIND=127.0.0.1` nếu mở ra ngoài bằng tunnel (bước 5A/5B). Chỉ đổi sang `0.0.0.0` khi dùng mở cổng router (5C).
### 3b. Đăng nhập bằng Google (tuỳ chọn, nên làm trước khi mời người khác dùng)
🛑 **Người dùng tự làm** trên [Google Cloud Console](https://console.cloud.google.com/) (agent không tự tạo tài khoản hay khoá):
1. Tạo (hoặc chọn) một project → *APIs & Services → OAuth consent screen*: loại **External**, điền tên ứng dụng
   và email hỗ trợ. Để ở chế độ *Testing* thì chỉ các *Test users* được thêm mới đăng nhập được; bấm *Publish app* để mở cho mọi tài khoản.
2. *APIs & Services → Credentials → Create credentials → OAuth client ID → Web application*.
   Mục **Authorized redirect URIs** thêm đủ các địa chỉ sẽ dùng, mỗi địa chỉ kèm `/auth/google/callback`:
   - `http://127.0.0.1:8000/auth/google/callback` và `http://localhost:8000/auth/google/callback` (chạy local)
   - `https://<tên-miền-public>/auth/google/callback` (địa chỉ tunnel ở bước 5)
3. Copy **Client ID** và **Client secret** dán vào `.env`:
```
GOOGLE_CLIENT_ID=...apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=...
ALLOWED_EMAILS=            # tuỳ chọn: chỉ cho các email / @tên-miền này đăng nhập; trống = mọi tài khoản Google
PUBLIC_URL=                # tuỳ chọn: https://<tên-miền-public> khi có địa chỉ cố định
CONTACT_EMAIL=             # hiện trên trang /privacy và /terms
```
4. `docker compose up -d` để nạp cấu hình. Kiểm tra: `curl -s http://127.0.0.1:8000/auth/status` → `"google":true`.
5. **Mở cho mọi tài khoản Google** (bỏ chế độ *Testing*): Google chỉ cho bấm *Audience → Publish app* khi trang *Branding*
   đã có đủ, trên **một tên miền cố định của bạn** (không dùng được URL Quick Tunnel):
   - *Application home page*: `https://<tên-miền>/`
   - *Application privacy policy link*: `https://<tên-miền>/privacy` (trang có sẵn trong app; đọc lại nội dung trước khi dùng)
   - *Application terms of service link*: `https://<tên-miền>/terms`
   - *Authorized domains*: `<tên-miền gốc>`
   App chỉ xin `openid email profile` nên không phải qua bước Google xác minh, trừ khi bạn tải logo lên.

Lưu ý: Google chỉ chấp nhận redirect URI đã đăng ký chính xác. URL của Quick Tunnel (5A) **đổi mỗi lần khởi động lại**
nên phải sửa lại redirect URI mỗi lần; muốn đăng nhập Google ổn định trên internet thì dùng Named Tunnel (5B).
Chưa điền `GOOGLE_CLIENT_ID` thì nút “Đăng nhập với Google” báo chưa cấu hình, và `/app` vẫn vào được bằng user `admin` + `APP_PASSWORD`.

Muốn dùng Supabase thay Postgres local: điền `DATABASE_URL` = chuỗi *Session pooler* của Supabase (cách A bỏ qua service `db`).

## 4. Chạy và kiểm tra local

### A. Docker
```bash
docker compose up -d --build          # lần đầu build ~5–10 phút
docker compose ps                      # api, ocr-worker, db: healthy
curl -s http://127.0.0.1:8000/health   # {"ocr":"ok","ok":true,"queue":{"queued":0,"running":0},"templates":"postgres"}
```

### B. Không Docker
```bash
./scripts/run_local.sh --check   # tạo .venv, cài thư viện, chạy test Python + Go → không được có "failed" / "FAIL"
./scripts/run_local.sh           # chạy worker OCR (127.0.0.1:8100) và API (APP_PORT), giữ terminal mở hoặc chạy trong tmux
```
Cần `DATABASE_URL=postgresql://…` trong `.env`. macOS: `brew install go python@3.12 tesseract tesseract-lang postgresql@16`.
Ubuntu: `sudo apt install golang python3.12-venv tesseract-ocr tesseract-ocr-vie postgresql`.

### Kiểm tra (bắt buộc)
Cần môi trường có `httpx reportlab openpyxl xlrd xlwt` — cách B đã có trong `.venv`; cách A chạy:
`python3 -m venv .venv-check && .venv-check/bin/pip install -q httpx reportlab openpyxl xlrd xlwt`.
```bash
PY=.venv/bin/python   # hoặc .venv-check/bin/python
$PY scripts/smoke_test.py http://127.0.0.1:8000 --password "$(grep ^APP_PASSWORD= .env | cut -d= -f2-)" --require-postgres
```
- Kết quả phải là `N/N PASS` (hiện tại 23 mục). Có FAIL → xem mục 8, sửa, chạy lại. **Không chuyển sang bước 5 khi còn FAIL.**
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
→ Public hostname: `saoke.<tên-miền>` → Service `http://api:8000` (Docker) hoặc `http://127.0.0.1:8000` (không Docker)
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
Phải `N/N PASS`, trong đó có 3 dòng `Không có mật khẩu thì bị chặn (401)`, `Chưa đăng nhập thì không vào được ứng dụng`
và `Sai mật khẩu thì bị chặn (401)`.
Sau đó mở URL trên điện thoại (4G, không cùng Wi-Fi) → thấy trang giới thiệu → bấm **Đăng nhập với Google**
(nếu chưa cấu hình Google: mở `<url>/app` → trình duyệt hỏi user/mật khẩu → user `admin`).

## 7. Bàn giao cho người dùng

Báo lại: URL public, cách đăng nhập (Google, hoặc user `admin` + mật khẩu trong `.env`), cách dừng/chạy lại:
```bash
docker compose --profile public up -d     # chạy lại (kèm tunnel)
docker compose --profile public down      # dừng (template vẫn còn trong volume pgdata)
docker compose logs -f api ocr-worker     # xem log
docker compose up -d --scale ocr-worker=3 # thêm worker khi nhiều người dùng cùng lúc (xem mục 9)
```
Cập nhật code mới: `git pull && docker compose up -d --build --remove-orphans`.
Sao lưu template: `docker compose exec db pg_dump -U app app > backup_templates.sql`.

Cách dùng (nói với người dùng): mở URL → **Đăng nhập với Google** → vào ứng dụng, rồi:
1. Tab **Template** → tải file output mẫu (vd. file import phần mềm kế toán .xls) → kiểm tra cột gợi ý
   (Ngày ưu tiên *ngày hiệu lực*, Diễn giải, Số tiền) → Lưu. Dữ liệu trong file mẫu không bị lưu.
2. Tab **Chuyển đổi** → chọn template → chọn PDF (nhập mật khẩu PDF nếu có) → Chuyển đổi.
3. Xem các ô **Cần kiểm tra** (có ảnh gốc), xác nhận/sửa → **Tải file output** (cùng định dạng template),
   hoặc bấm **Copy** ở đầu cột để dán thẳng vào Excel.
4. Tab **Lịch sử**: mọi sao kê đã chuyển đổi (tìm theo tên tệp). Mở lại để xem bảng, sửa ô, tải lại file output.
   Kết quả được giữ `HISTORY_DAYS` ngày (mặc định 90); ảnh trang gốc chỉ giữ `JOB_TTL_HOURS` giờ (mặc định 24).

## 8. Xử lý sự cố

| Triệu chứng | Nguyên nhân / cách sửa |
|---|---|
| `pip` báo không tìm thấy `rapidocr_onnxruntime==1.4.4` | Đang dùng Python 3.13 → dùng 3.12 (`brew install python@3.12`) |
| `ImportError: libGL.so.1` | Còn bản `opencv-python` GUI → `pip uninstall -y opencv-python && pip install --force-reinstall --no-deps opencv-python-headless` (Dockerfile và run_local.sh đã làm sẵn) |
| `/health` báo `templates: error: …` | Postgres chưa chạy / sai `DATABASE_URL`. Docker: `docker compose ps db`; Supabase: dùng chuỗi *Session pooler* (IPv4), mật khẩu có ký tự đặc biệt phải URL-encode |
| `/health` báo `ocr: error: …`, hoặc tệp cứ “Đang chờ” mãi | Worker OCR chưa chạy hoặc sai `INTERNAL_TOKEN`: `docker compose ps ocr-worker`, `docker compose logs ocr-worker` |
| “Bạn đang có N tệp chờ xử lý” (HTTP 429) | Giới hạn mỗi tài khoản `MAX_ACTIVE_JOBS` (mặc định 3). “Hệ thống đang quá tải” (503): hàng đợi vượt `MAX_QUEUE`, thêm worker |
| Tệp đang xử lý quay lại “Đang chờ xử lý lại” | Worker bị tắt giữa chừng; API tự đưa job về hàng đợi sau 2 phút (tối đa 3 lần) |
| Port 8000 đã bị dùng | Đổi `APP_PORT` trong `.env` (Docker: đổi cổng host; tunnel vẫn trỏ `api:8000`) |
| Job lỗi "PDF có mật khẩu" | Nhập mật khẩu PDF ở ô Mật khẩu khi tải lên |
| "Chưa nhận diện được ngân hàng của bản scan này" | Hiện đọc được scan Sacombank; scan ngân hàng khác cần thêm adapter (README → *Thêm ngân hàng mới*). PDF có lớp chữ của mọi ngân hàng (bảng có kẻ) đọc được qua adapter `generic` |
| Bản scan chậm | Bình thường ~10–20 s/trang trên CPU. Mỗi worker xử lý 1 file một lúc; file sau xếp hàng. Thêm worker: mục 9 |
| Trình duyệt không hỏi mật khẩu / 401 liên tục | Kiểm tra `APP_PASSWORD` trong `.env`, khởi động lại (`docker compose up -d`), user luôn là `admin`. Khi đã bật Google thì `/app` không hỏi mật khẩu nữa mà chuyển về trang giới thiệu để đăng nhập |
| Google báo `redirect_uri_mismatch` | Địa chỉ đang mở chưa có trong *Authorized redirect URIs* (bước 3b). Thêm đúng `<địa chỉ>/auth/google/callback`, hoặc đặt `PUBLIC_URL` |
| Đăng nhập xong quay về trang giới thiệu kèm thông báo | “chưa được cấp quyền”: email không nằm trong `ALLOWED_EMAILS`. “không thành công”: sai `GOOGLE_CLIENT_SECRET` hoặc máy chủ không ra được internet (`docker compose logs api`) |
| Google báo `access_denied` / app chưa được xác minh | OAuth consent screen đang ở chế độ *Testing*: thêm email vào *Test users* hoặc *Publish app* |
| Máy Mac ngủ → link chết | System Settings → Energy → *Prevent automatic sleeping*; hoặc `caffeinate -dims` |

## 9. Nhiều người dùng cùng lúc

API (Go) nhận tệp và trả lời trạng thái mà không chờ OCR; việc nặng nằm ở worker. Vì vậy sức chứa = số worker.
```bash
docker compose up -d --scale ocr-worker=3     # 3 container worker, cùng lấy job từ một hàng đợi
# hoặc trong .env: OCR_JOBS=2  (2 tệp cùng lúc trong MỖI worker)
```
Mỗi worker dùng khoảng 150 MB RAM khi rảnh và nhiều hơn khi OCR bản scan; đừng chạy nhiều worker hơn số nhân CPU chia 2.

Đo thử (không dùng tệp thật, tự dọn sau khi chạy). Giới hạn mỗi tài khoản vẫn áp dụng, nên chạy với instance có `MAX_ACTIVE_JOBS=0`
hoặc để `--uploads` không vượt giới hạn:
```bash
$PY scripts/load_test.py http://127.0.0.1:8000 --password "<APP_PASSWORD>" --uploads 30 --pollers 200
```
Kết quả tham khảo ngày 25/11/2026 trên MacBook 8 nhân (Docker 8 GB), sao kê PDF **có lớp chữ** 300 giao dịch, máy tạo tải chạy chung máy:

| | 1 worker | 3 worker |
|---|---|---|
| 30 tệp tải lên cùng lúc được nhận sau | 0,05 s | 0,06 s |
| Xử lý hết 30 tệp | 48 s (37 tệp/phút) | 20 s (90 tệp/phút) |
| 200 trình duyệt hỏi trạng thái trong lúc đó | p50 6 ms, p95 92 ms, 0 lỗi | p50 83 ms, p95 409 ms, 0 lỗi |

Bản scan chậm hơn nhiều (~10–20 s/trang mỗi worker) và chưa được đo trong bài thử này.

## 10. Chạy trên dịch vụ miễn phí (tra cứu ngày 25/11/2026 — các gói free thay đổi thường xuyên, kiểm tra lại trước khi dùng)

| Phương án | Dùng được? | Ghi chú |
|---|---|---|
| Máy của bạn + Cloudflare **Named Tunnel** (5B) | Có, không phải sửa gì | Dữ liệu ở lại máy bạn. Cần tên miền trên Cloudflare; phụ thuộc máy bật và mạng |
| Oracle Cloud Always Free (VM ARM, 2 OCPU / 12 GB) | Có, chạy nguyên `docker compose` | Hay báo hết chỗ khi tạo máy; máy ít dùng có thể bị thu hồi; phải build image arm64 |
| Một container duy nhất (`deploy/single/Dockerfile`) + Postgres ngoài (Supabase / Neon) | Tuỳ nơi chạy | Cho host chỉ chạy được 1 container và **cho CPU chạy nền** |
| Google Cloud Run / Azure Container Apps (gói free) | Chưa | CPU chỉ chạy trong lúc có request nên worker chờ hàng đợi không hoạt động; đĩa không dùng chung giữa các service. Cần sửa thiết kế (OCR chạy trong request + lưu tệp ở object storage) |
| Hugging Face Spaces | Không còn free | Docker Space yêu cầu gói PRO |
| **Render free + Neon free** (đã deploy thử, xem 10b) | Có, cho **PDF có lớp chữ** | 512 MB RAM / 0,1 CPU, ngủ sau 15 phút. Bản scan bị dừng có kiểm soát vì cần ~0,6–1 GB/trang; server không sập |
| Koyeb, Railway (gói free) | Không | 512 MB RAM, không có worker nền (Koyeb đang đóng gói free) |

Mọi phương án ngoài “máy của bạn” đều đưa dữ liệu tài chính cá nhân ra máy chủ ở nước ngoài: cần xem nghĩa vụ chuyển dữ liệu qua biên giới trước khi chọn.

### 10b. Render free + Neon free (không cần thẻ)

Cả app chạy trong **một** web service free của Render (`deploy/single/Dockerfile`: API Go + worker Python), Postgres ở Neon free.
Cấu hình nằm sẵn trong `render.yaml` (Blueprint): giới hạn bộ nhớ mỗi tệp `OCR_MAX_RSS_MB=380`, 1 luồng OCR, `OCR_MAX_SIDE=1280`,
tệp tối đa 20 MB, mỗi tài khoản tối đa 2 tệp chờ.

1. **Neon** (neon.tech, đăng nhập Google) → *New project*, region *AWS Asia Pacific 1 (Singapore)* → *Connect* → bật *Connection pooling* →
   copy chuỗi kết nối, **bỏ** `&channel_binding=require` ở cuối (giữ `?sslmode=require`).
2. **Code lên GitHub** mà Render đọc được: repo phải thuộc tài khoản GitHub đã nối với Render (repo của người khác thì chủ repo phải cài Render GitHub App).
3. **Render** (render.com, đăng nhập Google) → *New → Blueprint* → chọn repo → Render đọc `render.yaml` và hỏi 2 giá trị:
   `DATABASE_URL` (chuỗi Neon ở bước 1) và `GOOGLE_CLIENT_SECRET`. 🛑 Người dùng tự dán. Các khoá còn lại Render tự sinh.
   Mật khẩu quản trị: hoặc đọc `APP_PASSWORD` trong tab *Environment*, hoặc đặt `APP_PASSWORD_SHA256` = SHA-256 của một mật khẩu bạn tự giữ
   (`printf %s 'mật-khẩu' | shasum -a 256`), để mật khẩu không nằm trong cấu hình.
4. **Google**: thêm `https://<tên-service>.onrender.com/auth/google/callback` vào *Authorized redirect URIs*; ở *Branding* điền trang chủ,
   `/privacy`, `/terms` trên địa chỉ onrender.com → *Audience → Publish app* để mọi tài khoản Google đăng nhập được
   (`onrender.com` nằm trong Public Suffix List nên `<tên-service>.onrender.com` được dùng làm authorized domain).
5. Kiểm tra: `scripts/smoke_test.py https://<tên-service>.onrender.com --password … --require-postgres` → `23/23 PASS`,
   rồi `scripts/cloud_bench.py https://<tên-service>.onrender.com --password … --scan` để đo.

**Kết quả đo ngày 25/11/2026** (`scripts/cloud_bench.py`, đo từ máy ở Việt Nam tới Render Singapore, dữ liệu giả lập):

| Phép đo | Kết quả |
|---|---|
| Độ trễ `/health`, trang chủ | p50 ≈ 90–100 ms, p95 ≈ 100–170 ms |
| PDF có lớp chữ, 1 trang (30 giao dịch) | xong sau 8 s, bộ nhớ đỉnh 100 MB |
| PDF có lớp chữ, 10 trang (300 giao dịch) | xong sau 23 s, 107 MB |
| PDF có lớp chữ, 30 trang (900 giao dịch) | xong sau 57 s, 127 MB |
| Bản scan, 1 trang | bị dừng sau 554 s khi chạm 394 MB (giới hạn 380 MB); server vẫn chạy. Vì vậy `render.yaml` đặt `OCR_ALLOW_SCAN=0` để từ chối bản scan ngay |
| 30 trình duyệt cùng hỏi trạng thái + trang chủ trong lúc xử lý 1 tệp 10 trang | 48 yêu cầu/s, 0 lỗi, p50 100 ms, p95 193 ms; nhưng tệp 10 trang mất 61 s thay vì 23 s (0,1 CPU dùng chung) |
| 5 tệp tải lên cùng lúc từ 1 tài khoản | nhận 2, từ chối 3 với HTTP 429 (`MAX_ACTIVE_JOBS=2`) |
| Lần mở đầu tiên sau khi ngủ | Chưa đo được: sau 17 phút mình không gửi yêu cầu nào, service vẫn trả lời trong 0,3 s (chưa ngủ, có thể do có truy cập khác). Tài liệu Render ghi khoảng 1 phút |
| Mở lại sao kê cũ sau khi service khởi động lại (đĩa bị xoá) | Được: kết quả dựng lại từ database, kể cả ô đã sửa; ảnh trang thì không còn |

Kết luận: Render free dùng được cho **PDF xuất từ ngân hàng** (có lớp chữ) với vài người dùng; **không** dùng được cho bản scan.
Muốn đọc bản scan cần máy ≥ 1–2 GB RAM và 1–2 CPU (máy của bạn, Oracle Always Free, hoặc gói trả phí).

Lưu ý gói free:
- **Ngủ sau 15 phút** không có truy cập; lần mở đầu tiên sau đó mất thêm thời gian để thức dậy (xem bảng đo). Job đang chạy vẫn tiếp tục
  khi trình duyệt còn mở trang (trang hỏi trạng thái mỗi giây); đóng trang lâu hơn 15 phút thì job có thể bị dừng và được đưa lại hàng đợi khi service thức dậy.
- **750 giờ chạy/tháng cho cả workspace**: nhiều service free trong cùng workspace dùng chung quota này.
- Đĩa không bền: ảnh trang mất khi service khởi động lại hoặc deploy. Kết quả thì **không mất**: nó nằm trong Neon (bảng `job_results`)
  và được dựng lại khi người dùng mở lại sao kê trong tab Lịch sử.
- Neon free: 100 CU-giờ/tháng/project; compute tự ngủ sau 5 phút không có truy vấn, nên chỉ tốn khi Render đang thức.
- Biểu đồ RAM/CPU của Render chỉ có ở gói trả phí; bộ nhớ đỉnh mỗi tệp được ghi trong `summary.worker.peak_rss_mb` của job.

### 10c. Đọc bản scan khi chạy trên Render free: worker OCR trên máy riêng

Render free không đủ sức OCR (xem bảng ở 10b). Bản scan được chuyển cho **worker OCR chạy trên một máy mạnh hơn**
(ví dụ máy của chủ dự án); phần web, đăng nhập và lịch sử vẫn ở Render.

```
Người dùng ─▶ Render (Go API + worker không OCR) ──┬─▶ Neon: hàng đợi job, lịch sử
                 ▲      │ tệp có lớp chữ: xử lý luôn │
                 │      │ bản scan: trả lại hàng đợi (needs = scan)
                 │      └─▶ gọi dậy qua đường hầm ─▶ Máy OCR (remote_worker.py)
                 │                                      ├─ nhận job từ Neon
                 └──────── tải PDF về, gửi kết quả lên ─┘  └─ OCR, kiểm tra số dư, xoá tệp tạm
```

- **Không tốn quota khi rảnh:** worker không hỏi database liên tục. Rảnh thì đóng kết nối (Neon free ngủ được) và chờ
  Render gọi dậy qua một Cloudflare quick tunnel; kiểm tra phòng hờ 30 phút một lần.
- **Ưu tiên máy nhanh:** khi máy OCR đang bật, worker trên Render nhường nó 4 giây (`QUEUE_DEFER_SECONDS`) với mọi tệp mới.
- **Máy OCR tắt:** tệp scan nằm chờ, app báo rõ "máy đó đang tắt"; bật máy là tệp được xử lý tiếp, không cần tải lại
  (trừ khi Render đã khởi động lại và mất tệp gốc).
- **Không giữ dữ liệu trên máy OCR:** thư mục tạm của mỗi job bị xoá khi job xong.

Cài trên máy OCR (macOS):
```bash
brew install tesseract cloudflared
./scripts/run_local.sh --check        # tạo .venv và cài thư viện
```
🛑 Tạo `.env.worker` (không commit): `DATABASE_URL` (chuỗi Neon), `API_URL=https://<service>.onrender.com`,
`WORKER_TOKEN` (chuỗi ngẫu nhiên; Render chỉ lưu `WORKER_TOKEN_SHA256` của nó trong `render.yaml`), `DATA_DIR`.
Chạy thử: `./scripts/remote_worker.sh` (log ra màn hình; Ctrl+C để dừng). Kiểm tra: `/health` của Render báo
`"remote_workers":{"registered":1,…}`.

Cho chạy lâu dài (macOS): clone repo vào một chỗ cố định (ví dụ `~/.saoke-worker/app`), đặt `.env.worker` vào đó, rồi
`./scripts/install_remote_worker_macos.sh`. Worker thành LaunchAgent: tự chạy khi đăng nhập, tự khởi động lại nếu dừng,
log ở `~/.saoke-worker/worker.log`. Cập nhật: `git pull` trong thư mục đó rồi chạy lại script. Gỡ: thêm `--uninstall`.

**Giữ máy chủ Render thức trong giờ làm việc.** Bản Render miễn phí ngủ sau 15 phút không có request (lần mở sau chờ ~50 giây).
Máy OCR trên Mac gửi `GET <API_URL>/ping` mỗi 10 phút trong khung `KEEP_AWAKE_HOURS` (giờ máy, mặc định `7-21`; `off` để tắt;
`KEEP_AWAKE_EVERY` = số giây giữa hai lần). `/ping` không chạm database. Khi không có ai dùng quá 10 phút, máy chủ chỉ kiểm tra
database 30 phút một lần, worker trong máy chủ ngừng hỏi hàng đợi và đóng kết nối, nên Neon vẫn được ngủ. Giữ thức 7:00–21:00
tốn ~430 giờ/tháng trong 750 giờ miễn phí của workspace Render (dùng chung cho mọi dịch vụ free).
Máy ngủ thì worker cũng ngừng; bản scan chờ đến khi máy thức. Muốn máy không ngủ khi cắm sạc: System Settings → Battery → Options.

Kết quả đo ngày 25/11/2026 (Mac Apple Silicon 8 nhân, bản scan giả lập 4 trang, 117 giao dịch):

| | Thời gian |
|---|---|
| Từ lúc tải lên Render đến khi xong (máy OCR đang bật) | 46 s (OCR 42 s, bộ nhớ đỉnh 1,6 GB) |
| Máy OCR tắt lúc tải lên, bật lại sau đó | nhận tệp sau 6 s, xong sau 50 s |
| Ước tính sao kê scan 27 trang | khoảng 4–5 phút |

Thử cấu hình trên máy này: ONNX Runtime dùng hết các nhân cho một trang (≈5 s/trang), nên OCR 2 trang song song
chỉ nhanh hơn chút; CoreML (Neural Engine/GPU) **chậm hơn** (10–16 s/trang). `scripts/remote_worker.sh` đặt sẵn
`OCR_WORKERS` = số nhân hiệu năng, `OCR_PAGE_WORKERS=2`.

## 11. Tham chiếu nhanh

- Kiến trúc, quy tắc kiểm tra số dư, thêm ngân hàng: `README.md`
- Test đầy đủ, không cần file thật: `cd apps/api && go test ./...` (12 test: đăng nhập, phân quyền theo tài khoản, giới hạn tải lên)
  và `cd apps/ocr-service && pytest` (21 test: template, pipeline, sửa ô).
  Nghiệm thu với file thật (không commit file):
  `SACOMBANK_PDF=… SACOMBANK_EXPECTED_TX=844 BIDV_PDF=… BIDV_TRUTH_XLSX=… pytest tests/test_acceptance_*.py`
- Biến môi trường: `.env.example`
