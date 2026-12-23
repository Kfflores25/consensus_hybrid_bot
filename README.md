# consensus_hybrid_bot

Local-first Python framework for multi-market quantitative trading simulation, deterministic risk compliance, reconciled macroeconomic calendars, and fail-closed LLM trade auditing.

> **Status & Disclaimer:** This project is currently in active continuous validation in `SIMULATION` mode (1:1 paper trading against live market data). It is **not** financial advice, does **not** guarantee trading or prop-firm evaluation outcomes, and keeps live execution disabled by default (`LIVE` is hard-blocked unless explicitly unlocked via environment variable).

## Why This Project Exists

Most open-source trading bots either pair unguarded LLM prompts with fragile scraping or omit strict pre-trade and post-trade risk controls. `consensus_hybrid_bot` separates signal generation, macroeconomic verification, deterministic risk compliance, LLM auditing, and execution behind strict Pydantic contracts and SQLite WAL persistence—so every rule can be tested locally in simulation before any real capital is considered.

## Key Features

- **Multi-Market Specialists:** Modular architecture covering **Crypto**, **Forex**, **Indices**, and **Commodities**, including Hyperliquid on-chain positioning consensus with anti-clone filtering and weekly COT/macro context.
- **Reconciled Macroeconomic Calendar (Fail-Closed):** Combines `biquote` as a free structured feed with deterministic official overrides for **EIA** (crude oil & natural gas, including federal holiday shifts) and **BLS** (CPI & Nonfarm Payrolls), plus optional `TRADINGECONOMICS_KEY` and local `calendar_file` adapters.
  - **Market-Isolated OPEC/JMMC Guard:** When verified OPEC/JMMC schedule coverage (`opec.json`) is missing or expired, energy instruments (`WTI` and oil contracts) remain fail-closed while Crypto, Forex, Indices, and metals keep operating normally.
  - Failures in core feeds (`biquote`, `EIA`, or `BLS`) trigger a global fail-closed lock for new entries.
- **Deterministic Risk & Compliance Engine:** Built-in support for `ONE_PHASE` and `TWO_PHASE` evaluation rules (plus unrestricted presets), including daily/total drawdown limits with internal soft buffers, consistency thresholds, `±15 min` high-impact news locks, minimum trade duration checks, anti-hedging/correlation checks, and conservative ATR-based position sizing.
- **Fail-Closed LLM Auditor & Cost Controls:** Audits candidate signals via `deepseek-flash` (live) and `deepseek-v4-pro` (weekly review) using strict JSON schemas, deduplication caching, cooldowns, unique-signal rate limits, a circuit breaker, hard prompt-token caps (`5,000` max), and daily UTC spending guardrails (`$0.50` alert / `$1.00` ceiling by default).
  - Empty web-search responses from `/v1/tools/search` do not trigger false vetoes or deduct `search_usd`.
  - Shadow A/B tracking compares `CONSENSUS_SPECIALIST_ONLY` vs. `WITH_DEEPSEEK_AI` after simulated costs.
- **1:1 Paper Execution & Broker Adapters:**
  - `SIMULATION`: `RealisticPaperBroker` modeling Bid/Ask fills, spreads, commissions, slippage, and optional triple swaps (isolated per market session).
  - `DEMO_MT5` / `LIVE`: MetaTrader 5 adapter (`UTC` or `SERVER_WALL` seasonal timestamp normalization, dynamic basis-point deviation, swap-mode conversion, and optional `SLTP` fallback disabled by default) plus TradeLocker adapter contract.
- **Local Observability & Alerts:** SQLite in `WAL` mode stored outside cloud-synced folders, structured JSONL logs, local **Streamlit** dashboard (`localhost:8501`), PIN-protected settings tab, and optional Telegram notifications (supports alerts-only mode to avoid polling conflicts with other bots).

## Architecture Overview

```text
consensus_hybrid_bot/
├── config/
│   ├── .env.example        # Environment variable template (no real secrets)
│   ├── settings.yaml       # Risk presets, AI budgets, calendar & broker settings
│   ├── symbols_map.yaml    # Canonical-to-broker symbol mapping
│   └── markets/            # Market specialist configs
├── scripts/                # Local Windows launchers (run_bot.bat, run_dashboard.bat)
├── src/
│   ├── auditor/            # DeepSeek client, prompts, and persistent UTC budget ledger
│   ├── compliance/         # Evaluation rules, news locks, correlation & consistency guards
│   ├── consensus/          # Multi-source signal aggregation
│   ├── dashboard/          # Local Streamlit monitoring UI
│   ├── execution/          # Broker contracts, MT5, TradeLocker & RealisticPaperBroker
│   ├── markets/            # Crypto, Forex, Indices & Commodities specialists
│   ├── news_macro/         # Calendar reconciliation (biquote, EIA, BLS, OPEC) & RSS/COT
│   ├── notifications/      # Telegram notifier
│   ├── risk/               # Guardrails & position sizing
│   └── storage/            # SQLite WAL persistence, backups & recovery
└── tests/                  # Automated pytest suite (220+ tests)
```

## Quick Start (Windows / Simulation)

Tested locally on **Windows 10/11** with **Python 3.14.7 x64** and **MetaTrader5 5.0.5735** (`cp314-cp314-win_amd64`).

1. **Create a virtual environment and install dependencies** (recommended outside OneDrive/Dropbox to avoid SQLite WAL locking issues):

   ```powershell
   python -m venv "$env:LOCALAPPDATA\consensus_hybrid_bot\.venv"
   & "$env:LOCALAPPDATA\consensus_hybrid_bot\.venv\Scripts\python.exe" -m pip install -r requirements.txt
   ```

2. **Configure environment variables:**

   Copy `config/.env.example` to your local runtime directory (e.g., `%LOCALAPPDATA%\consensus_hybrid_bot\.env`) and populate only the integrations you use:
   - `DEEPSEEK_API_KEY` (optional/prepaid low-balance key recommended for testing)
   - `TELEGRAM_BOT_TOKEN` (optional notifications)
   - `TRADINGECONOMICS_KEY` (optional; not required when using the free `biquote` + official override pipeline)

   Keep `.env`, `*.db*`, `logs/`, `backups/`, and `opec.json` out of version control.

3. **Optional OPEC/JMMC coverage file:**

   Place verified official meeting windows in `%LOCALAPPDATA%\consensus_hybrid_bot\opec.json` (see `MARKETS.md` / `EXECUTION.md` for schema details). Without a valid file, energy instruments stay fail-closed while other markets remain available in simulation.

4. **Run in `SIMULATION` mode and launch the dashboard:**

   Ensure your MetaTrader 5 terminal is signed into a **demo** account if using live MT5 quotes, then launch using the scripts in `scripts/`:

   ```powershell
   .\scripts\run_bot.bat
   .\scripts\run_dashboard.bat
   ```

   Open `http://localhost:8501` in your browser. See `EXECUTION.md` for emergency pause/kill controls and local CLI commands.

## Safety Model

- **`execution_mode` defaults to `SIMULATION`.**
- **`LIVE` is hard-blocked** unless `ALLOW_LIVE_TRADING=I_UNDERSTAND_THE_RISK` is explicitly set in the environment.
- **No blind network retries** on order mutations; client state reconciles against broker history via deterministic signal tags.
- **Fail-closed defaults:** missing/stale quotes, invalid specs, expired core calendars, or breached AI spend ceilings block execution instead of proceeding silently.

## Verification

```powershell
pytest
ruff check .
ruff format --check .
pip check
```

## Documentation

- [`AUDITOR.md`](AUDITOR.md) — DeepSeek auditor pipeline, cost controls, and A/B evaluation
- [`EXECUTION.md`](EXECUTION.md) — Broker adapters, simulation accounting, and safety controls
- [`MARKETS.md`](MARKETS.md) — Market specialists and macroeconomic data sources
- [`PARCHES.md`](PARCHES.md) — Patch log and regression test summary
- [`VERIFICACION.md`](VERIFICACION.md) — Original baseline verification checklist

## License

Released under the [MIT License](LICENSE).