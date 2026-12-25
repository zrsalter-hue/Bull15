"""Telegram notification module following the kalshi_screener/tg_alerts.py pattern.

DISABLED BY DEFAULT (TG_CFG['enabled'] == False unless WRANGLER_TG_ENABLED=1).
Token comes from env TELEGRAM_BOT_TOKEN and is never printed or logged.
Chat IDs are read (strictly read-only) from /workspace/idle-bot/data/tg_chats.json.
"""
from __future__ import annotations
import datetime
import json
import os
import time
import urllib.parse
import urllib.request
from pathlib import Path

from config import PHX, TG_CFG


def _token() -> str:
    return os.environ.get("TELEGRAM_BOT_TOKEN", "")


def _redact(msg: str) -> str:
    t = _token()
    return msg.replace(t, "[REDACTED]") if t else msg


def _log(msg: str) -> None:
    ts = datetime.datetime.now(PHX).strftime("%Y-%m-%d %H:%M:%S MST")
    print(f"[tg {ts}] {_redact(msg)}", flush=True)


class TelegramNotifier:
    def __init__(self, cfg: dict | None = None, enabled: bool | None = None):
        self.cfg = dict(TG_CFG if cfg is None else cfg)
        self.enabled = bool(self.cfg.get("enabled", False)) if enabled is None else bool(enabled)
        self.state_path = Path(self.cfg["state_path"])
        self.chats_path = Path(self.cfg["chats_path"])
        self.state = self._load_state()

    def _load_state(self) -> dict:
        try:
            return json.loads(self.state_path.read_text())
        except Exception:
            return {"sent": {}, "last_ts": 0.0}

    def _save_state(self) -> None:
        cutoff = time.time() - 48 * 3600
        sent = {k: v for k, v in (self.state.get("sent") or {}).items() if v >= cutoff}
        self.state["sent"] = sent
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1))
        os.replace(tmp, self.state_path)

    def _chat_ids(self) -> list[str]:
        try:
            return list(json.loads(self.chats_path.read_text()).keys())
        except Exception as e:
            _log(f"could not read chat ids: {type(e).__name__}: {e}")
            return []

    def _can_send(self, key: str) -> bool:
        now = time.time()
        if key in (self.state.get("sent") or {}):
            return False
        if (now - float(self.state.get("last_ts") or 0.0)) < float(self.cfg.get("cooldown_s", 120.0)):
            return False
        return True

    def _mark_sent(self, key: str) -> None:
        now = time.time()
        self.state.setdefault("sent", {})[key] = now
        self.state["last_ts"] = now
        self._save_state()

    def send_raw(self, text: str) -> bool:
        """Send text to all configured chats. Strictly no-op if self.enabled is False."""
        if not self.enabled:
            _log(f"DRY-RUN (sending disabled): {text.splitlines()[0]}")
            return False
        tok = _token()
        if not tok:
            _log("send skipped: TELEGRAM_BOT_TOKEN not set")
            return False
        ids = self._chat_ids()
        if not ids:
            _log("send skipped: no chat ids")
            return False
        all_ok = True
        for cid in ids:
            try:
                data = urllib.parse.urlencode({"chat_id": cid, "text": text}).encode()
                req = urllib.request.Request(f"https://api.telegram.org/bot{tok}/sendMessage", data=data)
                with urllib.request.urlopen(req, timeout=15) as r:
                    res = json.loads(r.read())
                if not res.get("ok"):
                    all_ok = False
                    _log(f"send to {cid} not ok: {str(res)[:160]}")
            except Exception as e:
                all_ok = False
                _log(f"send to {cid} failed: {type(e).__name__}: {e}")
        return all_ok

    def notify_reversal(self, alert: dict, p_mkt: float | None = None) -> bool:
        key = f"REV|{alert['ticker']}"
        if not self._can_send(key):
            return False
        rem = max(0, int(round(alert["secs_left"])))
        mkt_s = f" · mkt {p_mkt*100:.0f}¢" if p_mkt is not None else ""
        msg = (
            f"REVERSAL WATCH ({alert['leader_side']} -> {alert['threat_side']}) · "
            f"{alert['cur_leader_prob']*100:.0f}% (was {alert['peak_prob']*100:.0f}%){mkt_s} · "
            f"{rem//60}:{rem%60:02d} left\n"
            f"{alert['reason']}\n{alert['ticker']}"
        )
        if not self.enabled:
            _log(f"DRY-RUN REVERSAL [{alert['ticker']}]: {msg.splitlines()[0]}")
            self._mark_sent(key)
            return False
        ok = self.send_raw(msg)
        if ok:
            self._mark_sent(key)
        return ok
