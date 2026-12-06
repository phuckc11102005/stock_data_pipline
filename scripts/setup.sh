#!/usr/bin/env bash
# scripts/setup.sh — Khởi tạo hạ tầng lần đầu sau khi chạy `docker compose up -d`
# - [1/3] Tạo PostgreSQL Gold Layer schema: stock_indicators, stock_signals, alerts
# - [2/3] Tạo MinIO buckets: bronze, silver (idempotent)
# - [3/3] Khởi tạo Airflow Connections: minio_default, postgres_default, telegram_default

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
SCHEMA_SQL="${PROJECT_ROOT}/scripts/sql/schema.sql"

# Load biến môi trường từ .env nếu tồn tại (loại bỏ CR nếu file lưu CRLF trên Windows)
if [[ -f "${PROJECT_ROOT}/.env" ]]; then
    echo ">>> Đọc cấu hình từ ${PROJECT_ROOT}/.env"
    set -a
    # shellcheck disable=SC1090
    source <(sed 's/\r$//' "${PROJECT_ROOT}/.env")
    set +a
else
    echo "⚠️  Không tìm thấy file .env — sử dụng giá trị mặc định. Khuyến nghị: cp .env.example .env"
fi

POSTGRES_USER="${POSTGRES_USER:-postgres}"
POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-postgres}"
POSTGRES_DB="${POSTGRES_DB:-stock_pipeline}"
MINIO_ACCESS_KEY="${MINIO_ACCESS_KEY:-minioadmin}"
MINIO_SECRET_KEY="${MINIO_SECRET_KEY:-minioadmin}"
TELEGRAM_BOT_TOKEN="${TELEGRAM_BOT_TOKEN:-}"
TELEGRAM_CHAT_ID="${TELEGRAM_CHAT_ID:-}"

POSTGRES_CONTAINER="${POSTGRES_CONTAINER:-stock-postgres}"
MINIO_CONTAINER="${MINIO_CONTAINER:-stock-minio}"
STREAMLIT_CONTAINER="${STREAMLIT_CONTAINER:-stock-streamlit}"
AIRFLOW_CONTAINER="${AIRFLOW_CONTAINER:-stock-airflow-webserver}"

echo "============================================================"
echo "🚀 Khởi tạo hạ tầng Stock Data Pipeline (HOSE)"
echo "============================================================"

# 1. Kiểm tra Docker đang chạy và các container cần thiết đã khởi động
if ! command -v docker >/dev/null 2>&1; then
    echo "❌ Không tìm thấy lệnh 'docker'. Vui lòng cài đặt Docker Desktop."
    exit 1
fi

for container in "${POSTGRES_CONTAINER}" "${MINIO_CONTAINER}"; do
    if ! docker ps --format '{{.Names}}' | grep -qx "${container}"; then
        echo "❌ Container '${container}' chưa chạy. Hãy chạy 'docker compose up -d' trước."
        exit 1
    fi
done

# 2. Chờ PostgreSQL sẵn sàng & khởi tạo Gold Layer schema
echo ">>> [1/3] Khởi tạo PostgreSQL Gold Layer schema (${POSTGRES_DB})..."
for i in $(seq 1 15); do
    if docker exec "${POSTGRES_CONTAINER}" pg_isready -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" >/dev/null 2>&1; then
        break
    fi
    if [[ "${i}" -eq 15 ]]; then
        echo "❌ PostgreSQL chưa sẵn sàng sau 30 giây."
        exit 1
    fi
    echo "    Đang chờ PostgreSQL sẵn sàng (${i}/15)..."
    sleep 2
done

if [[ ! -f "${SCHEMA_SQL}" ]]; then
    echo "❌ Không tìm thấy file SQL schema: ${SCHEMA_SQL}"
    exit 1
fi

docker exec -i "${POSTGRES_CONTAINER}" \
    psql -v ON_ERROR_STOP=1 -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" < "${SCHEMA_SQL}"
echo "✅ Đã tạo/xác minh 3 bảng: stock_indicators, stock_signals, alerts"

# 3. Khởi tạo MinIO buckets: bronze, silver
echo ">>> [2/3] Khởi tạo MinIO buckets (bronze, silver)..."
if docker ps --format '{{.Names}}' | grep -qx "${STREAMLIT_CONTAINER}"; then
    docker exec \
        -e MINIO_ACCESS_KEY="${MINIO_ACCESS_KEY}" \
        -e MINIO_SECRET_KEY="${MINIO_SECRET_KEY}" \
        "${STREAMLIT_CONTAINER}" python -c '
import os
from minio import Minio

client = Minio(
    "minio:9000",
    access_key=os.environ["MINIO_ACCESS_KEY"],
    secret_key=os.environ["MINIO_SECRET_KEY"],
    secure=False,
)
for bucket in ("bronze", "silver"):
    if not client.bucket_exists(bucket):
        client.make_bucket(bucket)
        print(f"    + Đã tạo bucket: {bucket}")
    else:
        print(f"    = Bucket đã tồn tại: {bucket}")
'
elif docker exec "${MINIO_CONTAINER}" sh -c 'command -v mc >/dev/null 2>&1'; then
    docker exec "${MINIO_CONTAINER}" sh -c "
        mc alias set local http://localhost:9000 '${MINIO_ACCESS_KEY}' '${MINIO_SECRET_KEY}' >/dev/null &&
        mc mb --ignore-existing local/bronze &&
        mc mb --ignore-existing local/silver
    "
else
    echo "❌ Không thể tạo MinIO buckets (container '${STREAMLIT_CONTAINER}' chưa chạy và không có mc)."
    exit 1
fi
echo "✅ Đã tạo/xác minh MinIO buckets: bronze, silver"

# 4. Khởi tạo Airflow Connections (minio_default, postgres_default, telegram_default)
echo ">>> [3/3] Khởi tạo Airflow Connections..."
if docker ps --format '{{.Names}}' | grep -qx "${AIRFLOW_CONTAINER}"; then
    docker exec "${AIRFLOW_CONTAINER}" airflow connections delete minio_default >/dev/null 2>&1 || true
    docker exec "${AIRFLOW_CONTAINER}" airflow connections add minio_default \
        --conn-type aws \
        --conn-login "${MINIO_ACCESS_KEY}" \
        --conn-password "${MINIO_SECRET_KEY}" \
        --conn-extra '{"endpoint_url": "http://minio:9000"}'

    docker exec "${AIRFLOW_CONTAINER}" airflow connections delete postgres_default >/dev/null 2>&1 || true
    docker exec "${AIRFLOW_CONTAINER}" airflow connections add postgres_default \
        --conn-type postgres \
        --conn-host postgres \
        --conn-port 5432 \
        --conn-schema "${POSTGRES_DB}" \
        --conn-login "${POSTGRES_USER}" \
        --conn-password "${POSTGRES_PASSWORD}"

    docker exec "${AIRFLOW_CONTAINER}" airflow connections delete telegram_default >/dev/null 2>&1 || true
    docker exec "${AIRFLOW_CONTAINER}" airflow connections add telegram_default \
        --conn-type http \
        --conn-host "https://api.telegram.org" \
        --conn-password "${TELEGRAM_BOT_TOKEN}" \
        --conn-extra "{\"chat_id\": \"${TELEGRAM_CHAT_ID}\"}"

    echo "✅ Đã cấu hình Airflow Connections: minio_default, postgres_default, telegram_default"
else
    echo "⚠️  Container '${AIRFLOW_CONTAINER}' chưa chạy — bỏ qua tạo Airflow Connections."
fi

echo "============================================================"
echo "🎉 Khởi tạo hạ tầng hoàn tất!"
echo "   - MinIO Console : http://localhost:9001"
echo "   - Airflow UI    : http://localhost:8080"
echo "   - Streamlit App : http://localhost:8501"
echo "============================================================"
