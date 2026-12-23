CREATE TABLE IF NOT EXISTS traders (
 wallet TEXT PRIMARY KEY, source TEXT NOT NULL, cluster_id TEXT NOT NULL,
 quality REAL NOT NULL, capital REAL NOT NULL, active INTEGER NOT NULL,
 high_water REAL NOT NULL, updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS observed_fills (
 fill_id TEXT PRIMARY KEY, wallet TEXT NOT NULL REFERENCES traders(wallet),
 symbol TEXT NOT NULL, direction INTEGER NOT NULL CHECK(direction IN (-1,1)),
 price REAL NOT NULL, notional REAL NOT NULL, ts INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS observed_fills_ts ON observed_fills(ts);
CREATE TABLE IF NOT EXISTS trader_positions (
 wallet TEXT NOT NULL REFERENCES traders(wallet), symbol TEXT NOT NULL,
 qty REAL NOT NULL, ts INTEGER NOT NULL, PRIMARY KEY(wallet,symbol)
);
CREATE TABLE IF NOT EXISTS market_signals (
 ts INTEGER NOT NULL, market TEXT NOT NULL, symbol TEXT NOT NULL,
 direction INTEGER, consensus_score REAL, specialist_score REAL, score_final REAL,
 clusters INTEGER, reason TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS market_signals_ts ON market_signals(ts);
CREATE TABLE IF NOT EXISTS news_events (
 ts INTEGER NOT NULL, title TEXT NOT NULL, country TEXT DEFAULT '', PRIMARY KEY(ts,title,country)
);
CREATE TABLE IF NOT EXISTS headlines (
 ts INTEGER NOT NULL, title TEXT PRIMARY KEY, source TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS headlines_ts ON headlines(ts);
CREATE TABLE IF NOT EXISTS feed_cache (
 source TEXT PRIMARY KEY, ts INTEGER NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS consensus_state (
 symbol TEXT NOT NULL, direction INTEGER NOT NULL, active INTEGER NOT NULL,
 ts INTEGER NOT NULL, PRIMARY KEY(symbol,direction)
);
