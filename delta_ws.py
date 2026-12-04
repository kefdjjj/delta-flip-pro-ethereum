from __future__ import annotations
import json, threading, time
from datetime import datetime, timezone
import websocket

WS_URL = "wss://public-socket.india.delta.exchange"

class DeltaPublicFeed:
    """One reconnecting public socket for ETHUSD and selected ETH option symbols."""
    def __init__(self, symbols):
        self.symbols = sorted(set(s for s in symbols if s))
        self.lock = threading.RLock()
        self.latest_candles = {}
        self.candle_history = {}
        self.latest_tickers = {}
        self.status = "starting"
        self.last_message = None
        self.last_error = None
        self._stop = threading.Event()
        self._thread = None
        self._app = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        try:
            if self._app:
                self._app.close()
        except Exception:
            pass

    def _on_open(self, ws):
        with self.lock:
            self.status = "connected"
        for channel in ("ticker", "candlestick_1m"):
            ws.send(json.dumps({
                "type": "subscribe",
                "payload": {"channels": [{"name": channel, "symbols": self.symbols}]}
            }))
        ws.send(json.dumps({"type": "enable_heartbeat"}))

    def _on_message(self, ws, raw):
        try:
            msg = json.loads(raw)
        except Exception:
            return
        kind = msg.get("type")
        symbol = msg.get("sy") or msg.get("symbol")
        if not symbol:
            return
        now = datetime.now(timezone.utc)
        with self.lock:
            self.last_message = now
            if kind == "ticker":
                data = msg
                if isinstance(msg.get("d"), list) and msg["d"]:
                    data = dict(msg["d"][0])
                    data["sp"] = msg.get("sp")
                self.latest_tickers[symbol] = data
            elif kind == "candlestick_1m":
                ts = msg.get("ts")
                try:
                    stamp = pd_timestamp_from_micros(ts)
                except Exception:
                    stamp = now
                row = {
                    "time": stamp,
                    "open": _num(msg.get("o")), "high": _num(msg.get("h")),
                    "low": _num(msg.get("l")), "close": _num(msg.get("c")),
                    "volume": _num(msg.get("v")), "source": "websocket",
                }
                self.latest_candles[symbol] = row
                history = self.candle_history.setdefault(symbol, {})
                history[str(stamp)] = row
                # Bounded rolling history: keep latest 3000 candle timestamps.
                if len(history) > 3000:
                    for old_key in sorted(history)[:-3000]:
                        history.pop(old_key, None)

    def _on_error(self, ws, error):
        with self.lock:
            self.last_error = str(error)
            self.status = "error"

    def _on_close(self, ws, code, reason):
        with self.lock:
            self.status = f"closed ({code})"

    def _run(self):
        delay = 2
        while not self._stop.is_set():
            try:
                self._app = websocket.WebSocketApp(
                    WS_URL, on_open=self._on_open, on_message=self._on_message,
                    on_error=self._on_error, on_close=self._on_close
                )
                self._app.run_forever(ping_interval=25, ping_timeout=10)
            except Exception as exc:
                with self.lock:
                    self.last_error = str(exc)
                    self.status = "error"
            if not self._stop.is_set():
                with self.lock:
                    self.status = f"reconnecting in {delay}s"
                self._stop.wait(delay)
                delay = min(delay * 2, 30)

    def snapshot(self):
        with self.lock:
            return {
                "status": self.status, "last_message": self.last_message,
                "last_error": self.last_error,
                "candles": dict(self.latest_candles),
                "candle_history": {
                    sym: list(rows.values()) for sym, rows in self.candle_history.items()
                },
                "tickers": dict(self.latest_tickers),
            }

def pd_timestamp_from_micros(value):
    import pandas as pd
    return pd.to_datetime(int(value), unit="us", utc=True).tz_convert("Asia/Kolkata")

def _num(x):
    try: return float(x or 0)
    except (TypeError, ValueError): return 0.0
