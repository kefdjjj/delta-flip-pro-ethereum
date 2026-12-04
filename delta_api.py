from __future__ import annotations
from datetime import datetime, timedelta, timezone
import requests
import pandas as pd

BASE_URL = "https://api.india.delta.exchange"
HEADERS = {"Accept": "application/json", "User-Agent": "delta-eth-dashboard/1.0"}

class DeltaAPIError(RuntimeError):
    pass

class DeltaIndiaAPI:
    """Read-only public market-data client for Delta Exchange India."""
    def __init__(self, base_url=BASE_URL, timeout=12):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(HEADERS)

    def _get(self, path, params=None):
        try:
            response = self.session.get(
                self.base_url + path, params=params or {}, timeout=self.timeout
            )
        except requests.RequestException as exc:
            raise DeltaAPIError(f"Network error calling {path}: {exc}") from exc
        if response.status_code == 429:
            reset = response.headers.get("X-RATE-LIMIT-RESET", "unknown")
            raise DeltaAPIError(f"Delta API rate limit (HTTP 429). Reset hint: {reset} ms.")
        if not response.ok:
            raise DeltaAPIError(f"Delta API HTTP {response.status_code}: {response.text[:500]}")
        try:
            body = response.json()
        except ValueError as exc:
            raise DeltaAPIError(f"Delta API returned non-JSON for {path}.") from exc
        if isinstance(body, dict) and body.get("success") is False:
            raise DeltaAPIError(f"Delta API error: {body.get('error', body)}")
        return body

    def ticker(self, symbol="ETHUSD"):
        body = self._get(f"/v2/tickers/{symbol}")
        result = body.get("result", body) if isinstance(body, dict) else body
        if isinstance(result, list):
            return result[0] if result else {}
        return result if isinstance(result, dict) else {}

    def eth_option_tickers(self, expiry_date=None):
        params = {
            "contract_types": "call_options,put_options",
            "underlying_asset_symbols": "ETH",
        }
        if expiry_date:
            params["expiry_date"] = expiry_date
        body = self._get("/v2/tickers", params=params)
        result = body.get("result", []) if isinstance(body, dict) else []
        return result if isinstance(result, list) else []

    def option_chain(self, expiry_date):
        rows = self.eth_option_tickers(expiry_date)
        return rows

    def candles(self, symbol="ETHUSD", resolution="1m", limit=1200):
        end = datetime.now(timezone.utc)
        start = end - timedelta(minutes=int(limit) * max(1, _resolution_minutes(resolution)))
        params = {
            "resolution": resolution,
            "symbol": symbol,
            "start": int(start.timestamp()),
            "end": int(end.timestamp()),
        }
        body = self._get("/v2/history/candles", params=params)
        rows = body.get("result", []) if isinstance(body, dict) else []
        if not isinstance(rows, list):
            raise DeltaAPIError("Historical candle response result was not a list.")
        df = pd.DataFrame(rows)
        if df.empty:
            return pd.DataFrame(columns=["time","open","high","low","close","volume"])
        df["time"] = pd.to_datetime(df["time"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
        for col in ("open","high","low","close","volume"):
            if col not in df:
                df[col] = 0.0
            df[col] = pd.to_numeric(df[col], errors="coerce")
        return df.dropna(subset=["time","open","high","low","close"]).sort_values("time").drop_duplicates("time").reset_index(drop=True)

def _resolution_minutes(resolution):
    return {"1m":1,"3m":3,"5m":5,"15m":15,"30m":30,"1h":60,"2h":120,"4h":240,"6h":360,"12h":720,"1d":1440,"1w":10080}.get(resolution,1)

def expiry_from_option_symbol(symbol):
    """Parse Delta option symbol C-ETH-strike-DDMMYY / P-ETH-strike-DDMMYY."""
    try:
        suffix = str(symbol).split("-")[-1]
        if len(suffix) != 6 or not suffix.isdigit():
            return None
        return datetime.strptime(suffix, "%d%m%y").date()
    except (ValueError, TypeError):
        return None

def normalize_option_ticker(row):
    symbol = str(row.get("symbol", ""))
    parts = symbol.split("-")
    side = "CE" if parts and parts[0] == "C" else ("PE" if parts and parts[0] == "P" else "")
    strike = _float(row.get("strike_price") or (parts[-2] if len(parts) >= 4 else 0))
    quotes = row.get("quotes") or {}
    greeks = row.get("greeks") or {}
    return {
        "symbol": symbol,
        "product_id": row.get("product_id"),
        "side": side,
        "strike": strike,
        "ltp": _float(row.get("close") or row.get("last_price") or row.get("mark_price")),
        "mark_price": _float(row.get("mark_price")),
        "spot_price": _float(row.get("spot_price")),
        "volume": _float(row.get("volume") or row.get("size")),
        "oi": _float(row.get("oi")),
        "delta": _float(greeks.get("delta")),
        "gamma": _float(greeks.get("gamma")),
        "theta": _float(greeks.get("theta")),
        "vega": _float(greeks.get("vega")),
        "bid": _float(quotes.get("best_bid")),
        "ask": _float(quotes.get("best_ask")),
        "bid_size": _float(quotes.get("bid_size")),
        "ask_size": _float(quotes.get("ask_size")),
        "iv": _float((row.get("qiv") or {}).get("mark_iv") or (row.get("qiv") or {}).get("ask_iv")),
        "timestamp": row.get("timestamp"),
        "expiry": expiry_from_option_symbol(symbol),
    }

def _float(value):
    try:
        return float(value) if value not in (None, "") else 0.0
    except (TypeError, ValueError):
        return 0.0
