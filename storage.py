"""SQLite + JSONL persistence for Wrangler BTC shadow/paper logging."""
from __future__ import annotations
import json
import os
import sqlite3
import time
from pathlib import Path

from config import DATA_DIR, DB_PATH, LATEST_JSON, PRED_JSONL


class Storage:
    def __init__(self, db_path: Path = DB_PATH):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self.con = sqlite3.connect(str(db_path), timeout=10.0)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA synchronous=NORMAL")
        self._init_schema()

    def _init_schema(self) -> None:
        self.con.executescript(
            """
            CREATE TABLE IF NOT EXISTS windows (
                ticker TEXT PRIMARY KEY,
                event_ticker TEXT,
                open_ts REAL,
                close_ts REAL,
                strike REAL,
                result TEXT,
                expiration_value REAL,
                settled_ts REAL
            );
            CREATE TABLE IF NOT EXISTS predictions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                ticker TEXT NOT NULL,
                secs_left REAL,
                strike REAL,
                brti REAL,
                spot REAL,
                spot_src TEXT,
                yes_bid REAL,
                yes_ask REAL,
                p_mkt REAL,
                p_phys REAL,
                p_up REAL,
                z REAL,
                vol_bps REAL,
                call TEXT,
                tier TEXT,
                in_final_60s INTEGER,
                n_locked_60s INTEGER
            );
            CREATE INDEX IF NOT EXISTS idx_pred_tk_ts ON predictions(ticker, ts);
            CREATE TABLE IF NOT EXISTS reversals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                ticker TEXT NOT NULL,
                secs_left REAL,
                leader_side TEXT,
                threat_side TEXT,
                peak_prob REAL,
                cur_leader_prob REAL,
                prob_drop REAL,
                mkt_drop REAL,
                dist_usd REAL,
                vel_toward_z REAL,
                ttc_s REAL,
                p_rev_baseline REAL,
                reason TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_rev_tk ON reversals(ticker);
            """
        )
        self.con.commit()

    def upsert_window(self, m: dict) -> None:
        self.con.execute(
            """
            INSERT INTO windows(ticker, event_ticker, open_ts, close_ts, strike)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(ticker) DO UPDATE SET
                strike = COALESCE(excluded.strike, windows.strike),
                open_ts = COALESCE(excluded.open_ts, windows.open_ts),
                close_ts = COALESCE(excluded.close_ts, windows.close_ts)
            """,
            (m["ticker"], m.get("event_ticker"), m.get("open_ts"), m.get("close_ts"), m.get("strike")),
        )
        self.con.commit()

    def update_settlement(self, ticker: str, result: str, exp_val: float | None) -> None:
        self.con.execute(
            "UPDATE windows SET result=?, expiration_value=?, settled_ts=? WHERE ticker=?",
            (result, exp_val, time.time(), ticker),
        )
        self.con.commit()

    def unsettled_closed_tickers(self, now: float) -> list[str]:
        rows = self.con.execute(
            "SELECT ticker FROM windows WHERE result IS NULL AND close_ts IS NOT NULL AND close_ts < ? ORDER BY close_ts DESC LIMIT 20",
            (now - 20.0,),
        ).fetchall()
        return [r[0] for r in rows]

    def log_prediction(self, row: dict) -> None:
        self.con.execute(
            """
            INSERT INTO predictions(
                ts, ticker, secs_left, strike, brti, spot, spot_src,
                yes_bid, yes_ask, p_mkt, p_phys, p_up, z, vol_bps,
                call, tier, in_final_60s, n_locked_60s
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["ts"], row["ticker"], row["secs_left"], row["strike"],
                row["brti"], row["spot"], row["spot_src"],
                row["yes_bid"], row["yes_ask"], row["p_mkt"], row["p_phys"],
                row["p_up"], row["z"], row["vol_bps"], row["call"], row["tier"],
                int(bool(row["in_final_60s"])), int(row.get("n_locked_60s") or 0),
            ),
        )
        self.con.commit()
        with PRED_JSONL.open("a") as f:
            f.write(json.dumps(row, separators=(",", ":")) + "\n")
        tmp = LATEST_JSON.with_suffix(".tmp")
        tmp.write_text(json.dumps(row, indent=2))
        os.replace(tmp, LATEST_JSON)

    def log_reversal(self, alert: dict) -> None:
        self.con.execute(
            """
            INSERT INTO reversals(
                ts, ticker, secs_left, leader_side, threat_side,
                peak_prob, cur_leader_prob, prob_drop, mkt_drop,
                dist_usd, vel_toward_z, ttc_s, p_rev_baseline, reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                alert["ts"], alert["ticker"], alert["secs_left"],
                alert["leader_side"], alert["threat_side"],
                alert["peak_prob"], alert["cur_leader_prob"], alert["prob_drop"],
                alert["mkt_drop"], alert["dist_usd"], alert["vel_toward_z"],
                alert["ttc_s"], alert["p_rev_baseline"], alert["reason"],
            ),
        )
        self.con.commit()

    def close(self) -> None:
        self.con.close()
