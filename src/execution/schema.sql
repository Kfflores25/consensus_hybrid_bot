CREATE TABLE IF NOT EXISTS bot_positions(
    login TEXT NOT NULL,
    mode TEXT NOT NULL,
    position_id TEXT NOT NULL,
    signal_id TEXT,
    symbol TEXT NOT NULL,
    direction INTEGER NOT NULL CHECK(direction IN (1,-1)),
    qty REAL NOT NULL,
    entry REAL NOT NULL,
    sl REAL NOT NULL,
    tp REAL NOT NULL,
    opened_at INTEGER NOT NULL,
    closed_at INTEGER,
    pnl REAL NOT NULL DEFAULT 0,
    commission REAL NOT NULL DEFAULT 0,
    swaps REAL NOT NULL DEFAULT 0,
    rollover_date TEXT,
    realized REAL NOT NULL DEFAULT 0,
    margin REAL NOT NULL DEFAULT 0,
    exit_price REAL,
    exit_reason TEXT,
    PRIMARY KEY(login,mode,position_id),
    UNIQUE(login,mode,signal_id)
);
CREATE INDEX IF NOT EXISTS bot_open ON bot_positions(login,mode,closed_at);
-- Datos de la última valoración válida para cierres programados de mercado.
CREATE TABLE IF NOT EXISTS paper_marks(
    login TEXT NOT NULL,
    position_id TEXT NOT NULL,
    market TEXT NOT NULL,
    price REAL NOT NULL,
    usd_per_unit REAL NOT NULL,
    marked_at INTEGER NOT NULL,
    PRIMARY KEY(login,position_id)
);
