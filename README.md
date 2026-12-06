# 📈 Stock Data Pipeline & Alerting System (HOSE — Thị trường Việt Nam)

Hệ thống thu thập, xử lý, phân tích kỹ thuật và cảnh báo tự động cho **thị trường chứng khoán Việt Nam (trọng tâm sàn HOSE: `VNINDEX`, `VN30` và Watchlist HOSE)** theo kiến trúc **Medallion (Bronze → Silver → Gold)** kết hợp **Near Real-Time Intraday Monitoring**.

---

## ✨ Tính năng chính

### 1. Luồng Batch HOSE & Bản tin 09:00 sáng giờ Việt Nam
- **Thu thập dữ liệu (`ingestion/`):** Lấy dữ liệu OHLCV sàn HOSE và chỉ số `VNINDEX`/`VN30` qua `vnstock` v3 (kèm `yfinance` làm nguồn phụ), tự động chuẩn hoá đơn vị giá VNĐ, retry exponential backoff (`tenacity`), validate schema và lưu Snappy Parquet vào **MinIO Bronze** (`bronze/{symbol}/{YYYY-MM-DD}/raw.parquet`).
- **Làm sạch Silver (`processing/cleaners/`):** Chuyển múi giờ về `Asia/Ho_Chi_Minh` (UTC+7), loại trùng, forward-fill, tính `prev_close`/`pct_change`, tự động bỏ qua cuối tuần/ngày lễ (`get_last_trading_date`), lưu phân vùng tháng vào **MinIO Silver** (`silver/{symbol}/{YYYY}/{MM}/data.parquet`).
- **Chỉ số kỹ thuật & Tín hiệu Gold (`processing/`):** Tính thuần **Polars** khớp công thức TradingView (`< 0.01%` sai số): SMA 20/50/200, EMA 12/26, RSI 14 (Wilder), MACD (12, 26, 9), Bollinger Bands (20, 2σ), Volume SMA 20 & Volume Ratio. Phát hiện **7 tín hiệu TA + Trần/Sàn HOSE (±6.5%)** và upsert idempotent vào **PostgreSQL** (`stock_indicators`, `stock_signals`).
- **Bản tin 09:00 sáng qua Telegram (`alerting/`):** Tự động tổng hợp diễn biến phiên giao dịch gần nhất (VNINDEX/VN30, Top tăng/giảm gắn cờ `🔥TRẦN`/`❄️SÀN`, tín hiệu kỹ thuật nổi bật) kèm chống spam 24h (`alerts`).
- **Điều phối Airflow (`orchestration/dags/`):**
  - `daily_stock_pipeline` (`30 15 * * 1-5` ICT): Thu thập & xử lý EOD ngay sau khi HOSE đóng cửa 15:00.
  - `morning_hose_briefing` (`0 9 * * 1-5` ICT): Kiểm tra dữ liệu mới nhất (tự bổ sung nếu chiều qua lỗi) và gửi Bản tin sáng 09:00 qua Telegram.
  - `notify_dag_failure`: Báo lỗi tức thì lên Telegram kèm link log Airflow UI.

### 2. Luồng Near Real-Time Intraday HOSE (`realtime/`)
- Theo dõi khớp lệnh trực tiếp trong giờ giao dịch HOSE (**09:00–11:30** & **13:00–14:45**, Thứ 2–Thứ 6 giờ VN).
- Phát hiện 4 loại giao dịch đáng chú ý và bắn Telegram tức thời (kèm cooldown chống spam 15 phút):
  - 🐋 **Lệnh Cá Mập (`WHALE_TRADE`)**: Lệnh đơn lẻ hoặc cụm 1 phút ≥ 1 tỷ VNĐ.
  - ⚡ **Đột biến khối lượng 5 phút (`INTRADAY_VOL_SPIKE`)**: KL 5 phút ≥ 3x trung bình phiên.
  - 🚀 **Biến động giá nhanh (`RAPID_PRICE_MOVE`)**: Giá tăng/giảm ≥ 2% trong 5 phút.
  - 🔥 **Áp sát Trần / Sàn HOSE (`NEAR_CEILING_FLOOR`)**: Biến động ≥ ±5.5% so với giá tham chiếu.

### 3. Dashboard trực quan Streamlit (`dashboard/`)
- **Tab 1 — Biểu đồ kỹ thuật HOSE:** Biểu đồ nến Plotly + overlay SMA 20/50/200, Bollinger Bands + panel RSI 14 & MACD đồng bộ trục X.
- **Tab 2 — Cảnh báo & Biến động phiên trước:** Bảng toàn bộ watchlist gắn cờ Trần/Sàn + 10 cảnh báo gần nhất có bộ lọc.
- **Tab 3 — So sánh hiệu suất:** So sánh `% return` chuẩn hoá về `0%` nhiều mã HOSE kèm benchmark `VNINDEX`.
- **Tab 4 — Live Intraday HOSE:** Theo dõi trạng thái phiên HOSE theo giờ VN và luồng cảnh báo giao dịch bất thường trong phiên.

---

## 🚀 Khởi chạy nhanh (Quick Start)

Xem hướng dẫn chi tiết từng bước tại [docs/SETUP.md](docs/SETUP.md).

```bash
# 1. Tạo file môi trường và điền TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID
cp .env.example .env

# 2. Dựng toàn bộ Docker stack (MinIO, PostgreSQL, Airflow, Streamlit)
docker compose up -d --build

# 3. Khởi tạo 4 bảng Gold/Intraday PostgreSQL, 2 MinIO buckets và Airflow Connections
bash scripts/setup.sh

# 4. (Tùy chọn) Bật thêm worker Near Real-Time Intraday HOSE trong giờ giao dịch
docker compose --profile realtime up -d
```

**Chạy thử cục bộ (không gửi Telegram thật):**
```bash
python -m alerting.run_morning_briefing --dry-run
python -m realtime.hose_monitor --once --dry-run
python scripts/benchmark.py
```

**Địa chỉ các dịch vụ:**
- **Streamlit Dashboard:** http://localhost:8501
- **Airflow Web UI:** http://localhost:8080 (`admin` / `admin`)
- **MinIO Console:** http://localhost:9001 (`minioadmin` / `minioadmin`)

---

## 🧪 Kiểm thử & Hiệu năng

- **Unit & Flow Tests:** `pytest tests/ -m "not integration and not e2e" --cov=.` (coverage ~90%, mục tiêu ≥ 70%).
- **Benchmark (`scripts/benchmark.py`):** Xử lý **50 mã HOSE × 500 phiên (25,000 dòng)** gồm Bronze→Silver + toàn bộ Indicators Polars + 9 loại tín hiệu chỉ trong **~0.62 giây** (mục tiêu `< 60 giây`).
- **Tài liệu kiến trúc & quy chuẩn:** Xem thư mục [`docs/`](docs/).
