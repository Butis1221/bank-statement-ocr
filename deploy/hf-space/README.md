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

Bản deploy tự động từ GitHub (`apps/ocr-service`). Đừng sửa trực tiếp ở đây — mỗi lần push lên GitHub
nhánh `main`, GitHub Action sẽ ghi đè nội dung Space này.

Cấu hình trong **Settings → Variables and secrets** của Space:
- `DATABASE_URL` (secret): chuỗi kết nối Postgres (Supabase → Connect → *Session pooler*), để lưu template lâu dài.
- `APP_PASSWORD` (secret, tuỳ chọn): đặt mật khẩu cho trang (user `admin`) nếu để Space ở chế độ public.
- `JOB_TTL_HOURS` (variable, tuỳ chọn, mặc định 24): tự xoá tệp sao kê đã tải lên sau số giờ này.
