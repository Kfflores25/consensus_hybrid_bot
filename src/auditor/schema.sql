CREATE TABLE IF NOT EXISTS ai_audits (
 id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, signal_id TEXT NOT NULL,
 model TEXT NOT NULL, prompt_version TEXT NOT NULL, decision TEXT NOT NULL,
 size_multiplier REAL NOT NULL, risk_score INTEGER NOT NULL, needs_web_check INTEGER NOT NULL,
 reason TEXT NOT NULL, tokens_in INTEGER NOT NULL, tokens_out INTEGER NOT NULL,
 cached_tokens INTEGER NOT NULL, web_search_used INTEGER NOT NULL, estimated_cost_usd REAL NOT NULL,
 latency_ms INTEGER NOT NULL, raw_json TEXT NOT NULL, cache_hit INTEGER NOT NULL,
 peak INTEGER NOT NULL, kind TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ai_signal ON ai_audits(signal_id,ts);
CREATE TABLE IF NOT EXISTS ai_cache (
 signature TEXT PRIMARY KEY, context_hash TEXT NOT NULL, verdict TEXT NOT NULL,
 expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_requests (
 id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, signal_id TEXT NOT NULL,
 symbol TEXT NOT NULL, service TEXT NOT NULL, cost_nano INTEGER NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending'
);
CREATE INDEX IF NOT EXISTS ai_rate ON ai_requests(ts);
CREATE INDEX IF NOT EXISTS ai_symbol ON ai_requests(symbol,ts);
CREATE INDEX IF NOT EXISTS ai_primary_lookup ON ai_requests(signal_id,id) WHERE service='audit';
CREATE UNIQUE INDEX IF NOT EXISTS ai_search_once ON ai_requests(signal_id) WHERE service='search';
CREATE TABLE IF NOT EXISTS ai_notices (message TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ai_budget (
 day INTEGER PRIMARY KEY, reset_id INTEGER NOT NULL DEFAULT 0,
 alerted INTEGER NOT NULL DEFAULT 0, paused INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS ai_circuit (
 id INTEGER PRIMARY KEY CHECK(id=1), errors INTEGER NOT NULL, until_ts INTEGER NOT NULL
);
INSERT OR IGNORE INTO ai_circuit VALUES(1,0,0);
CREATE TABLE IF NOT EXISTS ai_weekly (
 week TEXT PRIMARY KEY, ts INTEGER NOT NULL, report TEXT
);
