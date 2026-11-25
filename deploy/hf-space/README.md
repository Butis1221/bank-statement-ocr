---
title: Sao ke PDF to Excel
emoji: 📄
colorFrom: blue
colorTo: green
sdk: docker
app_port: 8000
pinned: false
short_description: Sao kê ngân hàng PDF/scan sang Excel theo template
---

Bản deploy tự động từ GitHub: một container chạy cả API (Go, `apps/api`) và worker OCR (Python, `apps/ocr-service`),
build bằng `deploy/single/Dockerfile`. Đừng sửa trực tiếp ở đây — mỗi lần push lên GitHub nhánh `main`,
GitHub Action sẽ ghi đè nội dung Space này. Lưu ý: Hugging Face yêu cầu gói PRO để tạo Docker Space.

Cấu hình trong **Settings → Variables and secrets** của Space:
- `DATABASE_URL` (secret, **bắt buộc**): chuỗi kết nối Postgres (Supabase → Connect → *Session pooler*): template và hàng đợi job.
- `APP_PASSWORD` (secret): mật khẩu quản trị (user `admin`). Bắt buộc nếu Space ở chế độ public.
- `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` (secret, tuỳ chọn): đăng nhập bằng Google; redirect URI là `<địa chỉ Space>/auth/google/callback`.
- `JOB_TTL_HOURS` (variable, tuỳ chọn, mặc định 24): tự xoá tệp sao kê đã tải lên sau số giờ này.
