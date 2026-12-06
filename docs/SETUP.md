# 🛠️ Hướng Dẫn Cài Đặt Môi Trường (SETUP)

Hướng dẫn từng bước để thành viên mới dựng hoàn chỉnh hạ tầng **Stock Data Pipeline (HOSE)** trên máy local trong **< 30 phút**.

---

## 1. Yêu cầu hệ thống

- **Docker Desktop** (khuyến nghị bật WSL 2 nếu dùng Windows) và **Docker Compose v2** (`docker compose version`)
- **Git** (trên Windows đi kèm **Git Bash** để chạy `scripts/setup.sh`)
- **Python 3.11+** *(tùy chọn — dùng khi phát triển code và chạy unit test trên máy host)*
- Tài nguyên tối thiểu: **8 GB RAM**, **20 GB ổ cứng trống**, kết nối internet ổn định

---

## 2. Clone repository & chọn nhánh phát triển

```bash
git clone https://github.com/phuckc11102005/stock_data_pipline.git
cd stock_data_pipline
git checkout develop
```

---

## 3. Tạo file biến môi trường `.env`

Sao chép từ file mẫu và chỉnh sửa giá trị nếu cần:

```bash
cp .env.example .env
```

Các nhóm biến quan trọng trong `.env`:
- **MinIO:** `MINIO_ACCESS_KEY`, `MINIO_SECRET_KEY` (mặc định `minioadmin` / `minioadmin` cho môi trường local)
- **PostgreSQL:** `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_URL`
- **Airflow:** `AIRFLOW_ADMIN_USERNAME`, `AIRFLOW_ADMIN_PASSWORD` (mặc định `admin` / `admin`)
- **Telegram Bot** *(cần điền khi chạy cảnh báo thật)*: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`

> ⚠️ **Lưu ý bảo mật:** Không bao giờ commit file `.env` lên Git (file đã được chặn trong `.gitignore` và kiểm tra bởi `gitleaks`).

---

## 4. Khởi động toàn bộ Docker Stack

Chạy lệnh build và khởi động các container ở chế độ nền (lần đầu sẽ mất khoảng 3–5 phút để build image `Dockerfile` và `Dockerfile.airflow`):

```bash
docker compose up -d --build
```

Kiểm tra trạng thái các service:

```bash
docker compose ps
```

Chờ cho đến khi các container sau đạt trạng thái **healthy** (riêng `stock-airflow-init` chạy xong sẽ thoát với mã `Exited (0)` là bình thường):
- `stock-minio`
- `stock-postgres`
- `stock-airflow-webserver`
- `stock-airflow-scheduler`
- `stock-streamlit`

---

## 5. Khởi tạo MinIO Buckets & PostgreSQL Gold Schema

Sau khi các container đã healthy, chạy script khởi tạo (chạy được lặp lại nhiều lần một cách an toàn — idempotent):

```bash
bash scripts/setup.sh
```

Script này sẽ tự động:
1. Tạo 3 bảng Gold Layer trong PostgreSQL (`stock_indicators`, `stock_signals`, `alerts`) cùng các index từ `scripts/sql/schema.sql`.
2. Tạo 2 MinIO buckets: `bronze` và `silver`.

---

## 6. Xác minh các dịch vụ đang hoạt động

Mở trình duyệt và kiểm tra các địa chỉ sau:

| Dịch vụ | URL | Tài khoản mặc định |
|---|---|---|
| **MinIO Console** | http://localhost:9001 | `minioadmin` / `minioadmin` (kiểm tra đã có 2 bucket `bronze`, `silver`) |
| **Airflow Web UI** | http://localhost:8080 | `admin` / `admin` |
| **Streamlit Dashboard** | http://localhost:8501 | Không cần đăng nhập |
| **PostgreSQL** | `localhost:5432` | DB `stock_pipeline`, user `postgres` / `postgres` |

Kiểm tra nhanh 3 bảng đã được tạo trong PostgreSQL:

```bash
docker exec stock-postgres psql -U postgres -d stock_pipeline -c "\dt"
```

---

## 7. Cấu hình môi trường phát triển Python (Local Dev & Tests)

Nếu bạn viết code và chạy test/linter trên máy host:

```bash
# Tạo và kích hoạt môi trường ảo
python -m venv .venv

# Windows (PowerShell):
.venv\Scripts\Activate.ps1
# Linux / macOS / Git Bash:
source .venv/bin/activate

# Cài dependencies
pip install --upgrade pip
pip install -r requirements.txt -r requirements-dev.txt

# Cài pre-commit hooks
pre-commit install
```

Chạy kiểm tra chất lượng code trước khi tạo Pull Request:

```bash
ruff check .
black --check .
isort --check-only .
mypy . --ignore-missing-imports --exclude "(tests|scripts|orchestration)"
pytest tests/ -m "not integration and not e2e" -v
```

---

## 8. Tuỳ chỉnh danh sách mã cổ phiếu HOSE

Mọi mã cổ phiếu và chỉ số theo dõi được cấu hình tập trung tại `config/symbols.yaml` (mặc định gồm `VNINDEX`, `VN30` và 10 mã HOSE tiêu biểu: `VCB`, `FPT`, `HPG`, `VNM`, `VIC`, `VHM`, `MBB`, `TCB`, `SSI`, `MWG`). Bạn có thể thêm/bớt mã trực tiếp trong file YAML này mà không cần sửa code.

---

## 9. Xử lý sự cố thường gặp

- **Lỗi cổng (port already in use) 5432 / 8080 / 8501 / 9000 / 9001:** Tắt service đang chiếm cổng trên máy host hoặc đổi host port trong `docker-compose.yml`.
- **Lỗi dòng kết thúc CRLF trên Windows khi chạy `.sh`:** Đảm bảo chạy bằng `bash scripts/setup.sh` trong Git Bash và không chỉnh sửa file `.sh` sang CRLF.
- **Dừng và dọn dẹp môi trường:**
  ```bash
  docker compose down          # Dừng container, giữ nguyên dữ liệu volumes
  docker compose down -v       # Dừng container và xoá toàn bộ dữ liệu MinIO/Postgres
  ```
