CREATE TABLE IF NOT EXISTS accounts(
 login TEXT PRIMARY KEY,broker TEXT NOT NULL,autodetected_json TEXT NOT NULL,
 challenge_type TEXT,stage TEXT,initial_balance REAL,split_pct INTEGER,profile TEXT,
 reset_hour_server INTEGER,updated_at INTEGER,overrides TEXT DEFAULT '{}',effective TEXT);
CREATE TABLE IF NOT EXISTS account_config_history(id INTEGER PRIMARY KEY,login TEXT REFERENCES accounts,
 ts INTEGER,source TEXT,settings TEXT);
CREATE TABLE IF NOT EXISTS system_state(key TEXT PRIMARY KEY,value TEXT,ts INTEGER);
CREATE TABLE IF NOT EXISTS audit_log(id INTEGER PRIMARY KEY,ts INTEGER,login TEXT,signal_id TEXT,event TEXT);
CREATE TABLE IF NOT EXISTS consensus_signals(signal_id TEXT PRIMARY KEY,ts INTEGER,login TEXT,mode TEXT,symbol TEXT,payload TEXT,reason TEXT);
CREATE TABLE IF NOT EXISTS orders(signal_id TEXT PRIMARY KEY REFERENCES consensus_signals,login TEXT,mode TEXT,ts INTEGER,
 symbol TEXT,plan TEXT,status TEXT,position_id TEXT);
CREATE TABLE IF NOT EXISTS daily_snapshots(login TEXT,mode TEXT,ts INTEGER,balance REAL,pnl REAL,consistency REAL,ai_spend REAL,
 PRIMARY KEY(login,mode,ts));
CREATE TABLE IF NOT EXISTS equity_curve(login TEXT,mode TEXT,ts INTEGER,balance REAL,equity REAL,margin REAL,
 PRIMARY KEY(login,mode,ts));
CREATE TABLE IF NOT EXISTS ab_shadow_trades(signal_id TEXT REFERENCES consensus_signals,track TEXT,login TEXT,mode TEXT,
 symbol TEXT,opened_at INTEGER,closed_at INTEGER,plan TEXT,tick_value REAL,tick_size REAL,swap REAL,rollover INTEGER,
 pnl REAL,reason TEXT,PRIMARY KEY(signal_id,track));
CREATE TABLE IF NOT EXISTS shadow_curve(login TEXT,mode TEXT,ts INTEGER,track TEXT,pnl REAL,PRIMARY KEY(login,mode,ts,track));
CREATE INDEX IF NOT EXISTS shadow_active ON ab_shadow_trades(login,mode,closed_at);
CREATE INDEX IF NOT EXISTS recent_orders ON orders(login,mode,symbol,ts);
