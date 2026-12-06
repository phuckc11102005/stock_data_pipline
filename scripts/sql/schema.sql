-- Gold Layer Schema for Stock Data Pipeline (HOSE / Vietnam Market)
-- Idempotent DDL: safe to execute multiple times via scripts/setup.sh

-- 1. Bảng chỉ số kỹ thuật & dữ liệu OHLCV chuẩn hoá (Gold Layer)
CREATE TABLE IF NOT EXISTS stock_indicators (
    timestamp TIMESTAMPTZ NOT NULL,
    symbol VARCHAR(20) NOT NULL,
    open DOUBLE PRECISION,
    high DOUBLE PRECISION,
    low DOUBLE PRECISION,
    close DOUBLE PRECISION NOT NULL,
    prev_close DOUBLE PRECISION,
    pct_change DOUBLE PRECISION,
    volume BIGINT,
    sma20 DOUBLE PRECISION,
    sma50 DOUBLE PRECISION,
    sma200 DOUBLE PRECISION,
    ema12 DOUBLE PRECISION,
    ema26 DOUBLE PRECISION,
    rsi14 DOUBLE PRECISION,
    macd DOUBLE PRECISION,
    macd_signal DOUBLE PRECISION,
    macd_hist DOUBLE PRECISION,
    bb_upper DOUBLE PRECISION,
    bb_middle DOUBLE PRECISION,
    bb_lower DOUBLE PRECISION,
    vol_sma20 DOUBLE PRECISION,
    volume_ratio DOUBLE PRECISION,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_stock_indicators_symbol_ts UNIQUE (symbol, timestamp)
);

CREATE INDEX IF NOT EXISTS idx_stock_indicators_symbol_ts
    ON stock_indicators (symbol, timestamp DESC);

CREATE INDEX IF NOT EXISTS idx_stock_indicators_ts
    ON stock_indicators (timestamp DESC);

-- 2. Bảng tín hiệu giao dịch phát hiện được (tách riêng vì 1 phiên có thể có nhiều tín hiệu)
CREATE TABLE IF NOT EXISTS stock_signals (
    id BIGSERIAL PRIMARY KEY,
    timestamp TIMESTAMPTZ NOT NULL,
    symbol VARCHAR(20) NOT NULL,
    signal_type VARCHAR(50) NOT NULL,
    signal_strength VARCHAR(10) NOT NULL
        CHECK (signal_strength IN ('HIGH', 'MEDIUM', 'LOW')),
    close_price DOUBLE PRECISION,
    pct_change DOUBLE PRECISION,
    description TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_stock_signals_symbol_ts_type UNIQUE (symbol, timestamp, signal_type)
);

CREATE INDEX IF NOT EXISTS idx_stock_signals_ts_symbol
    ON stock_signals (timestamp DESC, symbol);

CREATE INDEX IF NOT EXISTS idx_stock_signals_strength
    ON stock_signals (signal_strength, timestamp DESC);

-- 3. Bảng lịch sử cảnh báo Telegram & chống gửi trùng trong 24h / 1 phiên
CREATE TABLE IF NOT EXISTS alerts (
    id BIGSERIAL PRIMARY KEY,
    symbol VARCHAR(20) NOT NULL,
    signal_type VARCHAR(50) NOT NULL,
    alert_date DATE NOT NULL,
    channel VARCHAR(30) NOT NULL DEFAULT 'telegram',
    message TEXT,
    status VARCHAR(20) NOT NULL DEFAULT 'SENT',
    sent_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_alerts_dedup UNIQUE (symbol, signal_type, alert_date)
);

CREATE INDEX IF NOT EXISTS idx_alerts_sent_at
    ON alerts (sent_at DESC);

CREATE INDEX IF NOT EXISTS idx_alerts_symbol_date
    ON alerts (symbol, alert_date DESC);

-- 4. Bảng cảnh báo giao dịch bất thường trong phiên (Near Real-Time Intraday HOSE)
CREATE TABLE IF NOT EXISTS intraday_alerts (
    id BIGSERIAL PRIMARY KEY,
    detected_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    symbol VARCHAR(20) NOT NULL,
    alert_type VARCHAR(50) NOT NULL,
    price DOUBLE PRECISION,
    pct_change DOUBLE PRECISION,
    volume BIGINT,
    trade_value_vnd DOUBLE PRECISION,
    severity VARCHAR(10) NOT NULL
        CHECK (severity IN ('HIGH', 'MEDIUM', 'LOW')),
    message TEXT,
    sent_to_telegram BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX IF NOT EXISTS idx_intraday_alerts_detected_at
    ON intraday_alerts (detected_at DESC);

CREATE INDEX IF NOT EXISTS idx_intraday_alerts_symbol_type
    ON intraday_alerts (symbol, alert_type, detected_at DESC);
