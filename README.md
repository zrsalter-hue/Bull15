# Bull15

Bull15 is a live predictor for Kalshi's **KXBTC15M** market, the BTC 15-minute "above/below strike" contract. YES settles if the 60-second BRTI average just before the window closes is at least the 60-second average just before it opened.

It does three things:

- **Direction probability.** About once a second it estimates the chance that BTC finishes above the strike, and calls UP or DOWN. The estimate combines a settlement-aware model (distance to strike in volatility units, plus the exact math for the final 60 seconds, when part of the settlement average is already locked in) with the Kalshi market midpoint.
- **Early reversal warnings.** It raises at most one alert per 15-minute window when the current leader looks likely to lose the strike.
- **Live web dashboard.** A local page shows the current call, the probability gauge, time left, price and probability charts, reversal alerts, and recent windows with an accuracy tally.

It runs in **shadow / read-only mode**. It only reads public market data, never places orders, and needs no exchange account or API keys.

## Requirements

- Python **3.9 or newer** (uses `zoneinfo`).
- **No third-party packages.** The engine and dashboard use only the Python standard library.
- Internet access to the public Kalshi, Coinbase, and Binance (data-api.binance.vision) endpoints.
- Works on Linux and macOS. `start.sh` / `stop.sh` are bash scripts; on Windows run `python engine.py` directly.

## Quickstart

```bash
git clone https://github.com/zrsalter-hue/Bull15.git
cd Bull15

# 1. Start the prediction engine in the background
./start.sh
#    or run it in the foreground:
#    python3 engine.py

# 2. Start the dashboard (in another terminal)
python3 dash/server.py

# 3. Open the dashboard
#    http://127.0.0.1:8792
```

Stop the engine with `./stop.sh`. Stop the dashboard with Ctrl+C.

Output goes to `data/` (created automatically): `wrangler_btc.sqlite`, `predictions.jsonl`, `latest.json`, and `engine.pid`. Engine logs go to `logs/engine.log`. None of these are committed.

### Dashboard options

| Setting | Default | Meaning |
|---|---|---|
| `python3 dash/server.py 9000` | | Port as a command-line argument |
| `DASH_PORT` or `PORT` | `8792` | Port if no argument is given |
| `DASH_HOST` | `127.0.0.1` | Bind address. Set `0.0.0.0` only if you want other devices on your network to reach it |
| `WRANGLER_DATA_DIR` | `<repo>/data` | Where the engine writes and the dashboard reads runtime data |

The dashboard fonts (Space Grotesk, Inter, JetBrains Mono) are optional. The server looks for them in `dash/fonts/` and then in common system font folders. If they aren't found, the page falls back to your system fonts and still works. If you open the dashboard before the engine has written any data, it shows an empty state.

## How it works

### Standalone (public feeds only)

Out of the box Bull15 uses only public data:

- **Kalshi public API**: the active KXBTC15M market (strike, close time, YES/NO bid and ask), the live BRTI value and 1-minute candles, and settled results.
- **Coinbase** BTC-USD ticker, with **Binance** BTCUSDT as a fallback, for raw spot price about once a second.

The standalone reversal trigger is **`NATIVE_SPOT_ACROSS`**. Kalshi settles on a 60-second average, which trails raw spot by roughly 30 seconds. The alert fires when there is an established leader (at least 70% held for at least 10 seconds), the 60-second average is still at least $5 on the leader's side, and raw spot (adjusted for the recent spot-vs-BRTI basis) has already crossed the strike.

### Optional local feeds

Two extra inputs can sharpen reversal detection if you have them. Both are read strictly read-only, and both are skipped cleanly when the files are missing:

| Variable | Used for |
|---|---|
| `BOSS_DB_RO` | SQLite database with a `minute_log` table containing `cw_level` / `cw_dir` cross-warning columns |
| `FLOW_SIGNALS_RO` | JSONL file of confirmed order-flow reversal/squeeze signals |
| `SCREENER_CHART_RO` | JSON chart file used only as a fallback BRTI source if the Kalshi BRTI feed goes stale |

When both `BOSS_DB_RO` and `FLOW_SIGNALS_RO` are available, the **`FLOW_CW_CONFLUENCE`** trigger can fire: a BOSS cross-warning level of 2 or higher together with a confirmed flow signal against the leader within the last 45 seconds. Without these files, Bull15 relies on `NATIVE_SPOT_ACROSS`.

If you don't set these variables, the original author's local paths are used only when those files exist on the machine. Otherwise the feeds are treated as absent.

## Optional Telegram notifications

Telegram is **off by default**. To turn it on:

1. Set `TELEGRAM_BOT_TOKEN` to your bot token.
2. Create a chat file: a JSON object whose keys are the chat IDs to notify, for example `{"123456789": true}`. Point `WRANGLER_TG_CHATS_PATH` at it, or save it as `data/tg_chats.json`.
3. Start the engine with `./start.sh --telegram` or `WRANGLER_TG_ENABLED=1 ./start.sh`.

The token is read from the environment only and is never logged.

## Evaluation scripts

`backtest.py`, `eval_reversal_and_speed.py`, `test_v2_combo.py`, and `score_leftover_reversals.py` reproduce the research behind the model settings. They read historical datasets from the original author's machine that are not included in this repo, and the lake checks in the first two need the third-party `duckdb` package. You don't need them to run the engine or dashboard. `PROGRESS.md` summarizes their results.

`dash/server_v2.py` is the same as `dash/server.py`. `dash/server_v1_backup.py` is the previous dashboard, kept for reference.

## Disclaimer

Bull15 is for research and informational purposes only. It is not financial advice, and its predictions can be wrong.
