# 🏗️ Kiến Trúc Hệ Thống (Architecture)

> **Trọng tâm thị trường:** Chứng khoán Việt Nam — sàn **HOSE** (chỉ số `VNINDEX`, `VN30` và watchlist HOSE cấu hình tại `config/symbols.yaml`, múi giờ chuẩn `Asia/Ho_Chi_Minh`, biên độ ±7%).

## 1. Sơ đồ tổng thể

```
┌─────────────────────────────────────────────────────────────┐
│                    NGUỒN DỮ LIỆU                            │
│        vnstock (HOSE/VN — chính)   │   yfinance (phụ)       │
└──────────────┬──────────────────────────────────────────────┘
               │ Pull theo lịch (Airflow — UTC+7)
               ▼
┌─────────────────────────────────────────────────────────────┐
│              INGESTION LAYER (Thu thập)                      │
│          Python Fetcher  +  Retry Logic (Tenacity)           │
└──────────────┬──────────────────────────────────────────────┘
               │ Ghi thô (Parquet nén Snappy)
               ▼
┌─────────────────────────────────────────────────────────────┐
│              STORAGE - DATA LAKE (MinIO)                     │
│  ┌──────────┐   ┌──────────┐   ┌──────────────────────┐    │
│  │  BRONZE  │→  │  SILVER  │→  │         GOLD         │    │
│  │ Raw      │   │ Cleaned  │   │  PostgreSQL (3 bảng) │    │
│  │ Parquet  │   │ Parquet  │   │  Indicators/Signals/ │    │
│  │          │   │ (UTC+7)  │   │  Alerts              │    │
│  └──────────┘   └──────────┘   └──────────────────────┘    │
└──────────────┬──────────────────────────────────────────────┘
               │
       ┌───────┴────────┐
       ▼                ▼
┌─────────────┐  ┌─────────────────────┐
│  ALERTING   │  │    DASHBOARD        │
│ Telegram Bot│  │  Streamlit App      │
│ (09:00 ICT) │  │  (Candlestick/TA)   │
└─────────────┘  └─────────────────────┘

       ĐIỀU PHỐI: Apache Airflow (Custom Image + LocalExecutor)
```

*(Phase 2 dự kiến mở rộng thêm luồng Near Real-Time Intraday HOSE chạy trong khung giờ giao dịch `09:00–11:30` và `13:00–14:45` để phát hiện lệnh lớn / đột biến khối lượng tức thời.)*

---

## 2. Mô hình lưu trữ Medallion

### 🥉 Bronze Layer — Dữ liệu thô
- **Vị trí:** `minio://bronze/{symbol}/{YYYY-MM-DD}/raw.parquet`
- **Nội dung:** Dữ liệu nguyên bản từ API (đã kiểm tra schema cơ bản), không biến đổi nghiệp vụ
- **Format:** Parquet (nén Snappy), idempotent theo phân vùng ngày
- **Retention:** 2 năm

### 🥈 Silver Layer — Dữ liệu đã làm sạch
- **Vị trí:** `minio://silver/{symbol}/{YYYY}/{MM}/data.parquet`
- **Nội dung:** Chuẩn hoá schema, chuẩn hoá đơn vị giá VNĐ, xử lý thiếu dữ liệu (forward-fill), loại bỏ dòng trùng lặp, chuyển múi giờ về `Asia/Ho_Chi_Minh` (UTC+7), tính `prev_close` và `pct_change`
- **Schema:**
  ```
  timestamp (datetime UTC+7), open (float64), high (float64),
  low (float64), close (float64), prev_close (float64),
  pct_change (float64), volume (int64), symbol (str)
  ```

### 🥇 Gold Layer — Dữ liệu phân tích (PostgreSQL — 3 bảng chuẩn hoá)
DDL chính thức nằm tại `scripts/sql/schema.sql`, khởi tạo tự động qua `scripts/setup.sh`:

1. **Bảng `stock_indicators`** *(OHLCV + toàn bộ chỉ số kỹ thuật cho phân tích & vẽ biểu đồ nến)*:
   ```
   timestamp, symbol, open, high, low, close, prev_close, pct_change, volume,
   sma20, sma50, sma200, ema12, ema26, rsi14,
   macd, macd_signal, macd_hist,
   bb_upper, bb_middle, bb_lower,
   vol_sma20, volume_ratio, updated_at
   -- UNIQUE (symbol, timestamp)
   ```
2. **Bảng `stock_signals`** *(tín hiệu giao dịch — tách riêng vì 1 phiên có thể phát sinh nhiều tín hiệu đồng thời)*:
   ```
   id, timestamp, symbol, signal_type, signal_strength (HIGH/MEDIUM/LOW),
   close_price, pct_change, description, created_at
   -- UNIQUE (symbol, timestamp, signal_type)
   ```
3. **Bảng `alerts`** *(lịch sử gửi cảnh báo Telegram & chống trùng lặp trong 24h / 1 phiên)*:
   ```
   id, symbol, signal_type, alert_date, channel, message, status, sent_at
   -- UNIQUE (symbol, signal_type, alert_date)
   ```

---

## 3. Tech Stack

| Lớp | Công nghệ | Lý do chọn |
|---|---|---|
| **Nguồn dữ liệu** | `vnstock` (chính — HOSE), `yfinance` (phụ) | Miễn phí, hỗ trợ trực tiếp sàn HOSE & chỉ số VNINDEX/VN30 |
| **Ngôn ngữ** | Python 3.11+ | Hệ sinh thái phân tích dữ liệu phong phú |
| **Data Lake Storage** | MinIO | Tương thích S3 API, chạy local bằng Docker |
| **Data Processing** | Polars + DuckDB | Nhanh, single-node, không cần cluster |
| **Database (Gold)** | PostgreSQL 15 | Ổn định, hỗ trợ upsert & query dashboard tốt |
| **Orchestration** | Apache Airflow 2.9.2 (`Dockerfile.airflow`) | Chuẩn ngành, hỗ trợ múi giờ `Asia/Ho_Chi_Minh`, retry và callback báo lỗi |
| **Alerting** | Telegram Bot API | Miễn phí, thông báo bản tin sáng 09:00 tức thì |
| **Dashboard** | Streamlit + Plotly | Python thuần, vẽ biểu đồ nến tương tác nhanh |
| **Container** | Docker + Docker Compose | Môi trường nhất quán giữa các máy thành viên |

---

## 4. Luồng dữ liệu & Lịch chạy (Giờ Việt Nam — UTC+7)

Hệ thống tách làm **2 DAG phối hợp** để đảm bảo dữ liệu HOSE luôn sẵn sàng trước giờ mở cửa sáng hôm sau và xử lý an toàn ngày cuối tuần/ngày lễ (luôn lấy theo `last_trading_date` thay vì `today - 1`):

```
[Airflow DAG 1: daily_stock_pipeline — 15:30 T2–T6 (30 15 * * 1-5)]
    │
    ├─→ Task 1: fetch_raw_data
    │       Gọi vnstock (HOSE) → Lưu Bronze (MinIO)
    │
    ├─→ Task 2: clean_and_normalize   (phụ thuộc Task 1)
    │       Đọc Bronze → Làm sạch & UTC+7 → Lưu Silver (MinIO)
    │
    ├─→ Task 3: calculate_indicators  (phụ thuộc Task 2)
    │       Đọc Silver → Tính SMA/EMA/RSI/MACD/BB/Vol → Upsert stock_indicators (PostgreSQL)
    │
    └─→ Task 4: detect_signals        (phụ thuộc Task 3)
            Đọc stock_indicators → Phát hiện tín hiệu & Trần/Sàn HOSE → Upsert stock_signals

[Airflow DAG 2: morning_hose_briefing — 09:00 T2–T6 (0 9 * * 1-5)]
    │
    ├─→ Task 1: ensure_latest_data
    │       Kiểm tra dữ liệu phiên giao dịch gần nhất đã có trong Gold chưa (tự bổ sung nếu thiếu)
    │
    └─→ Task 2: send_morning_briefing (phụ thuộc Task 1)
            Tổng hợp biến động phiên trước + tín hiệu → Chống trùng qua bảng alerts → Gửi Telegram
```
